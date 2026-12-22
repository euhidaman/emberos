"""Discover and install publisher-verified offline model data."""
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from emberos.config import Config, load_config
from emberos.model_catalog import (
    CAPABILITIES, MIB, NEEDLE_DISABLED, CatalogModel, ModelError, ModelTimeout, check_gguf,
    ensure_directory, file_digest, load_catalog, native_arch, plain_path, require_disk_space, system_name, verify_files,
)
from emberos.model_runtime import RuntimeRelease, find_runtime, install_runtime
from emberos.platform_runtime import rename_no_replace


@dataclass(frozen=True)
class ModelPack:
    entry: CatalogModel
    model: Path
    runtime: RuntimeRelease
    accelerator: RuntimeRelease | None = None

    @property
    def family(self):
        return self.entry.family

    @property
    def weight_bytes(self):
        return self.entry.bytes

    @property
    def memory_mib(self):
        return self.runtime.models[self.family]["memory_mib"]

    def stage(self, directory, checkpoint):
        """Launch only from private copies of the verified data and runtime."""
        require_disk_space(directory, self.entry.bytes + self.runtime.byte_count)
        model = directory / self.entry.filename
        identity = self.entry.verify(self.model, checkpoint, destination=model, readonly=True)
        self.runtime.check_model(self.entry, identity)
        binary = self.runtime.stage(directory / "cpu", checkpoint)
        return model, binary, identity

    def cuda_build(self, directory, identity, checkpoint):
        if self.accelerator is None:
            return None
        self.accelerator.check_model(self.entry, identity)
        binary = self.accelerator.stage(directory / "cuda", checkpoint)
        return binary, self.accelerator.models[self.family]["device_memory_mib"]


def read_pack(directory):
    """Read data only. No pack manifest can select a runtime or a digest."""
    root = plain_path(directory)
    entry = load_catalog().get(root.name)
    if entry is None:
        raise ModelError("The model pack family is incompatible with the publisher catalog.")
    model = entry.check_path(root / entry.filename)
    return entry, model


def install_model(family, source, config):
    entry = load_catalog().get(family)
    if entry is None:
        raise ModelError("Unknown model family in the publisher catalog.")
    # Reject bad media before creating any installation directory.
    source = entry.check_path(source)
    if not isinstance(config.model_pack_dir, str) or not config.model_pack_dir:
        raise ModelError("Invalid local model pack directory configuration.")
    root = ensure_directory(config.resolve_path(config.model_pack_dir))
    destination = root / family
    try:
        destination.lstat()
    except FileNotFoundError:
        pass
    else:
        installed, path = read_pack(destination)
        installed.verify(path, lambda: None, readonly=True)
        entry.verify(source, lambda: None)
        return path
    require_disk_space(root, entry.bytes)
    with tempfile.TemporaryDirectory(prefix=".import-", dir=root) as temporary:
        staged = Path(temporary) / family
        staged.mkdir(mode=0o700)
        entry.verify(source, lambda: None, destination=staged / entry.filename)
        rename_no_replace(staged, destination)
    return destination / entry.filename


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


