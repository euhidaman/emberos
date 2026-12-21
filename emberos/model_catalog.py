"""Read the installed publisher catalog and validate local file identity."""
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import sys
from dataclasses import dataclass

from emberos.config import MODEL_CATALOG_PATH
from emberos.policy import parse_json

MIB = 1024 * 1024
CATALOG_PATH = MODEL_CATALOG_PATH
CAPABILITIES = frozenset(("proposals", "text"))
SERVER_RUNTIMES = frozenset(("llama.cpp", "llama.cpp-q1_0", "llama.cpp-q2_0", "bitnet"))
NEEDLE_DISABLED = (
    "Needle 3 is unavailable. EmberOS has no verified native Cactus .cact runtime "
    "or proposal API for this platform."
)


class ModelError(RuntimeError):
    """The local inference capability cannot complete the request."""


class ModelTimeout(ModelError):
    """The local model request or attempt exceeded its deadline."""


def native_arch():
    machine = platform.machine().lower()
    return {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)


def system_name():
    return "windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else sys.platform


def is_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def safe_name(value):
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value)
            and not value.endswith(".") and value.split(".")[0].upper() not in
            {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))})


def _local_absolute(path):
    path = Path(path).absolute()
    if ".." in path.parts:
        raise ModelError("Path traversal is prohibited in model files.")
    if os.name == "nt":
        import ctypes
        if path.drive.startswith("\\") or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:
            raise ModelError("Use local storage or removable media for model files.")
        for part in path.parts[1:]:
            if ":" in part or part.endswith((".", " ")) or Path(part).is_reserved():
                raise ModelError("Use ordinary local model file paths.")
    return path


def _no_link(info):
    if (stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ModelError("Links and reparse points are prohibited in model files.")


def plain_path(path):
    path = _local_absolute(path)
    for part in (*reversed(path.parents), path):
        _no_link(part.lstat())
    return path


def ensure_directory(path):
    """Create a local directory only below an existing, link-free parent."""
    path = _local_absolute(path)
    for member in (*reversed(path.parents), path):
        try:
            info = member.lstat()
        except FileNotFoundError:
            member.mkdir(mode=0o700, exist_ok=True)
            info = member.lstat()
        _no_link(info)
        if not stat.S_ISDIR(info.st_mode):
            raise ModelError("Invalid local model directory.")
    return path


def require_disk_space(directory, size):
    if shutil.disk_usage(directory).free < size:
        raise ModelError("There is insufficient local disk space for the verified files.")


def regular_file(path, *, readonly=False):
    path = plain_path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ModelError("Model files must be regular files with one link.")
    if readonly and info.st_mode & 0o222:
        raise ModelError("The installed model or runtime file is writable. Import it again.")
    return path, info


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_mode, info.st_nlink)


def checked_file(path, checkpoint, *, expected=None, size=None, destination=None,
                 readonly=False, executable=False, maximum=None):
    """Read once, bound the byte count, and check both open and named identities."""
    checkpoint()
    path, before = regular_file(path, readonly=readonly)
    if size is not None and before.st_size != size:
        raise ModelError("The local file does not match the trusted byte count.")
    if maximum is not None and before.st_size > maximum:
        raise ModelError("The local file exceeds its size limit.")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
             getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    digest = hashlib.sha256()
    count = 0
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _identity(os.fstat(stream.fileno())) != _identity(before):
            raise ModelError("A local file changed before verification.")
        output = None
        try:
            if destination is not None:
                output = destination.open("xb")
            while block := stream.read(MIB):
                checkpoint()
                count += len(block)
                if count > before.st_size:
                    raise ModelError("A local file changed during verification.")
                digest.update(block)
                if output is not None:
                    output.write(block)
            _, after = regular_file(path, readonly=readonly)
            if (count != before.st_size or _identity(after) != _identity(before)
                    or _identity(os.fstat(stream.fileno())) != _identity(before)):
                raise ModelError("A local file changed during verification.")
            actual = digest.hexdigest()
            if expected is not None and actual != expected:
                raise ModelError("A local file failed its SHA-256 check.")
            checkpoint()
        finally:
            if output is not None:
                output.close()
    if destination is not None:
        destination.chmod(0o555 if executable else 0o444)
    return actual


def file_digest(path, checkpoint):
    return checked_file(path, checkpoint)


def verify_files(files, checkpoint):
    for path, expected in files.items():
        checked_file(path, checkpoint, expected=expected)


def read_json_file(path, *, expected=None):
    path, before = regular_file(path)
    if before.st_size > 65536:
        raise ModelError("The local manifest is too large.")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
             getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _identity(os.fstat(stream.fileno())) != _identity(before):
            raise ModelError("A local manifest changed before verification.")
        raw = stream.read(65537)
        _, after = regular_file(path)
        if (len(raw) != before.st_size or _identity(after) != _identity(before)
                or _identity(os.fstat(stream.fileno())) != _identity(before)):
            raise ModelError("A local manifest changed during verification.")
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ModelError("The manifest failed its independently trusted SHA-256 check.")
    try:
        return parse_json(raw)
    except (ValueError, RecursionError) as exc:
        raise ModelError("Invalid local manifest.") from exc


def check_gguf(path):
    path, _ = regular_file(path)
    with path.open("rb") as stream:
        header = stream.read(24)
    if (len(header) != 24 or header[:4] != b"GGUF"
            or int.from_bytes(header[4:8], "little") not in (2, 3)
            or not int.from_bytes(header[8:16], "little")
            or path.stat().st_size <= len(header)):
        raise ModelError("The local model must use complete GGUF version 2 or 3 data.")


