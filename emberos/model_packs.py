"""Discover and verify local model packs without imports from inference runtimes."""
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
import platform
import re
import sys

from emberos.config import Config
from emberos.policy import parse_json

FAMILIES = frozenset(("needle-3", "bonsai-1.7b", "bonsai-2-2b", "bitnet"))
CAPABILITIES = frozenset(("proposals", "text"))
MIB = 1024 * 1024


class ModelError(RuntimeError):
    """The local inference capability cannot complete the request."""


class ModelTimeout(ModelError):
    """The local model request or attempt exceeded its deadline."""


def native_arch():
    return {"amd64": "x86_64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower())


def system_name():
    return "windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else sys.platform


def _member(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ModelError("Invalid model pack path.")
    candidate = root / name
    path = candidate.resolve()
    if path != candidate.absolute() or not path.is_relative_to(root) or not path.is_file():
        raise ModelError("Missing file or invalid path in the model pack.")
    return path


def _hashes(root, entries):
    if not isinstance(entries, dict) or not entries or len(entries) > 1024:
        raise ModelError("Invalid model pack checksum list.")
    result = {}
    for name, value in entries.items():
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ModelError("Invalid SHA-256 checksum in the model pack.")
        path = _member(root, name)
        if path in result:
            raise ModelError("Duplicate file in the model pack.")
        result[path] = value
    return result


def file_digest(path, checkpoint):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(MIB):
            checkpoint()
            digest.update(block)
    return digest.hexdigest()


def check_gguf(path):
    with path.open("rb") as stream:
        header = stream.read(24)
    if (len(header) != 24 or header[:4] != b"GGUF"
            or int.from_bytes(header[4:8], "little") not in (2, 3)
            or not int.from_bytes(header[8:16], "little")):
        raise ModelError("The local model must use GGUF version 2 or 3 with tensors.")
    if path.stat().st_size <= len(header):
        raise ModelError("The GGUF file is incomplete.")


@dataclass(frozen=True)
class ModelPack:
    family: str
    model: Path
    cpu_binary: Path
    memory_mib: int
    hashes: dict
    capabilities: frozenset = CAPABILITIES
    root: Path | None = None
    accelerator: dict | None = None

    @property
    def weight_bytes(self):
        return self.model.stat().st_size

    def verify(self, checkpoint):
        binary = self.cpu_binary
        if binary is None or not binary.is_file() or not os.access(binary, os.X_OK):
            raise ModelError("The native model executable is unavailable.")
        check_gguf(self.model)
        verify_files(self.hashes, checkpoint)
        checkpoint()

    def cuda_build(self, checkpoint):
        if self.root is None or self.accelerator is None:
            return None
        data = self.accelerator
        if not isinstance(data, dict) or data.get("backend") != "cuda":
            raise ModelError("Invalid accelerator description.")
        binary = _member(self.root, data.get("binary"))
        files = _hashes(self.root, data.get("files"))
        memory = data.get("memory_mib")
        if (binary == self.cpu_binary or binary not in files or not os.access(binary, os.X_OK)
                or type(memory) is not int or memory < 1):
            raise ModelError("Invalid CUDA executable or memory requirement.")
        verify_files(files, checkpoint)
        return binary, memory


def verify_files(files, checkpoint):
    for path, expected in files.items():
        checkpoint()
        before = path.stat()
        if file_digest(path, checkpoint) != expected:
            raise ModelError("A model pack file failed its SHA-256 check.")
        after = path.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ModelError("A model pack file changed during verification.")


def read_pack(directory):
    root = directory.resolve()
    manifest = root / "pack.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise ModelError("The model pack manifest must be a local file.")
    with manifest.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ModelError("The model pack manifest is too large.")
    try:
        data = parse_json(raw)
    except (ValueError, RecursionError) as exc:
        raise ModelError("Invalid model pack manifest.") from exc
    if not isinstance(data, dict):
        raise ModelError("Invalid model pack manifest.")
    family = data.get("family")
    runtime = data.get("runtime")
    if (not isinstance(family, str) or family not in FAMILIES
            or runtime != ("bitnet" if family == "bitnet" else "llama.cpp")
            or data.get("os") != system_name() or data.get("arch") != native_arch()
            or type(data.get("version")) is not int or data["version"] != 1):
        raise ModelError("The model pack family, runtime, OS or architecture is incompatible.")

    model = _member(root, data.get("model"))
    binary = _member(root, data.get("cpu_binary"))
    hashes = _hashes(root, data.get("files"))
    if model not in hashes or binary not in hashes:
        raise ModelError("The model and CPU executable require checksums.")
    memory = data.get("memory_mib")
    if type(memory) is not int or memory < 1 or memory * MIB < model.stat().st_size:
        raise ModelError("Invalid model memory requirement.")
    capabilities = data.get("capabilities")
    if (not isinstance(capabilities, list) or not capabilities
            or any(not isinstance(value, str) or value not in CAPABILITIES
                   for value in capabilities)):
        raise ModelError("Invalid model pack capabilities.")
    return ModelPack(family, model, binary, memory, hashes,
                     frozenset(capabilities), root, data.get("accelerator"))


def _linux_cgroup_capacity(capacity):
    """Check the current memory controller and each visible ancestor."""
    try:
        memberships = [line.split(":", 2) for line in
                       Path("/proc/self/cgroup").read_text().splitlines()]
        mounts = Path("/proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return capacity

    def mount_path(value):
        return Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value))

    for mount in mounts:
        fields, filesystem = mount.split(" - ", 1)
        parts = fields.split()
        kind, _, options = filesystem.split(maxsplit=2)
        if kind == "cgroup2":
            membership = next((value for _, controllers, value in memberships
                               if not controllers), None)
            maximum, usage = "memory.max", "memory.current"
        elif kind == "cgroup" and "memory" in options.split(","):
            membership = next((value for _, controllers, value in memberships
                               if "memory" in controllers.split(",")), None)
            maximum, usage = "memory.limit_in_bytes", "memory.usage_in_bytes"
        else:
            continue
        if membership is None:
            continue
        root, point = mount_path(parts[3]), mount_path(parts[4])
        group = Path(membership)
        if not group.is_relative_to(root):
            continue
        directory = (point / group.relative_to(root)).resolve()
        point = point.resolve()
        if not directory.is_relative_to(point):
            continue
        for path in (directory, *directory.parents):
            if not path.is_relative_to(point):
                break
            try:
                limit = (path / maximum).read_text().strip()
                if limit != "max":
                    used = int((path / usage).read_text())
                    capacity = min(capacity, max(0, int(limit) - used))
            except (OSError, ValueError):
                continue
    return capacity


def memory_capacity_mib():
    """Use current available RAM and process address-space limits."""
    if sys.platform.startswith("linux"):
        with open("/proc/meminfo", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemAvailable:"):
                    capacity = int(line.split()[1]) * 1024
                    break
            else:
                raise ModelError("Cannot determine the available model memory.")
        capacity = _linux_cgroup_capacity(capacity)
    else:
        try:
            import psutil
        except ImportError as exc:
            raise ModelError("Native model inspection requires the local psutil package.") from exc
        capacity = psutil.virtual_memory().available
    if os.name != "nt":
        import resource
        limit, _ = resource.getrlimit(resource.RLIMIT_AS)
        if limit != resource.RLIM_INFINITY:
            capacity = min(capacity, limit)
    return capacity // MIB


def discover_packs(config, legacy_binary, checkpoint, purpose="text"):
    """Return compatible packs in order of actual weight size."""
    family = config.model_family
    if purpose not in CAPABILITIES:
        raise ModelError("Unknown local model capability.")
    if not isinstance(family, str) or family not in FAMILIES | {"auto"}:
        raise ModelError("Unknown local model family.")
    packs = []
    directory = config.resolve_path(config.model_pack_dir)
    if directory.is_dir():
        for candidate in directory.iterdir():
            checkpoint()
            if candidate.is_symlink() or not (candidate / "pack.json").is_file():
                continue
            try:
                pack = read_pack(candidate)
            except (OSError, ModelError):
                continue
            if family in ("auto", pack.family) and purpose in pack.capabilities:
                packs.append(pack)
    # Preserve the configured BitNet path for existing installations.
    legacy = config.abs_model_path
    if family in ("auto", "bitnet") and legacy.is_file() and legacy_binary.is_file():
        # A legacy pack has no measured requirement. Reserve space for its
        # weights, context and runtime before the actual process memory check.
        memory = (legacy.stat().st_size + MIB - 1) // MIB + config.context_size // 4 + 256
        packs.append(ModelPack("bitnet", legacy, legacy_binary, memory, {}))
    if not packs:
        raise ModelError("No compatible local model pack is available. Direct commands remain available.")
    capacity = min(config.model_memory_mib, memory_capacity_mib())
    fits = [pack for pack in packs if pack.memory_mib <= capacity]
    if not fits:
        raise ModelError("The local model packs exceed the current memory limit.")
    if config.model_path != Config().model_path and family == "auto":
        fits.sort(key=lambda pack: (pack.model != legacy, pack.weight_bytes,
                                   not pack.hashes, str(pack.model)))
    else:
        fits.sort(key=lambda pack: (pack.weight_bytes, not pack.hashes, str(pack.model)))
    return fits


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Verify an offline model pack.")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--cuda", action="store_true")
    args = parser.parse_args()
    try:
        pack = read_pack(args.directory)
        pack.verify(lambda: None)
        if args.cuda:
            if pack.cuda_build(lambda: None) is None:
                raise ModelError("The model pack has no CUDA build.")
    except (OSError, ModelError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Verified local files for {pack.family}. Live runtime compatibility requires a native check.")


if __name__ == "__main__":
    main()
