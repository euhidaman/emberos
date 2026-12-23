"""Validate local actions and bind approval to the exact proposed operation."""
from dataclasses import dataclass, field
from contextvars import ContextVar
import hashlib
import json
import math
import os
from pathlib import Path
import time
import threading
import re
import stat
import sys
from urllib.parse import urlsplit

from emberos.config import protected_model_path


# A registry binds these paths to its current local database and legacy stores.
# Context-local state keeps independent service instances and threads separate.
MEMORY_PATHS = ContextVar("emberos_memory_paths", default=())


def protected_memory_path(path, paths=None):
    path = Path(path).absolute()
    paths = MEMORY_PATHS.get() if paths is None else paths
    if sys.platform == "darwin":
        path = Path(str(path).casefold())
        paths = tuple(Path(str(item).casefold()) for item in paths)
    return any(path.is_relative_to(item) for item in paths)


LOCAL_PRINCIPAL = "local-user"
APPROVAL_SECONDS = 300
MAX_CALLS = 8

# Each callable needs an explicit policy entry. New tools fail closed.
DESKTOP_READS = frozenset({"observe_desktop", "ocr_shared_crop"})
DESKTOP_EFFECTS = frozenset({"set_desktop_checkbox"})
DESKTOP_TOOLS = DESKTOP_READS | DESKTOP_EFFECTS
READ_ONLY = frozenset("""
disk_usage ram_status system_uptime cpu_info cpu_temperature battery_status
get_volume get_brightness running_processes get_open_windows get_system_info
get_clipboard get_active_window read_file list_dir find_files get_file_info
summarize_file analyze_files grep_file grep_folder diff_files extract_patterns
list_archive_contents find_large_files find_old_files find_duplicate_files
get_image_info list_tasks batch_read_folder folder_explain list_apps list_locations note_query conversation_search
""".split()) | DESKTOP_READS
UNREVIEWED_METRICS = frozenset({
    "disk_usage", "ram_status", "system_uptime", "cpu_info", "cpu_temperature",
    "battery_status", "get_volume", "get_brightness",
})
# These native adapters acknowledge requests without a settled target state.
REQUEST_ONLY = frozenset({
    "launch_app", "open_file", "search_web", "lock_screen", "sleep_system",
    "shutdown_system", "restart_system", "cancel_shutdown",
    "volume_up", "volume_down", "mute_volume", "set_brightness",
    "toggle_dark_mode", "set_dark_mode",
})
LOCAL_EFFECTS = frozenset("""
create_directory copy_file write_file write_document compress_to_zip
extract_archive resize_image convert_image rotate_image extract_audio
extract_video_clip add_task complete_task volume_up volume_down mute_volume
set_brightness toggle_dark_mode set_dark_mode minimize_all_windows
set_clipboard note_save note_update
""".split())
REVIEW_EFFECTS = frozenset("""
search_web open_file launch_app move_file rename_file delete_file
organize_folder lock_screen sleep_system shutdown_system restart_system cancel_shutdown
take_screenshot remove_task clear_completed_tasks clear_all_tasks delete_files focus_window undo
""".split()) | DESKTOP_EFFECTS
# These require a stronger native target identity or have unrestricted effects.
DENIED = frozenset({"run_shell", "kill_process", "close_window"})
WINDOWS_ONLY = frozenset("""
lock_screen sleep_system shutdown_system restart_system cancel_shutdown
volume_up volume_down mute_volume get_volume get_brightness set_brightness
toggle_dark_mode set_dark_mode minimize_all_windows focus_window get_open_windows
get_active_window
""".split())

# Paths must be explicit for registry proposals. Resolve defaults that would
# otherwise read or write a different target inside a tool implementation.
PATH_KEYS = frozenset({
    "path", "folder", "src", "dst", "search_root", "root", "path_a",
    "path_b", "video_src", "save_path",
})
PATH_LIST_KEYS = frozenset({"file_paths", "sources", "paths"})
ROOT_KEYS = {
    "find_files": "search_root", "find_large_files": "root",
    "find_old_files": "root", "find_duplicate_files": "root",
}
ARGUMENT_LIMITS = {"steps": (1, 100), "level": (0, 100), "delay_seconds": (0, 86400),
              "limit": (1, 1000), "max_chars_per_file": (1, 16000),
              "context_lines": (0, 100), "task_id": (1, 2**63 - 1), "note_id": (1, 2**63 - 1),
              "older_than_days": (0, 365000), "modified_within_days": (0, 365000)}