def gguf_identity(path, checkpoint):
    """Read bounded architecture and file-type metadata from verified GGUF data."""
    check_gguf(path)
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1,
             10: 8, 11: 8, 12: 8}
    architecture = file_type = None
    seen = set()
    with path.open("rb") as stream:
        limit = min(path.stat().st_size, 64 * MIB)

        def read(size, *, skip=False):
            if size < 0 or stream.tell() + size > limit:
                raise ModelError("The GGUF metadata exceeds its bounds.")
            if skip:
                stream.seek(size, os.SEEK_CUR)
                return None
            value = stream.read(size)
            if len(value) != size:
                raise ModelError("The GGUF metadata is incomplete.")
            return value

        def integer(width):
            return int.from_bytes(read(width), "little")

        def string(*, skip=False):
            size = integer(8)
            if not skip and size > 4096:
                raise ModelError("The GGUF metadata string exceeds its limit.")
            result = read(size, skip=skip)
            if not skip:
                try:
                    return result.decode("utf-8")
                except UnicodeError as exc:
                    raise ModelError("The GGUF metadata string is invalid.") from exc

        read(16, skip=True)
        count = integer(8)
        if count > 65536:
            raise ModelError("The GGUF metadata has too many entries.")
        for _ in range(count):
            checkpoint()
            key = string()
            if key in seen:
                raise ModelError("The GGUF metadata contains a duplicate key.")
            seen.add(key)
            kind = integer(4)
            if key == "general.architecture":
                if kind != 8:
                    raise ModelError("Invalid GGUF model architecture.")
                architecture = string()
            elif key == "general.file_type":
                if kind != 4:
                    raise ModelError("Invalid GGUF model file type.")
                file_type = integer(4)
            elif kind in sizes:
                read(sizes[kind], skip=True)
            elif kind == 8:
                string(skip=True)
            elif kind == 9:
                element, length = integer(4), integer(8)
                if length > 2_000_000 or element not in set(sizes) | {8}:
                    raise ModelError("Unsupported or oversized GGUF metadata array.")
                if element in sizes:
                    read(sizes[element] * length, skip=True)
                else:
                    for index in range(length):
                        if index % 1024 == 0:
                            checkpoint()
                        string(skip=True)
            else:
                raise ModelError("Unknown GGUF metadata value type.")
            if architecture is not None and file_type is not None:
                break
    if not isinstance(architecture, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", architecture):
        raise ModelError("The GGUF model architecture is missing or invalid.")
    return architecture, file_type


@dataclass(frozen=True)
class CatalogModel:
    family: str
    repository: str
    revision: str
    filename: str
    bytes: int
    sha256: str
    license: str
    runtime: str
    role: str

    @property
    def capabilities(self):
        # A text model can return text proposals. Application policy still
        # validates them. Native Cactus tool calls are not text completions.
        return CAPABILITIES if self.role == "text" else frozenset(("proposals",))

    def check_path(self, path, *, readonly=False):
        path, info = regular_file(path, readonly=readonly)
        if path.name != self.filename:
            raise ModelError("The model filename does not match the publisher catalog.")
        if info.st_size != self.bytes:
            raise ModelError("The model byte count does not match the publisher catalog.")
        if self.runtime in SERVER_RUNTIMES:
            check_gguf(path)
        return path

    def verify(self, path, checkpoint, *, destination=None, readonly=False):
        path = self.check_path(path, readonly=readonly)
        _, before = regular_file(path, readonly=readonly)
        checked_file(path, checkpoint, expected=self.sha256, size=self.bytes,
                     destination=destination, readonly=readonly)
        identity = None
        if self.runtime in SERVER_RUNTIMES:
            identity = gguf_identity(path if destination is None else destination, checkpoint)
        if destination is None:
            _, after = regular_file(path, readonly=readonly)
            if _identity(before) != _identity(after):
                raise ModelError("The model changed during verification.")
        return identity


def load_catalog():
    data = read_json_file(CATALOG_PATH)
    if (not isinstance(data, dict) or set(data) != {"version", "models"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["models"], list) or not data["models"]):
        raise ModelError("Invalid installed model catalog version.")
    result = {}
    filenames = set()
    for entry in data["models"]:
        try:
            model = CatalogModel(**entry)
        except TypeError as exc:
            raise ModelError("Invalid installed catalog entry.") from exc
        if (not safe_name(model.family) or model.family in result
                or not isinstance(model.repository, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", model.repository)
                or not isinstance(model.revision, str)
                or not re.fullmatch(r"[a-f0-9]{40}", model.revision)
                or not safe_name(model.filename) or model.filename.casefold() in filenames
                or type(model.bytes) is not int or model.bytes <= 0
                or not is_digest(model.sha256) or model.license not in ("mit", "apache-2.0")
                or not isinstance(model.runtime, str) or model.runtime not in SERVER_RUNTIMES | {"cactus"}
                or not isinstance(model.role, str) or model.role not in CAPABILITIES
                or (model.runtime == "cactus" and
                    (model.role != "proposals" or not model.filename.endswith(".cact")))
                or (model.runtime in SERVER_RUNTIMES and
                    (model.role != "text" or not model.filename.endswith(".gguf")))):
            raise ModelError("Invalid installed catalog entry.")
        result[model.family] = model
        filenames.add(model.filename.casefold())
    return result