def discover_packs(config, checkpoint, purpose="text"):
    """Use only the installed catalog and independently approved native releases."""
    catalog = load_catalog()
    family = config.model_family
    if not isinstance(purpose, str) or purpose not in CAPABILITIES:
        raise ModelError("Unknown local model capability.")
    if not isinstance(family, str) or family not in set(catalog) | {"auto"}:
        raise ModelError("Unknown local model family.")
    if family != "auto" and catalog[family].runtime == "cactus":
        raise ModelError(NEEDLE_DISABLED)
    packs = []
    failures = []
    directory = config.resolve_path(config.model_pack_dir)
    try:
        directory = plain_path(directory)
    except FileNotFoundError:
        pass
    for entry in catalog.values():
        checkpoint()
        if family not in ("auto", entry.family) or purpose not in entry.capabilities:
            continue
        paths = [directory / entry.family / entry.filename]
        if entry.runtime == "bitnet":
            paths.append(config.abs_model_path)
        for path in dict.fromkeys(paths):
            try:
                if entry.runtime == "cactus":
                    plain_path(path)
                    failures.append(NEEDLE_DISABLED)
                    continue
                path = entry.check_path(path, readonly=True)
            except FileNotFoundError:
                continue
            except (OSError, ModelError) as exc:
                failures.append(str(exc))
                continue
            try:
                runtime = find_runtime(entry, "cpu")
                accelerator = None
                if (config.gpu_mode == "cuda" and type(config.gpu_layers) is int
                        and config.gpu_layers > 0
                        and os.environ.get("EMBEROS_ENABLE_CUDA") == "1"):
                    try:
                        accelerator = find_runtime(entry, "cuda")
                    except (OSError, ModelError):
                        pass
                packs.append(ModelPack(entry, path, runtime, accelerator))
            except (OSError, ModelError) as exc:
                failures.append(str(exc))
    if not packs:
        detail = " " + failures[0] if failures else ""
        raise ModelError("No compatible local model pack is available." + detail
                         + " Manual controls remain available.")
    capacity = min(config.model_memory_mib, memory_capacity_mib())
    fits = [pack for pack in packs if pack.memory_mib <= capacity]
    if not fits:
        raise ModelError("The local model packs exceed the current memory limit.")
    legacy = config.abs_model_path
    if config.model_path != Config().model_path and family == "auto":
        fits.sort(key=lambda pack: (pack.model != legacy, pack.weight_bytes, str(pack.model)))
    else:
        fits.sort(key=lambda pack: (pack.weight_bytes, str(pack.model)))
    return fits


def main():
    parser = argparse.ArgumentParser(description="Manage verified offline model files.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog", help="List the installed publisher catalog.")
    verify = commands.add_parser("verify", help="Verify a publisher model file.")
    install = commands.add_parser("install", help="Import a publisher model file from local media.")
    for command in (verify, install):
        command.add_argument("family")
        command.add_argument("source", type=Path)
    runtime = commands.add_parser("install-runtime", help="Approve a native release separately.")
    runtime.add_argument("directory", type=Path)
    runtime.add_argument("--family", help="Require support for this publisher model family.")
    runtime.add_argument("--sha256", required=True,
                         help="Independent trusted SHA-256 of runtime.json.")
    cactus = commands.add_parser("install-cactus", help="Import the pinned local Cactus CPU wheel.")
    cactus.add_argument("source", type=Path)
    args = parser.parse_args()
    try:
        catalog = load_catalog()
        if args.command == "catalog":
            print(json.dumps([vars(entry) for entry in catalog.values()], indent=2))
        elif args.command == "install-cactus":
            from emberos.needle import install_engine
            install_engine(load_config(), args.source)
            print("Imported the verified Cactus CPU library wheel.")
        elif args.command == "install-runtime":
            release = install_runtime(args.directory, args.sha256, family=args.family)
            print(f"Verified and installed the {release.runtime} {release.backend} release.")
        else:
            entry = catalog.get(args.family)
            if entry is None:
                raise ModelError("Unknown model family in the publisher catalog.")
            if args.command == "install":
                path = install_model(args.family, args.source, load_config())
                print(f"Imported verified local data for {args.family} at {path}.")
            else:
                identity = entry.verify(args.source, lambda: None)
                print(f"Verified publisher data for {args.family}.")
                if identity is not None:
                    architecture, file_type = identity
                    print(f"GGUF architecture = {architecture}.")
                    print("File type is absent." if file_type is None else f"File type = {file_type}.")
            if entry.runtime == "cactus":
                print("Needle requires the pinned Cactus CPU wheel. Use install-cactus.")
            else:
                print("A separately verified native release is required for inference.")
    except (OSError, ModelError, ValueError) as exc:
        if args.command == "install-cactus" and not isinstance(exc, ModelError):
            parser.exit(1, "Cannot import the verified Cactus wheel from local media.\n")
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
