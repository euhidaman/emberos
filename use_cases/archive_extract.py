"""Preflight and stage local data archives before publishing any files."""

import os
import stat
import tarfile
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath

MAX_ENTRIES = 4096
MAX_BYTES = 512 * 1024 * 1024
BLOCK = 1024 * 1024


def _member(entry):
    if isinstance(entry, zipfile.ZipInfo):
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if (kind not in (0, stat.S_IFDIR, stat.S_IFREG) or entry.flag_bits & 1
                or entry.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Unsupported or encrypted ZIP entry")
        return entry.orig_filename, entry.is_dir(), entry.file_size
    if not (entry.isdir() or entry.isreg()) or entry.issparse():
        raise ValueError("Only ordinary files and directories are supported")
    return entry.name, entry.isdir(), entry.size


def _check_path(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"Redirected output path: {path}")


def unpack(source, destination):
    root = Path(os.path.abspath(destination))
    _check_path(root)
    if root.exists() and not root.is_dir():
        raise ValueError("Destination must be a directory")
    is_zip = zipfile.is_zipfile(source)
    archive = zipfile.ZipFile(source) if is_zip else tarfile.open(source, "r:*")
    with archive:
        entries = archive.infolist() if is_zip else archive
        plan = []
        files, directories, seen = set(), set(), set()
        total = 0
        for entry in entries:
            if len(plan) >= MAX_ENTRIES:
                raise ValueError("Archive entry limit exceeded")
            name, directory, size = _member(entry)
            parts = name.rstrip("/").split("/")
            if any(not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                   or any(ord(c) < 32 or c in '<>:"\\\\|?*' for c in part) for part in parts):
                raise ValueError("Invalid archive member name")
            relative = Path(*parts)
            target = root / relative
            _check_path(target)
            key = relative.as_posix().casefold()
            parents = {p.as_posix().casefold() for p in relative.parents}
            if key in seen or parents & files or (not directory and key in directories):
                raise ValueError("Conflicting archive entries")
            if os.path.lexists(target) and not (directory and target.is_dir()):
                raise FileExistsError(target)
            if any(p.exists() and not p.is_dir() for p in target.parents):
                raise ValueError("A destination parent is not a directory")
            if size < 0 or (directory and size):
                raise ValueError("Invalid archive member size")
            total += size
            if total > MAX_BYTES:
                raise ValueError("Archive size limit exceeded")
            directories.update(parents)
            (directories if directory else files).add(key)
            seen.add(key)
            plan.append((entry, relative, directory, size))

        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            stage = Path(temporary)
            for entry, relative, directory, size in plan:
                if directory:
                    continue
                staged = stage / relative
                staged.parent.mkdir(parents=True, exist_ok=True)
                reader = archive.open(entry) if is_zip else archive.extractfile(entry)
                with reader, staged.open("xb") as output:
                    remaining = size
                    while remaining:
                        block = reader.read(min(BLOCK, remaining))
                        if not block:
                            raise ValueError("Truncated archive member")
                        output.write(block)
                        remaining -= len(block)
                    if reader.read(1):
                        raise ValueError("Member exceeds declared size")

            for _, relative, directory, _ in plan:
                target = root / relative
                _check_path(target)
                if directory:
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _check_path(target)
                    if os.name == "nt":
                        (stage / relative).rename(target)
                    else:
                        os.link(stage / relative, target)
