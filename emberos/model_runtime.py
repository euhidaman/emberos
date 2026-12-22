"""Approve native runtime releases independently of the publisher weight catalog."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from emberos.config import MODEL_RUNTIME_TRUST_DIR
from emberos.model_catalog import (
    MIB, SERVER_RUNTIMES, ModelError, checked_file, ensure_directory, is_digest, load_catalog,
    native_arch, plain_path, read_json_file, regular_file, require_disk_space, safe_name, system_name,
)
from emberos.platform_runtime import (
    native_executable, protect_runtime_directory, rename_no_replace,
)

# This directory is part of the local installation, outside all model packs.
# Only the explicit install-runtime command writes approval pins.
TRUST_DIR = MODEL_RUNTIME_TRUST_DIR
MAX_RUNTIME_BYTES = 2 * 1024 * MIB


def _trust_directory(*, create=False):
    if create:
        ensure_directory(TRUST_DIR)
    path = plain_path(TRUST_DIR)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ModelError("Invalid local runtime trust directory.")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ModelError("The runtime trust directory must belong to the user and have mode 0700.")
    if create:
        protect_runtime_directory(path)
    return path


def _pin_name(runtime, backend):
    return f"{runtime}-{backend}.pin"


def _read_pin(runtime, backend):
    try:
        path, info = regular_file(_trust_directory() / _pin_name(runtime, backend))
    except FileNotFoundError as exc:
        raise ModelError(f"No independently approved {runtime} {backend} release is installed.") from exc
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ModelError("The native runtime approval file must be private.")
    digest = read_json_file(path)
    if not is_digest(digest):
        raise ModelError("Invalid local runtime approval.")
    return digest


def _mach_binary(stream, header, machine, file_size, file_type):
    def thin(value):
        return (len(value) >= 16 and value[:4] == b"\xcf\xfa\xed\xfe"
                and int.from_bytes(value[4:8], "little") == machine
                and int.from_bytes(value[12:16], "little") == file_type)

    if thin(header):
        return True
    if header[:4] not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        return False
    count = int.from_bytes(header[4:8], "big")
    if not 1 <= count <= 32:
        return False
    width = 8 if header[:4] == b"\xca\xfe\xba\xbf" else 4
    entry_size = 32 if width == 8 else 20
    stream.seek(8)
    entries = stream.read(count * entry_size)
    if len(entries) != count * entry_size:
        return False
    for index in range(count):
        entry = entries[index * entry_size:(index + 1) * entry_size]
        if int.from_bytes(entry[:4], "big") != machine:
            continue
        offset = int.from_bytes(entry[8:8 + width], "big")
        length = int.from_bytes(entry[8 + width:8 + 2 * width], "big")
        if offset < 8 + len(entries) or length < 32 or offset + length > file_size:
            return False
        stream.seek(offset)
        if thin(stream.read(32)):
            return True
    return False


def check_native_binary(path, *, shared_library=False):
    """Reject scripts, foreign OS binaries and incompatible CPU architectures."""
    path, info = regular_file(path)
    arch = native_arch()
    system = system_name()
    valid = False
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) >= 64 and arch in ("x86_64", "arm64"):
            if system == "linux":
                machine = 62 if arch == "x86_64" else 183
                valid = (header[:6] == b"\x7fELF\x02\x01"
                         and int.from_bytes(header[16:18], "little") in ((3,) if shared_library else (2, 3))
                         and int.from_bytes(header[18:20], "little") == machine)
            elif system == "macos":
                machine = 0x01000007 if arch == "x86_64" else 0x0100000C
                valid = _mach_binary(stream, header, machine, info.st_size, 6 if shared_library else 2)
            elif system == "windows" and header[:2] == b"MZ":
                offset = int.from_bytes(header[60:64], "little")
                if 64 <= offset <= min(info.st_size - 26, MIB):
                    stream.seek(offset)
                    pe = stream.read(26)
                    machine = 0x8664 if arch == "x86_64" else 0xAA64
                    flags = int.from_bytes(pe[22:24], "little")
                    valid = (pe[:4] == b"PE\0\0"
                             and int.from_bytes(pe[4:6], "little") == machine
                             and bool(flags & 2) and bool(flags & 0x2000) == shared_library
                             and pe[24:26] == b"\x0b\x02")
    if not valid:
        kind = "shared library" if shared_library else "executable"
        raise ModelError(f"The runtime must be a native {kind} for this OS and CPU architecture.")


def _library_name(name):
    if system_name() == "windows":
        return name.lower().endswith(".dll")
    if system_name() == "macos":
        return name.endswith(".dylib")
    return re.fullmatch(r".+\.so(?:\.[0-9]+)*", name) is not None


@dataclass(frozen=True)
class RuntimeRelease:
    root: Path
    digest: str
    runtime: str
    backend: str
    revision: str
    files: dict
    models: dict

    @property
    def byte_count(self):
        return sum(metadata["bytes"] for metadata in self.files.values())

    def check_model(self, entry, identity):
        support = self.models.get(entry.family)
        if (support is None or support["sha256"] != entry.sha256
                or identity != (support["architecture"], support["file_type"])):
            raise ModelError("The approved runtime does not support this exact GGUF model.")

    @property
    def binary(self):
        return self.root / native_executable("llama-server")

    def check_files(self, checkpoint, *, destination=None, readonly=False):
        binary_name = self.binary.name
        for name, metadata in self.files.items():
            checked_file(self.root / name, checkpoint,
                         expected=metadata["sha256"], size=metadata["bytes"],
                         destination=None if destination is None else destination / name,
                         readonly=readonly, executable=name == binary_name)
        binary = self.binary if destination is None else destination / binary_name
        check_native_binary(binary)
        if destination is not None and not os.access(binary, os.X_OK):
            raise ModelError("The approved native server cannot execute from local storage.")
        return binary

    def require_approval(self):
        if _read_pin(self.runtime, self.backend) != self.digest:
            raise ModelError("The native runtime approval changed.")

    def stage(self, directory, checkpoint):
        self.require_approval()
        require_disk_space(directory.parent, self.byte_count)
        directory.mkdir(mode=0o700)
        binary = self.check_files(checkpoint, destination=directory, readonly=True)
        self.require_approval()
        return binary


def read_release(directory, digest, *, readonly=False):
    """A caller must supply a digest from the independent trust boundary."""
    if not is_digest(digest):
        raise ModelError("An independent lowercase SHA-256 of runtime.json is required.")
    root = plain_path(directory)
    manifest, _ = regular_file(root / "runtime.json", readonly=readonly)
    data = read_json_file(manifest, expected=digest)
    required = {"version", "runtime", "backend", "revision", "os", "arch",
                "files", "models"}
    if (not isinstance(data, dict) or set(data) != required
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["runtime"], str) or data["runtime"] not in SERVER_RUNTIMES
            or data["backend"] not in ("cpu", "cuda")
            or not isinstance(data["revision"], str)
            or not re.fullmatch(r"[0-9a-f]{40}", data["revision"])
            or data["os"] != system_name() or data["arch"] != native_arch()
            or data["arch"] not in ("x86_64", "arm64")):
        raise ModelError("The approved runtime manifest is incompatible.")
    catalog = load_catalog()
    models = data["models"]
    if not isinstance(models, dict) or not models:
        raise ModelError("The runtime release requires exact model support and memory limits.")
    fields = {"sha256", "architecture", "file_type", "memory_mib"}
    if data["backend"] == "cuda":
        fields.add("device_memory_mib")
    for family, support in models.items():
        model = catalog.get(family)
        if (model is None or model.runtime != data["runtime"]
                or not isinstance(support, dict) or set(support) != fields
                or support["sha256"] != model.sha256
                or not isinstance(support["architecture"], str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", support["architecture"])
                or (support["file_type"] is not None and
                    (type(support["file_type"]) is not int
                     or not 0 <= support["file_type"] <= 0xffffffff))
                or type(support["memory_mib"]) is not int
                or not 1 <= support["memory_mib"] <= 32768
                or support["memory_mib"] * MIB < model.bytes):
            raise ModelError("The runtime does not declare compatible model support and memory.")
        if data["backend"] == "cuda" and (type(support["device_memory_mib"]) is not int
                                            or not 1 <= support["device_memory_mib"] <= 32768):
            raise ModelError("The CUDA release requires per-model device memory limits.")
    files = data["files"]
    binary_name = native_executable("llama-server")
    if not isinstance(files, dict) or binary_name not in files or not 1 <= len(files) <= 128:
        raise ModelError("The runtime release requires a native server and file digests.")
    names = set()
    total = 0
    for name, metadata in files.items():
        if (not safe_name(name) or name.casefold() in names
                or (name != binary_name and not _library_name(name))
                or not isinstance(metadata, dict) or set(metadata) != {"bytes", "sha256"}
                or type(metadata["bytes"]) is not int or metadata["bytes"] <= 0
                or not is_digest(metadata["sha256"])):
            raise ModelError("Invalid native runtime file entry.")
        names.add(name.casefold())
        total += metadata["bytes"]
    if total > MAX_RUNTIME_BYTES:
        raise ModelError("The native runtime release exceeds its size limit.")
    return RuntimeRelease(root, digest, data["runtime"], data["backend"], data["revision"],
                          files, models)


def install_runtime(directory, digest, *, family=None):
    """Explicit local operator command. Never call this from model or query code."""
    release = read_release(directory, digest)
    if family is not None and family not in release.models:
        raise ModelError("The native runtime release does not support the selected model family.")
    # No program executes during installation. The operator supplies the
    # independent manifest digest and confirms the release's native evidence.
    root = _trust_directory(create=True)
    destination = root / digest
    require_disk_space(root, release.byte_count + 65536)
    with tempfile.TemporaryDirectory(prefix=".runtime-import-", dir=root) as temporary:
        staged = Path(temporary) / "release"
        staged.mkdir(mode=0o700)
        checked_file(release.root / "runtime.json", lambda: None,
                     expected=digest, maximum=65536, destination=staged / "runtime.json")
        release.check_files(lambda: None, destination=staged)
        try:
            rename_no_replace(staged, destination)
        except FileExistsError:
            existing = read_release(destination, digest, readonly=True)
            existing.check_files(lambda: None, readonly=True)
        # Publish the approval only after all files have passed.
        pin = root / _pin_name(release.runtime, release.backend)
        fd, name = tempfile.mkstemp(prefix=".pin-", dir=root)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                json.dump(digest, stream)
            os.replace(name, pin)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    return read_release(destination, digest, readonly=True)


def find_runtime(entry, backend):
    digest = _read_pin(entry.runtime, backend)
    release = read_release(_trust_directory() / digest, digest, readonly=True)
    if (release.runtime != entry.runtime or release.backend != backend
            or entry.family not in release.models):
        raise ModelError(f"The approved {backend} runtime does not support {entry.family}.")
    for name, metadata in release.files.items():
        _, info = regular_file(release.root / name, readonly=True)
        if info.st_size != metadata["bytes"]:
            raise ModelError("An approved native runtime file has the wrong byte count.")
    return release