OUTPUT_KEYS = {
    "write_file": "path", "write_document": "path", "copy_file": "dst",
    "compress_to_zip": "dst", "extract_archive": "dst",
    "resize_image": "dst", "convert_image": "dst", "rotate_image": "dst",
    "extract_audio": "dst", "extract_video_clip": "dst", "take_screenshot": "save_path",
}


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class ActionTarget:
    source: str
    paths: tuple[str, ...] = ()
    overwrites: bool = False


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     allow_nan=False).encode("ascii")).hexdigest()


def absolute_path_syntax(value):
    """Check the path syntax without access to the target."""
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(char) < 32 for char in value)
            or value.startswith(("//", "\\\\"))):
        raise PolicyError("A local absolute path is required.")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise PolicyError("A local absolute path is required.")
    return path


def local_path(value):
    path = absolute_path_syntax(value)
    if os.name == "nt":
        import ctypes
        # A mapped network drive is an external target.
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:
            raise PolicyError("Select a local drive.")
        # Reject alternate data streams, device names and ambiguous suffixes.
        for part in path.parts[1:]:
            if ":" in part or part.endswith((".", " ")) or Path(part).is_reserved():
                raise PolicyError("An ordinary local path is required.")
    try:
        resolved = path.resolve()
    except RuntimeError as exc:
        raise PolicyError("The path cannot be resolved.") from exc
    if resolved != path:
        raise PolicyError("The path is redirected. Specify its resolved location.")
    if protected_model_path(path):
        raise PolicyError("Use the local model management commands for model trust files.")
    if protected_memory_path(path):
        raise PolicyError("Use the authenticated memory controls for local memory data.")
    if path.exists() and not (path.is_file() or path.is_dir()):
        raise PolicyError("The path must refer to a regular file or directory.")
    if os.name == "nt":
        for component in (path, *path.parents):
            try:
                info = component.lstat()
            except FileNotFoundError:
                continue
            if (getattr(info, "st_file_attributes", 0) &
                    getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                raise PolicyError("The path includes a redirected or offline component.")
    return str(path)


def scoped_entry(path, *, strict=False):
    """Reject symbolic links, junctions, and special files inside a scope."""
    if protected_memory_path(path):
        return False
    try:
        info = path.lstat()
        redirected = stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) &
            getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
        valid = not redirected and (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
    except OSError:
        if strict:
            raise
        return False
    if not valid and strict:
        raise PolicyError(f"Redirected or special path: {path}")
    return valid


def scoped_files(root, *, strict=False):
    """Walk a selected folder without traversing redirected entries."""
    root = Path(local_path(str(Path(root).absolute())))
    from emberos.snapshot import private_recovery_path
    if private_recovery_path(root):
        raise PolicyError("Select a folder outside the recovery storage.")
    def fail(error):
        raise error
    for base, folders, names in os.walk(root, followlinks=False, onerror=fail if strict else None):
        parent = Path(base)
        folders[:] = [name for name in folders if not private_recovery_path(parent / name)
                      and not protected_model_path(parent / name)
                      and not protected_memory_path(parent / name)
                      and scoped_entry(parent / name, strict=strict)]
        for name in names:
            path = parent / name
            if (not protected_model_path(path) and not protected_memory_path(path) and scoped_entry(path, strict=strict)
                    and path.is_file()):
                yield path


def scoped_tree(root, limit):
    """Return the exact entries for a bounded directory copy, including empty folders."""
    from emberos.snapshot import private_recovery_path
    root = Path(local_path(str(Path(root).absolute())))
    if private_recovery_path(root):
        raise PolicyError("Select a folder outside the recovery storage.")
    entries = []
    def fail(error):
        raise error
    for base, folders, names in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(base)
        entries.append(parent)
        folders[:] = sorted(name for name in folders if not private_recovery_path(parent / name)
                            and not protected_model_path(parent / name)
                            and not protected_memory_path(parent / name))
        for name in folders:
            scoped_entry(parent / name, strict=True)
        for name in sorted(names):
            path = parent / name
            if not protected_model_path(path) and not protected_memory_path(path):
                scoped_entry(path, strict=True)
                entries.append(path)
            if len(entries) > limit:
                raise PolicyError("The copy exceeds the recovery record limit.")
        if len(entries) + len(folders) > limit:
            raise PolicyError("The copy exceeds the recovery record limit.")
    return entries


def path_observation(paths):
    """Identify the current targets and nearest existing parent directories."""
    versions = []
    for value in paths:
        path = Path(local_path(value))
        parent = path.parent
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        info = parent.stat()
        identity = (str(parent), info.st_dev, info.st_ino)
        try:
            info = path.lstat()
            version = (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                       info.st_mtime_ns, info.st_ctime_ns)
        except FileNotFoundError:
            version = None
        versions.append((str(path), identity, version))
    return digest(versions)


def authorize(principal, job_id, generation, tool, arguments, target, observation_id):
    """Return allow, preview or deny for a validated local action."""
    if (principal != LOCAL_PRINCIPAL or not isinstance(job_id, str) or not job_id
            or type(generation) is not int or generation < 0
            or not isinstance(tool, str) or not isinstance(arguments, dict)
            or not isinstance(target, ActionTarget)
            or target.source not in ("direct", "proposal")
            or not isinstance(observation_id, str)):
        return "deny"
    if not re.fullmatch(r"[a-f0-9]{64}", observation_id):
        return "deny"
    if tool.startswith("plan:"):
        fields = {
            "organize_folder": {"folder", "move_plan"},
            "undo_last": {"ids"}, "remove_tasks": {"ids", "records"},
            "registry": {"calls", "source"},
        }.get(tool[5:])
        return "preview" if fields and fields == set(arguments) else "deny"
    if tool in DENIED or tool not in READ_ONLY | LOCAL_EFFECTS | REVIEW_EFFECTS:
        return "deny"
    if tool in ("note_save", "note_update"):
        fields = {"title", "content", "tags"}
        if tool == "note_update":
            fields.add("note_id")
            if not validate_value(arguments.get("note_id"), "integer") or arguments["note_id"] < 1:
                return "deny"
        if (set(arguments) != fields
                or not validate_value(arguments["title"], "string")
                or not validate_value(arguments["content"], "string")
                or not validate_value(arguments["tags"], "array")):
            return "deny"
    expected = set()
    for key, value in arguments.items():
        if key in PATH_KEYS and value is not None:
            if not isinstance(value, str):
                return "deny"
            expected.add(value)
        elif key in PATH_LIST_KEYS:
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                return "deny"
            expected.update(value)
    if tool == "rename_file":
        try:
            expected.add(str(Path(arguments["path"]).with_name(arguments["new_name"])))
        except (KeyError, TypeError, ValueError):
            return "deny"
    if expected != set(target.paths):
        return "deny"
    if any(protected_model_path(path) for path in target.paths):
        return "deny"
    if tool not in READ_ONLY and any(Path(path) == Path(Path(path).anchor) for path in target.paths):
        return "deny"
    if tool == "organize_folder" and arguments.get("preview_only") is True:
        return "preview" if target.source == "proposal" else "allow"
    if (tool in DESKTOP_READS or tool in REVIEW_EFFECTS or target.overwrites
            or tool in ("note_save", "note_update", "note_query", "conversation_search")):
        return "preview"
    if target.source == "proposal":
        # Only bounded, non-private machine metrics can run immediately.
        if tool not in UNREVIEWED_METRICS:
            return "preview"
    return "allow"


VALUE_SCHEMAS = {
    "string": {"maxLength": 65536},
    "boolean": {},
    "integer": {"min": 0, "max": 2**63 - 1},
    "number": {"min": -1000000, "max": 1000000},
    "array": {"maxItems": 256, "items": {"type": "string", "maxLength": 4096}},
}


def validate_value(value, kind):
    schema = VALUE_SCHEMAS.get(kind, {})
    if kind == "string":
        return isinstance(value, str) and len(value) <= schema["maxLength"] and "\x00" not in value
    if kind == "boolean":
        return type(value) is bool
    if kind == "integer":
        return type(value) is int and schema["min"] <= value <= schema["max"]
    if kind == "number":
        return (type(value) in (int, float) and schema["min"] <= value <= schema["max"]
                and math.isfinite(value))
    if kind == "array":
        return (isinstance(value, list) and len(value) <= schema["maxItems"]
                and all(isinstance(item, str) and len(item) <= schema["items"]["maxLength"]
                        and "\x00" not in item for item in value))
    return False


def normalize_arguments(tool, arguments):
    """Validate target semantics after registry signature and type checks."""
    args = dict(arguments)
    # Validate paths before any inspection of the proposed targets.
    for key, value in args.items():
        if key in PATH_KEYS and value is not None:
            args[key] = local_path(value)
        elif key in PATH_LIST_KEYS:
            args[key] = [local_path(item) for item in value]
    root_key = ROOT_KEYS.get(tool)
    if root_key and not args.get(root_key):
        raise PolicyError("Specify the local folder to search.")

    if tool in ("copy_file", "move_file") and Path(args["dst"]).is_dir():
        args["dst"] = local_path(str(Path(args["dst"]) / Path(args["src"]).name))
        if Path(args["dst"]).is_dir():
            raise PolicyError("Select an unused destination path.")
    if tool == "rename_file":
        name = args["new_name"]
        if not name or name in (".", "..") or any(c in name for c in "/\\:"):
            raise PolicyError("Specify a single new file name.")
    if tool == "compress_to_zip":
        if not args["sources"]:
            raise PolicyError("Specify at least one source.")
        if not args.get("dst"):
            first = Path(args["sources"][0])
            args["dst"] = str(first.parent / f"{first.stem}_archive.zip")
    if tool == "extract_archive" and not args.get("dst"):
        path = Path(args["src"])
        args["dst"] = str(path.parent / path.stem)
    if tool == "convert_image":
        fmt = args["target_format"].lstrip(".").lower()
        if fmt not in ("png", "jpg", "jpeg", "bmp", "webp", "gif", "tiff"):
            raise PolicyError("Unsupported image format.")
    if tool == "extract_video_clip":
        pattern = r"(?:[0-9]+(?:\.[0-9]+)?|[0-9]{1,3}:[0-5][0-9]:[0-5][0-9](?:\.[0-9]+)?)"
        if any(not re.fullmatch(pattern, args[key]) for key in ("start", "duration")):
            raise PolicyError("Specify a time in seconds or HH:MM:SS format.")
    if tool in {"resize_image", "convert_image", "rotate_image", "extract_audio",
                "extract_video_clip"} and not args.get("dst"):
        source = Path(args.get("src") or args["video_src"])
        suffixes = {"resize_image": "_resized" + source.suffix,
                    "rotate_image": "_rotated" + source.suffix,
                    "extract_audio": "_audio.mp3",
                    "extract_video_clip": "_clip" + source.suffix}
        if tool == "convert_image":
            suffix = "." + args["target_format"].lstrip(".").lower()
        else:
            suffix = suffixes[tool]
        args["dst"] = str(source.with_name(source.stem + suffix))
    if tool == "take_screenshot" and not args.get("save_path"):
        raise PolicyError("Specify the exact screenshot output path.")
    if tool == "write_document":
        fmt = (args.get("fmt") or Path(args["path"]).suffix or "txt").lstrip(".").lower()
        if fmt not in {"txt", "md", "markdown", "pdf", "docx"}:
            raise PolicyError("Unsupported document format.")
        # Optional document writers can otherwise fall back to an unapproved path.
        if fmt in ("pdf", "docx"):
            from importlib.util import find_spec
            if find_spec("fpdf" if fmt == "pdf" else "docx") is None:
                raise PolicyError("The requested document writer is unavailable.")
    if tool == "search_web":
        url = urlsplit(args["url"])
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username is not None or url.password is not None
                or any(ord(c) < 32 or c.isspace() for c in args["url"])):
            raise PolicyError("Specify an HTTP or HTTPS URL.")
    if tool == "resize_image" and not (0 < args["width"] * args["height"] <= 16000000):
        raise PolicyError("The image size exceeds the permitted limit.")
    for key, (low, high) in ARGUMENT_LIMITS.items():
        if args.get(key) is not None and not low <= args[key] <= high:
            raise PolicyError(f"Invalid value for {key}.")
    if args.get("pattern") is not None:
        if len(args["pattern"]) > 256:
            raise PolicyError("The search pattern exceeds the permitted length.")
        try:
            re.compile(args["pattern"])
        except re.error as exc:
            raise PolicyError("Invalid search pattern.") from exc
    if args.get("min_mb") is not None and args["min_mb"] < 0:
        raise PolicyError("The minimum file size must be nonnegative.")
    if tool == "analyze_files":
        if not 1 <= len(args["file_paths"]) <= 32 or not args["question"].strip():
            raise PolicyError("Select documents and specify a question.")
    if tool == "add_task":
        if not args["title"].strip():
            raise PolicyError("Specify a task title.")
        if args["due_date"] is not None:
            from datetime import datetime
            try:
                datetime.fromisoformat(args["due_date"])
            except ValueError as exc:
                raise PolicyError("Specify an ISO date or date and time.") from exc
    if args.get("priority") not in (None, "low", "normal", "high"):
        raise PolicyError("Invalid task priority.")

    paths = []
    for key, value in args.items():
        if key in PATH_KEYS and value is not None:
            args[key] = local_path(value)
            paths.append(args[key])
        elif key in PATH_LIST_KEYS:
            args[key] = [local_path(item) for item in value]
            paths.extend(args[key])
    from emberos.snapshot import private_recovery_path
    if any(private_recovery_path(path) for path in paths):
        raise PolicyError("Select a path outside the recovery storage.")
    if tool == "delete_files":
        files = args["paths"]
        if (not files or len(files) != len(set(files))
                or not all(Path(path).is_file() for path in files)):
            raise PolicyError("Select distinct regular files that support recovery.")
    if tool in {"delete_file", "move_file", "rename_file"}:
        path = Path(args.get("path") or args["src"])
        if not path.is_file():
            raise PolicyError("Select a regular file that supports recovery.")
    if tool == "rename_file":
        destination = local_path(str(Path(args["path"]).with_name(args["new_name"])))
        if os.path.lexists(destination):
            raise PolicyError("The destination already exists.")
        paths.append(destination)
    if tool == "move_file" and os.path.lexists(args["dst"]):
        raise PolicyError("The destination already exists.")
    output = args.get(OUTPUT_KEYS.get(tool))
    if output and Path(output).is_dir() and tool != "extract_archive":
        raise PolicyError("Select an exact output file.")
    sources = [path for path in [args.get("src"), args.get("video_src"), *args.get("sources", [])] if path]
    if output and any(Path(output) == Path(source) or
                      (Path(source).is_dir() and Path(output).is_relative_to(Path(source)))
                      for source in sources):
        raise PolicyError("The output must be outside the source path.")
    overwrites = bool(output and Path(output).exists())
    if overwrites and Path(output).is_file() and Path(output).stat().st_nlink > 1:
        raise PolicyError("The output has multiple file links. Select another output.")
    return args, tuple(paths), overwrites


@dataclass(frozen=True)
class Approval:
    principal: str
    job_id: str
    generation: int
    plan_digest: str
    observation_id: str
    expires: float
    _consumed: threading.Event = field(default_factory=threading.Event, init=False,
                                       compare=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False,
                                  compare=False, repr=False)

    @classmethod
    def issue(cls, identity, plan, observation_id):
        return cls(*identity, digest(plan), observation_id, time.monotonic() + APPROVAL_SECONDS)

    def matches(self, identity, plan, observation_id):
        principal, job_id, generation = identity
        return (not self._consumed.is_set() and principal == self.principal
                and job_id == self.job_id and generation == self.generation
                and time.monotonic() < self.expires
                and digest(plan) == self.plan_digest
                and observation_id == self.observation_id)

    def consume(self, identity, plan, observation_id):
        with self._lock:
            if not self.matches(identity, plan, observation_id):
                return False
            self._consumed.set()
            return True


def parse_json(text):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise PolicyError("Duplicate JSON member.")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise PolicyError("Invalid JSON number.")

    return json.loads(text, object_pairs_hook=unique_object,
                      parse_constant=invalid_constant)
