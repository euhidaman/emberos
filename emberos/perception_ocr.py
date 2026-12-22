"""CPU OCR of one explicitly shared still-image crop, with offline trust."""
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from emberos.model_catalog import (
    MIB, ModelError, checked_file, is_digest, native_arch, plain_path,
    read_json_file, regular_file, require_disk_space, safe_name, system_name,
)
from emberos.config import ROOT_DIR, available_cpus
from emberos.model_packs import memory_capacity_mib
from emberos.model_process import bounded_command, supervise
from emberos.model_runtime import _library_name, _trust_directory, check_native_binary
from emberos.native_observation import ObservationError
from emberos.platform_runtime import background_process_flags, native_executable, rename_no_replace
from emberos.policy import digest, local_path, path_observation

MAX_IMAGE_BYTES = 8 * MIB
MAX_IMAGE_PIXELS = 8_000_000
MAX_CROP_PIXELS = 2_000_000
MAX_MODEL_BYTES = 128 * MIB
MAX_RUNTIME_BYTES = 256 * MIB
MAX_TEXT_BYTES = 8192
OCR_SECONDS = 20
CROP_SECONDS = 5
CROP_MEMORY_MIB = 256
PIN_NAME = "ocr-cpu.pin"


def _revision(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def _file_metadata(entry, limit):
    return (isinstance(entry, dict) and set(entry) == {"bytes", "sha256"}
            and type(entry["bytes"]) is int and 0 < entry["bytes"] <= limit
            and is_digest(entry["sha256"]))


def read_ocr_catalog(path, expected):
    """Read a publisher catalog from an independently trusted digest."""
    if not is_digest(expected):
        raise ModelError("An independent OCR catalog SHA-256 is required.")
    data = read_json_file(path, expected=expected)
    if (not isinstance(data, dict)
            or set(data) != {"version", "repository", "revision", "filename", "bytes",
                             "sha256", "license", "format", "language"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["repository"], str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", data["repository"])
            or not _revision(data["revision"])
            or not isinstance(data["language"], str)
            or not re.fullmatch(r"[A-Za-z0-9_]{1,32}", data["language"])
            or data["filename"] != data["language"] + ".traineddata"
            or not _file_metadata({"bytes": data["bytes"], "sha256": data["sha256"]}, MAX_MODEL_BYTES)
            or data["license"] not in ("apache-2.0", "mit")
            or data["format"] != "tesseract-lstm"):
        raise ModelError("Invalid trusted OCR model catalog.")
    return data


def read_ocr_runtime(path, expected, model):
    """Require a separately approved native CPU release for the exact model."""
    if not is_digest(expected):
        raise ModelError("An independent OCR runtime SHA-256 is required.")
    data = read_json_file(path, expected=expected)
    if (not isinstance(data, dict)
            or set(data) != {"version", "runtime", "backend", "revision", "os", "arch",
                             "license", "files", "model_sha256", "memory_mib"}
            or type(data["version"]) is not int or data["version"] != 1
            or data["runtime"] != "tesseract" or data["backend"] != "cpu"
            or not _revision(data["revision"]) or data["os"] != system_name()
            or data["arch"] != native_arch() or data["arch"] not in ("x86_64", "arm64")
            or data["license"] not in ("apache-2.0", "mit")
            or data["model_sha256"] != model["sha256"]
            or type(data["memory_mib"]) is not int or not 128 <= data["memory_mib"] <= 512):
        raise ModelError("The approved native CPU OCR runtime is incompatible.")
    files = data["files"]
    binary = native_executable("tesseract")
    if not isinstance(files, dict) or not 1 <= len(files) <= 32 or binary not in files:
        raise ModelError("The OCR runtime requires a native binary and file digests.")
    names = set()
    for name, entry in files.items():
        if (not safe_name(name) or name.casefold() in names
                or (name != binary and not _library_name(name))
                or not _file_metadata(entry, MAX_RUNTIME_BYTES)):
            raise ModelError("Invalid OCR runtime file entry.")
        names.add(name.casefold())
    if sum(entry["bytes"] for entry in files.values()) > MAX_RUNTIME_BYTES:
        raise ModelError("The OCR runtime exceeds its size limit.")
    return data


def _check_traineddata(path):
    """Reject data that lacks a bounded Tesseract component table and LSTM."""
    with path.open("rb") as stream:
        size = path.stat().st_size
        count = int.from_bytes(stream.read(4), "little")
        if not 18 <= count <= 64:
            raise ModelError("The OCR model has an incompatible component table.")
        table = stream.read(count * 8)
        if len(table) != count * 8:
            raise ModelError("The OCR model component table is incomplete.")
        offsets = [int.from_bytes(table[index:index + 8], "little", signed=True)
                   for index in range(0, len(table), 8)]
        present = [offset for offset in offsets if offset != -1]
        if (offsets[17] == -1 or any(not 4 + len(table) <= offset < size for offset in present)
                or present != sorted(set(present))):
            raise ModelError("The OCR model has invalid LSTM component offsets.")


def _copy_model(source, model, destination, checkpoint, *, readonly=False):
    checked_file(source, checkpoint, expected=model["sha256"], size=model["bytes"],
                 destination=destination, readonly=readonly)
    _check_traineddata(destination)


def _copy_runtime(source, runtime, destination, checkpoint, *, readonly=False):
    binary = native_executable("tesseract")
    for name, entry in runtime["files"].items():
        target = destination / name
        checked_file(source / name, checkpoint, expected=entry["sha256"], size=entry["bytes"],
                     destination=target, readonly=readonly, executable=name == binary)
        check_native_binary(target, shared_library=name != binary)
    return destination / binary


def _release_id(pins):
    return digest(pins)


@dataclass(frozen=True)
class OCRRelease:
    root: Path
    pins: dict
    model: dict
    runtime: dict

    def stage(self, directory, checkpoint):
        current = approved_release()
        if current.pins != self.pins:
            raise ModelError("The OCR release approval changed.")
        require_disk_space(directory, self.model["bytes"] +
                           sum(entry["bytes"] for entry in self.runtime["files"].values()))
        model_dir, program_dir = directory / "model", directory / "program"
        model_dir.mkdir(mode=0o700)
        program_dir.mkdir(mode=0o700)
        _copy_model(self.root / "model" / self.model["filename"], self.model,
                    model_dir / self.model["filename"], checkpoint, readonly=True)
        binary = _copy_runtime(self.root / "runtime", self.runtime, program_dir,
                               checkpoint, readonly=True)
        if approved_release().pins != self.pins:
            raise ModelError("The OCR release approval changed.")
        return binary, model_dir


def _read_release(root, pins):
    regular_file(root / "catalog.json", readonly=True)
    regular_file(root / "runtime.json", readonly=True)
    model = read_ocr_catalog(root / "catalog.json", pins["catalog"])
    runtime = read_ocr_runtime(root / "runtime.json", pins["runtime"], model)
    files = [(root / "model" / model["filename"], model["bytes"])]
    files.extend((root / "runtime" / name, entry["bytes"]) for name, entry in runtime["files"].items())
    for path, size in files:
        _, info = regular_file(path, readonly=True)
        if info.st_size != size:
            raise ModelError("An approved OCR file has the wrong byte count.")
    return OCRRelease(root, pins, model, runtime)


def approved_release():
    try:
        root = _trust_directory()
        pin, info = regular_file(root / PIN_NAME)
    except FileNotFoundError as exc:
        raise ModelError("No independently approved CPU OCR catalog and runtime are installed.") from exc
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ModelError("The OCR approval file must be private.")
    pins = read_json_file(pin)
    if (not isinstance(pins, dict) or set(pins) != {"catalog", "runtime"}
            or not all(is_digest(value) for value in pins.values())):
        raise ModelError("Invalid local OCR approval.")
    return _read_release(plain_path(root / _release_id(pins)), pins)


def install_ocr(catalog, catalog_digest, model_file, runtime_dir, runtime_digest):
    """Manual offline import. No inference or native program execution."""
    model = read_ocr_catalog(catalog, catalog_digest)
    runtime_dir = plain_path(runtime_dir)
    runtime = read_ocr_runtime(runtime_dir / "runtime.json", runtime_digest, model)
    model_file, _ = regular_file(model_file)
    if model_file.name != model["filename"]:
        raise ModelError("The OCR model filename does not match the trusted catalog.")
    pins = {"catalog": catalog_digest, "runtime": runtime_digest}
    root = _trust_directory(create=True)
    destination = root / _release_id(pins)
    require_disk_space(root, model["bytes"] + sum(entry["bytes"] for entry in runtime["files"].values()))
    with tempfile.TemporaryDirectory(prefix=".ocr-import-", dir=root) as temp:
        staged = Path(temp) / "release"
        staged.mkdir(mode=0o700)
        (staged / "model").mkdir(mode=0o700)
        (staged / "runtime").mkdir(mode=0o700)
        checked_file(catalog, lambda: None, expected=catalog_digest, destination=staged / "catalog.json")
        checked_file(runtime_dir / "runtime.json", lambda: None, expected=runtime_digest,
                     destination=staged / "runtime.json")
        _copy_model(model_file, model, staged / "model" / model["filename"], lambda: None)
        _copy_runtime(runtime_dir, runtime, staged / "runtime", lambda: None)
        try:
            rename_no_replace(staged, destination)
        except FileExistsError:
            existing = _read_release(destination, pins)
            checked_file(existing.root / "model" / model["filename"], lambda: None,
                         expected=model["sha256"], size=model["bytes"], readonly=True)
            for name, entry in runtime["files"].items():
                checked_file(existing.root / "runtime" / name, lambda: None,
                             expected=entry["sha256"], size=entry["bytes"], readonly=True)
        fd, name = tempfile.mkstemp(prefix=".ocr-pin-", dir=root)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                json.dump(pins, stream)
            os.replace(name, root / PIN_NAME)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    return approved_release()


def _crop_image(source, box, destination=None):
    """Decode only a bounded PNG or JPEG. Strip metadata from the crop."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise ObservationError("Install the local Pillow package for image crops.") from exc
    with Image.open(source, formats=("PNG", "JPEG")) as image:
        width, height = image.size
        x, y, w, h = box
        if (getattr(image, "n_frames", 1) != 1 or width * height > MAX_IMAGE_PIXELS
                or x + w > width or y + h > height):
            raise ObservationError("The crop or source image exceeds its permitted bounds.")
        if image.getexif().get(274, 1) != 1:
            raise ObservationError("Save an upright image before you select its crop bounds.")
        if destination is not None:
            region = image.crop((x, y, x + w, y + h))
            # Flatten visible pixels. Dropping alpha could expose colors
            # which were invisible in the source image.
            if "A" in region.getbands() or "transparency" in region.info:
                layer = region.convert("RGBA")
                opaque = Image.new("RGBA", layer.size, "white")
                opaque.alpha_composite(layer)
                cropped = opaque.convert("RGB")
            else:
                cropped = region.convert("RGB")
            cropped.info.clear()
            cropped.save(destination, format="PNG")
        return width, height


def _bounded_output(command, directory, env, checkpoint, memory, limit, seconds):
    with subprocess.Popen(bounded_command(command, memory + 256), cwd=directory, env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          start_new_session=os.name != "nt",
                          creationflags=background_process_flags()) as child:
        def read(monitor):
            output = child.stdout.read(limit + 1)
            if len(output) > limit:
                raise ObservationError("The perception result exceeds its evidence limit.")
            while monitor.is_running():
                checkpoint()
                time.sleep(0.005)
            return output

        output = supervise(child, read, checkpoint, memory * MIB, private_session=True,
                           cpu_seconds=seconds)
        if child.returncode != 0:
            raise ObservationError("The local perception process failed.")
    return output


def _crop_worker():
    # The parent passes only paths inside its private directory and a
    # previously validated rectangle. Native decoders run outside the API.
    try:
        source, target, bounds = sys.argv[2:]
        size = _crop_image(Path(source), json.loads(bounds), Path(target) if target else None)
        result = {"size": size}
    except ObservationError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "The local image is not a supported still PNG or JPEG."}
    print(json.dumps(result, ensure_ascii=True), flush=True)


def _decode_crop(source, box, checkpoint, destination=None):
    deadline = time.monotonic() + CROP_SECONDS

    def check():
        checkpoint()
        if time.monotonic() >= deadline:
            raise ObservationError("The local image decoder timed out.")

    check()
    if memory_capacity_mib() < CROP_MEMORY_MIB:
        raise ObservationError("There is insufficient available RAM for the image decoder.")
    bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); "
                 "from emberos.perception_ocr import _crop_worker; _crop_worker()")
    command = [sys.executable, "-I", "-B", "-c", bootstrap, str(ROOT_DIR), str(source),
               str(destination) if destination is not None else "", json.dumps(box)]
    raw = _bounded_output(command, source.parent, None, check, CROP_MEMORY_MIB, 1024, CROP_SECONDS)
    data = json.loads(raw)
    if set(data) == {"error"}:
        raise ObservationError(data["error"])
    if (set(data) != {"size"} or not isinstance(data["size"], list) or len(data["size"]) != 2
            or any(type(value) is not int or value <= 0 for value in data["size"])):
        raise ObservationError("The local image decoder returned invalid evidence.")
    return tuple(data["size"])


@dataclass(frozen=True)
class CropGrant:
    ident: str
    path: str
    box: tuple
    sha256: str
    version: str
    size: tuple

    @classmethod
    def issue(cls, path, box, checkpoint):
        path = local_path(path)
        from emberos.snapshot import private_recovery_path
        if private_recovery_path(path):
            raise ObservationError("Select an image outside the recovery storage.")
        if (not isinstance(box, (tuple, list)) or len(box) != 4
                or any(type(value) is not int or not 0 <= value <= MAX_IMAGE_PIXELS for value in box)
                or not 0 < box[2] * box[3] <= MAX_CROP_PIXELS):
            raise ObservationError("Specify one bounded image crop in pixels.")
        box = tuple(box)
        version = path_observation((path,))
        with tempfile.TemporaryDirectory(prefix="ember-crop-") as temp:
            staged = Path(temp) / "image"
            sha = checked_file(path, checkpoint, maximum=MAX_IMAGE_BYTES, destination=staged)
            size = _decode_crop(staged, box, checkpoint)
        if path_observation((path,)) != version:
            raise ObservationError("The source image changed. Share it again.")
        return cls(uuid4().hex, path, box, sha, version, size)

    def public(self):
        return {"crop_id": self.ident, "path": self.path, "bounds": self.box,
                "image_size": self.size}

    def check_source(self):
        if path_observation((self.path,)) != self.version:
            raise ObservationError("The source image changed. Share it again.")

    def binding(self, release):
        self.check_source()
        return digest({"crop": self.public(), "sha256": self.sha256, "version": self.version,
                       "release": release.pins})

    def read(self, release, checkpoint):
        deadline = time.monotonic() + OCR_SECONDS

        def check():
            checkpoint()
            if time.monotonic() >= deadline:
                raise ObservationError("The CPU OCR request timed out.")

        with tempfile.TemporaryDirectory(prefix="ember-ocr-") as temp:
            directory = Path(temp)
            source, crop = directory / "image", directory / "crop.png"
            checked_file(self.path, check, expected=self.sha256, maximum=MAX_IMAGE_BYTES, destination=source)
            if _decode_crop(source, self.box, check, crop) != self.size:
                raise ObservationError("The source image changed.")
            source.chmod(0o600)
            source.unlink()
            check()
            memory = release.runtime["memory_mib"]
            if memory_capacity_mib() < memory:
                raise ObservationError("There is insufficient available RAM for CPU OCR.")
            binary, model_dir = release.stage(directory, check)
            # Do not inherit library injection, proxy or remote runtime settings.
            env = {"PATH": str(binary.parent) + os.pathsep + os.defpath,
                   "TESSDATA_PREFIX": str(model_dir)}
            env["OMP_THREAD_LIMIT"] = env["OMP_NUM_THREADS"] = str(min(2, available_cpus()))
            if os.name == "nt":
                system_root = os.environ.get("SystemRoot")
                if not system_root:
                    raise ObservationError("The Windows system directory is unavailable.")
                env.update(SystemRoot=system_root, WINDIR=system_root,
                           PATH=str(binary.parent) + os.pathsep + str(Path(system_root) / "System32"))
            else:
                env["DYLD_LIBRARY_PATH" if system_name() == "macos" else "LD_LIBRARY_PATH"] = str(binary.parent)
            command = [str(binary), str(crop), "stdout", "--tessdata-dir", str(model_dir),
                       "-l", release.model["language"], "--oem", "1"]
            check()
            result = _bounded_output(command, directory, env, check, memory, MAX_TEXT_BYTES, OCR_SECONDS)
            check()
            if approved_release().pins != release.pins or path_observation((self.path,)) != self.version:
                raise ObservationError("The image or OCR approval changed.")
            return {"observation_id": uuid4().hex, "crop_id": self.ident, "bounds": self.box,
                    "text": result.decode("utf-8"), "kind": "ocr_text"}


def main():
    parser = argparse.ArgumentParser(description="Import independently verified offline CPU OCR files.")
    parser.add_argument("catalog", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--runtime-sha256", required=True)
    args = parser.parse_args()
    try:
        install_ocr(args.catalog, args.catalog_sha256, args.model, args.runtime, args.runtime_sha256)
    except (ModelError, OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
    print("The CPU OCR catalog and runtime passed local import checks.")


if __name__ == "__main__":
    main()
