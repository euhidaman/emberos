"""Tool registry and built-in tools for EmberOS-Windows."""

import inspect
import importlib.util
import shutil
import sys
import threading
import time
from uuid import uuid4
import logging
import os
import webbrowser
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from emberos.config import ROOT_DIR
from emberos.memory import MemorySource, MAX_RESULTS
from emberos.policy import MEMORY_PATHS, protected_memory_path
from emberos.policy import (ActionTarget, Approval, LOCAL_PRINCIPAL, PolicyError,
                            authorize, normalize_arguments, path_observation,
                            validate_value, OUTPUT_KEYS, DENIED, DESKTOP_READS, DESKTOP_EFFECTS, digest, READ_ONLY, LOCAL_EFFECTS, REVIEW_EFFECTS, WINDOWS_ONLY, ROOT_KEYS, PATH_KEYS, PATH_LIST_KEYS, ARGUMENT_LIMITS, UNREVIEWED_METRICS, REQUEST_ONLY, VALUE_SCHEMAS)


logger = logging.getLogger("emberos.tools")
# Keep the caller's checkpoint private and outside the public tool schema.
_CHECKPOINT = ContextVar("emberos_tool_checkpoint", default=None)

# Writer success prefixes are part of the existing tool result contract.
RECOVERABLE_OUTPUTS = {
    "write_file": ("Written ",),
    "write_document": ("Document saved: ", "PDF saved: ", "DOCX saved: "),
    "compress_to_zip": ("Archive created: ",),
    "resize_image": ("Resized to ",),
    "convert_image": ("Converted to ",),
    "rotate_image": ("Rotated ",),
    "extract_audio": ("Audio extracted: ",),
    "extract_video_clip": ("Clip saved: ",),
    "take_screenshot": ("Screenshot saved: ",),
}

@dataclass
class ToolResult:
    success: bool
    result: Any = None
    error: str = ""
    status: str | None = None

    def to_dict(self) -> dict:
        return {"success": self.success, "result": self.result, "error": self.error}


@dataclass
class ToolDef:
    name: str
    description: str
    parameters: dict
    func: Callable
    group: str


class ToolRegistry:
    """Central registry of callable tools."""

    def __init__(self, task_manager=None, notes_manager=None, cancelled=lambda: False, snapshot_mgr=None,
                 conversation_store=None, memory_paths=()):
        self.task_manager = task_manager
        self.notes_manager = notes_manager
        self.conversation_store = conversation_store
        self.cancelled = cancelled
        self.memory_paths = tuple(Path(path).absolute() for path in memory_paths)
        from emberos.desktop_observation import DesktopScope
        self.desktop = DesktopScope(cancelled)
        self._snapshot_mgr = snapshot_mgr
        self._desktop_dispatch = threading.local()
        self._memory_dispatch = threading.local()
        self._tools: dict[str, ToolDef] = {}
        self._register_builtins()

    def register(self, name: str, description: str, parameters: dict, func: Callable, *, group: str) -> None:
        """Register a tool."""
        self._tools[name] = ToolDef(name=name, description=description,
                                     parameters=parameters, func=func, group=group)

    def get_tool(self, name: str) -> Optional[ToolDef]:
        return self._tools.get(name)

    def _available(self, name):
        if name not in READ_ONLY | LOCAL_EFFECTS | REVIEW_EFFECTS:
            return False
        if name == "observe_desktop":
            return self.desktop.available
        if name == "ocr_shared_crop":
            return self.desktop.crop_available
        if name in DESKTOP_EFFECTS:
            if self._snapshot_mgr is None or self.desktop.checkbox_offer() is None:
                return False
            try:
                return not self._snapshot_mgr.desktop_action_blocked()
            except (OSError, ValueError):
                return False
        if name in WINDOWS_ONLY and os.name != "nt":
            return False
        # These operations need a native permission or exact window identity
        # that the current adapters cannot provide.
        if name in {"focus_window", "minimize_all_windows", "get_active_window",
                    "get_open_windows", "get_clipboard", "set_clipboard", "take_screenshot", "get_volume"}:
            return False
        if name in {"launch_app", "list_apps", "open_file", "search_web"} or name in WINDOWS_ONLY:
            from use_cases.app_launcher import desktop_available, installed_apps
            if not desktop_available():
                return False
            if name in {"launch_app", "list_apps"}:
                return bool(installed_apps())
            if name == "open_file" and os.name != "nt":
                return shutil.which("open" if sys.platform == "darwin" else "xdg-open") is not None
        if name in {"battery_status", "cpu_temperature"}:
            from use_cases.system_queries import sensor_available
            return sensor_available(name)
        if name in {"disk_usage", "running_processes"}:
            return importlib.util.find_spec("psutil") is not None
        if name in {"ram_status", "system_uptime"} and not sys.platform.startswith("linux"):
            return importlib.util.find_spec("psutil") is not None
        if name in {"extract_audio", "extract_video_clip"}:
            return shutil.which("ffmpeg") is not None
        if name in {"resize_image", "convert_image", "rotate_image", "get_image_info"}:
            return importlib.util.find_spec("PIL") is not None
        if name in {"note_save", "note_update", "note_query"}:
            return self.notes_manager is not None and self.notes_manager().enabled()
        if name == "conversation_search":
            return self.conversation_store is not None and self.conversation_store.enabled()
        return True

    def list_tools(self, *, names=None) -> list[dict]:
        """Derive schemas and policy effects from the live registrations."""
        result = []
        for tool in self._tools.values():
            if names is not None and tool.name not in names:
                continue
            if not self._available(tool.name):
                continue
            signature = inspect.signature(tool.func)
            params = {}
            for key, schema in tool.parameters.items():
                default = signature.parameters[key].default
                params[key] = {**VALUE_SCHEMAS[schema["type"]], **schema,
                               "required": default is inspect.Parameter.empty}
                if "items" in params[key]:
                    params[key]["items"] = dict(params[key]["items"])
                if ROOT_KEYS.get(tool.name) == key:
                    params[key]["required"] = True
                elif default is not inspect.Parameter.empty:
                    params[key]["default"] = default
                if key in PATH_KEYS or key in PATH_LIST_KEYS:
                    params[key]["constraint"] = "Absolute local path; no redirected paths."
                if key in ARGUMENT_LIMITS:
                    params[key]["min"], params[key]["max"] = ARGUMENT_LIMITS[key]
                if tool.name in ("note_query", "conversation_search") and key == "limit":
                    params[key]["min"], params[key]["max"] = 1, MAX_RESULTS
            if tool.name in DESKTOP_EFFECTS:
                offer = self.desktop.checkbox_offer()
                if offer is None:
                    continue
                params["observation_id"].update(enum=[offer[0]], maxLength=32)
                params["control_id"].update(enum=offer[1], maxLength=32)
            result.append({"name": tool.name, "group": tool.group,
                           "description": tool.description, "parameters": params,
                           "effect": "read" if tool.name in READ_ONLY else "effect",
                           "approval_required": tool.name not in UNREVIEWED_METRICS,
                           "request_only": tool.name in REQUEST_ONLY,
                           "model_answer": tool.name in ("analyze_files", "summarize_file"),
                           "observation": tool.name in READ_ONLY
                           and tool.name not in ("analyze_files", "summarize_file")})
        return result

    def prepare(self, name, params, source="proposal"):
        """Validate the full argument set and resolve the tool's exact targets."""
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None or name in DENIED or name not in READ_ONLY | LOCAL_EFFECTS | REVIEW_EFFECTS:
            raise PolicyError("Unknown or prohibited tool.")
        if not self._available(name):
            raise PolicyError("This capability is unavailable on this platform or requires a native permission adapter.")
        if not isinstance(params, dict) or set(params) - set(tool.parameters):
            raise PolicyError("Invalid tool arguments.")
        signature = inspect.signature(tool.func)
        try:
            bound = signature.bind(**params)
        except TypeError as exc:
            raise PolicyError("Missing or invalid tool arguments.") from exc
        bound.apply_defaults()
        for key, value in bound.arguments.items():
            if value is None and signature.parameters[key].default is None:
                continue
            if key not in tool.parameters or not validate_value(value, tool.parameters[key]["type"]):
                raise PolicyError(f"Invalid argument: {key}.")
        args, paths, overwrites = normalize_arguments(name, bound.arguments)
        for value in paths:
            path = Path(value)
            if protected_memory_path(path, self.memory_paths):
                raise PolicyError("Use the authenticated memory controls for local memory data.")
            if name not in READ_ONLY and name != "open_file" and any(
                    protected_memory_path(item, (path,)) for item in self.memory_paths if item.exists()):
                raise PolicyError("Select a target outside the local memory storage.")
        if name in ("note_save", "note_update"):
            self.notes_manager()._validate(args["title"], args["content"], args["tags"])
            if name == "note_update":
                self.notes_manager().validate_id(args["note_id"])
        elif name in ("note_query", "conversation_search"):
            MemorySource.validate_search(args["query"], args["limit"])
        input_keys = {
            "read_file": "path", "summarize_file": "path", "grep_file": "path",
            "get_file_info": "path", "list_dir": "path", "open_file": "path",
            "diff_files": "path_a", "extract_patterns": "path",
            "find_files": "search_root", "find_large_files": "root",
            "find_old_files": "root", "find_duplicate_files": "root",
            "organize_folder": "folder", "folder_explain": "folder",
            "grep_folder": "folder", "batch_read_folder": "folder",
            "copy_file": "src", "move_file": "src", "resize_image": "src",
            "rotate_image": "src", "convert_image": "src",
            "get_image_info": "src", "extract_video_clip": "src",
            "extract_archive": "src", "list_archive_contents": "src",
            "extract_audio": "video_src",
        }
        if source == "proposal" or name not in READ_ONLY:
            inputs = [args[input_keys[name]]] if name in input_keys else []
            if name == "diff_files":
                inputs.append(args["path_b"])
            inputs.extend(args.get("sources", []))
            inputs.extend(args.get("file_paths", []))
            if any(not Path(path).exists() for path in inputs):
                raise PolicyError("A requested input path does not exist.")
            root_key = ROOT_KEYS.get(name)
            if root_key and not Path(args[root_key]).is_dir():
                raise PolicyError("The search scope must be a directory.")
        return args, paths, overwrites

    def decision(self, name, params, identity, source):
        args, paths, overwrites = self.prepare(name, params, source)
        target = ActionTarget(source, paths, overwrites)
        if name == "copy_file" and Path(args["src"]).is_dir():
            from emberos.policy import scoped_tree
            from emberos.snapshot import MAX_RECORDS
            token = MEMORY_PATHS.set(self.memory_paths)
            try:
                paths_to_check = (*paths, *(str(path) for path in scoped_tree(args["src"], MAX_RECORDS)))
            finally:
                MEMORY_PATHS.reset(token)
        else:
            paths_to_check = paths
        observation = path_observation(paths_to_check)
        if name == "observe_desktop":
            observation = self.desktop.binding()
        if name == "ocr_shared_crop":
            observation = self.desktop.crop_binding()
        if name in DESKTOP_EFFECTS:
            observation = digest(self.desktop.checkbox_target(**args))
        if name in ("complete_task", "remove_task"):
            manager = self.task_manager() if self.task_manager else _get_task_manager()
            records = manager.select_ids([args["task_id"]])
            if len(records) != 1 or (name == "complete_task" and records[0]["completed"]):
                raise PolicyError("The requested task is unavailable.")
            observation = digest(records)
        if name == "note_update":
            _, observation = self.notes_manager().observe_update(args["note_id"])
        elif name in ("note_save", "note_query", "conversation_search"):
            store = self.conversation_store if name == "conversation_search" else self.notes_manager()
            store.prune()
            observation = digest(store.binding())
        if name == "launch_app":
            from use_cases.app_launcher import resolve_app
            observation = digest(resolve_app(args["app_id"]).observation())
        decision = authorize(*identity, name, args, target, observation)
        return args, observation, decision

    def execute_tool(self, name, params, *, identity=None, source="proposal",
                     approval=None, snapshot_mgr=None, cancelled=lambda: False, journal_job_id=None):
        """Dispatch only a validated action within the local policy."""
        identity = identity or (LOCAL_PRINCIPAL, uuid4().hex, 0)
        journal_job_id = journal_job_id or uuid4().hex
        token = MEMORY_PATHS.set(self.memory_paths)
        checkpoint = _CHECKPOINT.set(cancelled)
        try:
            if cancelled():
                return ToolResult(False, error="Stopped.")
            args, observation, decision = self.decision(name, params, identity, source)
            plan = {"tool": name, "params": args}
            if decision == "deny":
                return ToolResult(False, error="The policy denied this action.")
            if decision == "preview" or approval is not None:
                if not isinstance(approval, Approval) or not approval.consume(identity, plan, observation):
                    return ToolResult(False, error="The action requires an exact approval.")
            if cancelled():
                return ToolResult(False, error="Stopped.")
            if (self.decision(name, args, identity, source) != (args, observation, decision)
                    or (approval is not None and time.monotonic() >= approval.expires)):
                return ToolResult(False, error="The target, permission or approval changed.")
            if name == "delete_files":
                return ToolResult(False, error="Request an exact batch deletion preview.")
            if name == "undo":
                return ToolResult(False, error="Request an exact recovery preview.")
            if name == "organize_folder" and not args["preview_only"]:
                return ToolResult(False, error="Request an exact file move preview.")
            if name in ("remove_task", "clear_completed_tasks", "clear_all_tasks"):
                return ToolResult(False, error="Request an exact task removal preview.")
            if name in ("add_task", "list_tasks", "complete_task"):
                manager = self.task_manager() if self.task_manager else _get_task_manager()
                if name == "complete_task":
                    records = manager.select_ids([args["task_id"]])
                    if len(records) != 1 or digest(records) != observation:
                        return ToolResult(False, error="The task changed.")
                    output = _complete_task(manager, args["task_id"], expected=records[0])
                else:
                    output = _run_task_tool(manager, name, args)
            elif name in DESKTOP_EFFECTS:
                if cancelled():
                    return ToolResult(False, error="Stopped.")
                self._desktop_dispatch.binding = (name, approval, self._snapshot_mgr, journal_job_id)
                try:
                    record = self._tools[name].func(**args)
                finally:
                    self._desktop_dispatch.binding = None
                if record["state"] == "committed":
                    return ToolResult(True, record)
                detail = record.get("detail", "The native action result is unavailable.")
                if record["state"] == "uncertain":
                    detail += f" Review desktop action {record['id']} before a new desktop action."
                    return ToolResult(False, record, detail, "uncertain")
                return ToolResult(False, record, detail)
            elif name in DESKTOP_READS:
                # A registered read has no public arguments. Bind the exact
                # consumed approval to this dispatch on the current thread.
                self._desktop_dispatch.binding = (name, observation)
                try:
                    output = self._tools[name].func(**args)
                finally:
                    self._desktop_dispatch.binding = None
            elif name in ("note_save", "note_update", "note_query", "conversation_search"):
                if cancelled():
                    return ToolResult(False, error="Stopped.")
                guard = lambda: self.cancelled() or time.monotonic() >= approval.expires
                self._memory_dispatch.binding = (name, observation, guard)
                try:
                    output = self._tools[name].func(**args)
                finally:
                    self._memory_dispatch.binding = None
            elif name == "read_file":
                from use_cases.file_analysis import read_document_text
                output = read_document_text(args["path"], 16000, expected=observation)
            elif name == "launch_app":
                from use_cases.app_launcher import launch_app, resolve_app
                app = resolve_app(args["app_id"])
                if digest(app.observation()) != observation:
                    return ToolResult(False, error="The application changed.")
                output = launch_app(args["app_id"], expected=app.observation())
            elif name in ("move_file", "rename_file", "delete_file", "copy_file"):
                from use_cases import file_ops
                from emberos.snapshot import SnapshotManager
                func = getattr(file_ops, name)
                kwargs = {"snapshot_mgr": snapshot_mgr or SnapshotManager(),
                          "job_id": journal_job_id, "cancelled": cancelled,
                          "check": lambda: self.decision(name, args, identity, source)[1] == observation}
                output = func(**args, **kwargs)
            elif name == "create_directory":
                from emberos.snapshot import SnapshotManager
                manager = snapshot_mgr or SnapshotManager()
                manager.create_directory(args["path"], journal_job_id, cancelled=cancelled,
                                         check=lambda: self.decision(name, args, identity, source)[1] == observation)
                output = f"Directory created: {args['path']}"
            elif name in RECOVERABLE_OUTPUTS:
                from emberos.snapshot import SnapshotManager
                manager = snapshot_mgr or SnapshotManager()
                key = OUTPUT_KEYS[name]
                target = args[key]
                def writer(staged):
                    result = self._tools[name].func(**{**args, key: str(staged)})
                    # The output producers report failures as text. Accept
                    # only their explicit success result before publication.
                    if not result.startswith(RECOVERABLE_OUTPUTS[name]):
                        raise ValueError(result)
                    return result.replace(str(staged), target)
                _, paths, _ = self.prepare(name, args, source)
                inputs = tuple(path for path in paths if path != target)
                input_observation = path_observation(inputs)
                output = manager.write_output(
                    target, name, writer, journal_job_id, cancelled=cancelled,
                    check=lambda: self.decision(name, args, identity, source)[1] == observation,
                    source_check=lambda: path_observation(inputs) == input_observation)
            else:
                output = self._tools[name].func(**args)
            if isinstance(output, dict) and output.get("error"):
                return ToolResult(False, error=str(output["error"]))
            if name in READ_ONLY and self.decision(name, args, identity, source)[1] != observation:
                return ToolResult(False, error="The observed target changed.")
            return ToolResult(True, output)
        except ImportError as exc:
            return ToolResult(False, error=f"The optional local dependency is unavailable. {exc}")
        except (PolicyError, OSError, ValueError, RuntimeError) as exc:
            return ToolResult(False, error=str(exc))
        except Exception as exc:
            logger.error("The local tool failed (%s).", type(exc).__name__)
            return ToolResult(False, error="The local tool failed.")
        finally:
            _CHECKPOINT.reset(checkpoint)
            MEMORY_PATHS.reset(token)

    def _approved_desktop_binding(self, name):
        binding = getattr(self._desktop_dispatch, "binding", None)
        self._desktop_dispatch.binding = None
        if binding is None or binding[0] != name:
            raise PolicyError("The desktop read requires an exact approval.")
        return binding[1]

    def _observe_desktop(self):
        result = self.desktop.observe(self._approved_desktop_binding("observe_desktop"))
        if self._snapshot_mgr is not None:
            try:
                if self._snapshot_mgr.desktop_action_blocked():
                    result["action_blocked"] = "Review the uncertain desktop action before a new effect."
            except (OSError, ValueError):
                result["action_blocked"] = "The desktop action journal is unavailable."
        return result

    def _ocr_shared_crop(self):
        return self.desktop.read_crop(self._approved_desktop_binding("ocr_shared_crop"))

    def _set_desktop_checkbox(self, observation_id, control_id, checked):
        binding = getattr(self._desktop_dispatch, "binding", None)
        self._desktop_dispatch.binding = None
        if binding is None or binding[0] != "set_desktop_checkbox":
            raise PolicyError("The desktop action requires an exact approval.")
        _, approval, journal, job_id = binding
        return self.desktop.execute_checkbox(observation_id, control_id, checked, approval, journal, job_id)

    def _register_builtins(self) -> None:
        """Register all built-in tools."""

        self.register(
            name="read_file",
            group='files',
            description="Read a file's content",
            parameters={"path": {"type": "string", "description": "File path to read"}},
            func=_tool_read_file,
        )
        self.register(
            name="write_file",
            group='files',
            description="Write content to a file",
            parameters={
                "path": {"type": "string", "description": "File path to write"},
                "content": {"type": "string", "description": "Content to write"},
            },
            func=_tool_write_file,
        )
        self.register(
            name="list_dir",
            group='files',
            description="List accessible entries with exact local paths",
            parameters={"path": {"type": "string", "description": "Directory path"},
                        "limit": {"type": "integer", "description": "Maximum entries"}},
            func=_tool_list_dir,
        )
        self.register(
            name="get_clipboard",
            group='apps',
            description="Read the current clipboard text",
            parameters={},
            func=_tool_get_clipboard,
        )
        self.register(
            name="set_clipboard",
            group='apps',
            description="Write text to the clipboard",
            parameters={"text": {"type": "string", "description": "Text to copy"}},
            func=_tool_set_clipboard,
        )
        self.register(
            name="open_file",
            group='apps',
            description="Open a file with its default application",
            parameters={"path": {"type": "string", "description": "File path to open"}},
            func=_tool_open_file,
        )
        self.register(
            name="search_web",
            group='apps',
            description="Open a URL in the default browser",
            parameters={"url": {"type": "string", "description": "URL to open"}},
            func=_tool_search_web,
        )
        self.register(
            name="observe_desktop",
            group="windows",
            description="Observe controls in the one window the user shared. "
                        "Return exact window and control IDs, roles, bounds and states.",
            parameters={},
            func=self._observe_desktop,
        )
        self.register(
            name="set_desktop_checkbox",
            group="windows",
            description="Set one enabled checkbox to a specified state in the shared window. "
                        "Use the current observation and control IDs. Requires a separate approval.",
            parameters={
                "observation_id": {"type": "string", "description": "Current desktop observation ID"},
                "control_id": {"type": "string", "description": "Observed checkbox control ID"},
                "checked": {"type": "boolean", "description": "Required checked state"},
            },
            func=self._set_desktop_checkbox,
        )
        self.register(
            name="ocr_shared_crop",
            group="windows",
            description="Read text from the non-private image crop the user shared, "
                        "with the approved offline CPU OCR runtime.",
            parameters={},
            func=self._ocr_shared_crop,
        )
        self.register(
            name="get_active_window",
            group='apps',
            description="Get the title of the currently active window",
            parameters={},
            func=_tool_get_active_window,
        )
        self.register(
            name="close_window",
            group='apps',
            description="Close a window by its title",
            parameters={"title": {"type": "string", "description": "Window title to close"}},
            func=_tool_close_window,
        )
        self.register(
            name="get_system_info",
            group='system',
            description="Return hardware profile information",
            parameters={},
            func=_tool_get_system_info,
        )
        self.register(
            name="kill_process",
            group='system',
            description="Kill a process by name or PID",
            parameters={
                "target": {"type": "string", "description": "Process name or PID"},
            },
            func=_tool_kill_process,
        )

        # ── File operation tools ──────────────────────────────────
        self.register(
            name="find_files",
            group='files',
            description="Find up to 50 matching files in an explicit folder scope",
            parameters={
                "query": {"type": "string", "description": "File name substring to match"},
                "search_root": {"type": "string", "description": "Absolute local directory to search"},
                "file_type": {"type": "string", "description": "Type filter: pdf, image, document, code, video, audio, archive, spreadsheet"},
                "modified_within_days": {"type": "integer", "description": "Only files modified within N days"},
            },
            func=_tool_find_files,
        )
        self.register(
            name="organize_folder",
            group='files',
            description="Organize a folder by file type or group related text documents by content.",
            parameters={
                "folder": {"type": "string", "description": "Absolute path of the folder"},
                "preview_only": {"type": "boolean", "description": "If true, show the proposed moves only."},
                "by_content": {"type": "boolean",
                               "description": "If true, group related UTF-8 text and Markdown documents."},
            },
            func=_tool_organize_folder,
        )
        self.register(
            name="move_file",
            group='files',
            description="Move a regular file to a new location",
            parameters={
                "src": {"type": "string", "description": "Source path"},
                "dst": {"type": "string", "description": "Destination path"},
            },
            func=_tool_move_file,
        )
        self.register(
            name="copy_file",
            group='files',
            description="Copy a file or directory to a new location",
            parameters={
                "src": {"type": "string", "description": "Source path"},
                "dst": {"type": "string", "description": "Destination path"},
            },
            func=_tool_copy_file,
        )
        self.register(
            name="rename_file",
            group='files',
            description="Rename a regular file",
            parameters={
                "path": {"type": "string", "description": "Path to rename"},
                "new_name": {"type": "string", "description": "New name (not full path)"},
            },
            func=_tool_rename_file,
        )
        self.register(
            name="delete_file",
            group='files',
            description="Delete a regular file with recovery",
            parameters={
                "path": {"type": "string", "description": "Path to delete"},
            },
            func=_tool_delete_file,
        )
        self.register(
            name="get_file_info",
            group='files',
            description="Get file details: size, type, permissions, modification time",
            parameters={
                "path": {"type": "string", "description": "File or folder path"},
            },
            func=_tool_get_file_info,
        )
        self.register(
            name="create_directory",
            group='files',
            description="Create a new directory including parents",
            parameters={
                "path": {"type": "string", "description": "Directory path to create"},
            },
            func=_tool_create_directory,
        )

        # ── System query tools ────────────────────────────────────
        self.register(
            name="disk_usage",
            group='system',
            description="Get disk usage for all drives (size, used, free)",
            parameters={},
            func=_tool_disk_usage,
        )
        self.register(
            name="ram_status",
            group='system',
            description="Get current RAM usage and available memory",
            parameters={},
            func=_tool_ram_status,
        )
        self.register(
            name="running_processes",
            group='system',
            description="List up to 15 observed processes, optionally filtered by name",
            parameters={
                "filter_name": {"type": "string", "description": "Optional process name filter"},
            },
            func=_tool_running_processes,
        )
        self.register(
            name="system_uptime",
            group='system',
            description="Report elapsed time since system boot.",
            parameters={},
            func=_tool_system_uptime,
        )
        self.register(
            name="cpu_info",
            group='system',
            description="Report current CPU details and usage when available. No historical measurements.",
            parameters={},
            func=_tool_cpu_info,
        )
        self.register(
            name="cpu_temperature",
            group='system',
            description="Get CPU temperature if available",
            parameters={},
            func=_tool_cpu_temperature,
        )

        # ── App launcher ──────────────────────────────────────────
        self.register(
            name="launch_app",
            group='apps',
            description="Launch an installed application by its exact ID from list_apps",
            parameters={
                "app_id": {"type": "string", "description": "Installed application ID"},
            },
            func=_tool_launch_app,
        )

        # ── Document analysis tools ───────────────────────────────
        self.register(
            name="grep_file",
            group='documents',
            description="Search for a regex pattern inside a text file and return matching lines with context",
            parameters={
                "path": {"type": "string", "description": "File to search"},
                "pattern": {"type": "string", "description": "Regex or literal search pattern"},
                "context_lines": {"type": "integer", "description": "Lines of context around each match (default 2)"},
                "case_sensitive": {"type": "boolean", "description": "Case-sensitive search (default false)"},
            },
            func=_tool_grep_file,
        )
        self.register(
            name="grep_folder",
            group='documents',
            description="Search text or a regex in readable documents at the top level of a folder. Results have a file limit.",
            parameters={
                "folder": {"type": "string", "description": "Folder path to search in"},
                "pattern": {"type": "string", "description": "Regex or literal search pattern"},
                "extensions": {"type": "array", "description": "File extensions to include, e.g. ['pdf','txt'] (default: all readable)"},
                "case_sensitive": {"type": "boolean", "description": "Case-sensitive search (default false)"},
            },
            func=_tool_grep_folder,
        )
        self.register(
            name="diff_files",
            group='documents',
            description="Show a unified diff between two text files",
            parameters={
                "path_a": {"type": "string", "description": "First file path"},
                "path_b": {"type": "string", "description": "Second file path"},
            },
            func=_tool_diff_files,
        )
        self.register(
            name="extract_patterns",
            group='documents',
            description="Extract emails, URLs, phone numbers, dates, and IPs from a file",
            parameters={
                "path": {"type": "string", "description": "File to extract patterns from"},
                "pattern_types": {"type": "array", "description": "Types to extract: email, url, phone, date, ipv4 (default: all)"},
            },
            func=_tool_extract_patterns,
        )

        # ── Archive tools ─────────────────────────────────────────
        self.register(
            name="compress_to_zip",
            group='archives',
            description="Compress files or folders into a zip archive",
            parameters={
                "sources": {"type": "array", "description": "List of file/folder paths to compress"},
                "dst": {"type": "string", "description": "Output zip path (optional)"},
            },
            func=_tool_compress_to_zip,
        )
        self.register(
            name="extract_archive",
            group='archives',
            description="Extract a zip or tar archive",
            parameters={
                "src": {"type": "string", "description": "Archive file path"},
                "dst": {"type": "string", "description": "Destination folder (optional)"},
            },
            func=_tool_extract_archive,
        )
        self.register(
            name="list_archive_contents",
            group='archives',
            description="List files inside a zip or tar archive without extracting",
            parameters={
                "src": {"type": "string", "description": "Archive file path"},
            },
            func=_tool_list_archive_contents,
        )

        # ── File discovery tools ──────────────────────────────────
        self.register(
            name="find_large_files",
            group='discovery',
            description="Find files larger than a size threshold",
            parameters={
                "root": {"type": "string", "description": "Absolute local directory to search"},
                "min_mb": {"type": "number", "description": "Minimum size in MB (default: 100)"},
                "limit": {"type": "integer", "description": "Max results (default: 20)"},
            },
            func=_tool_find_large_files,
        )
        self.register(
            name="find_old_files",
            group='discovery',
            description="Find files not modified for a long time",
            parameters={
                "root": {"type": "string", "description": "Absolute local directory to search"},
                "older_than_days": {"type": "integer", "description": "Files not modified in N days (default: 365)"},
                "limit": {"type": "integer", "description": "Max results (default: 20)"},
            },
            func=_tool_find_old_files,
        )
        self.register(
            name="find_duplicate_files",
            group='discovery',
            description="Find duplicate files (same content) using MD5 hashing",
            parameters={
                "root": {"type": "string", "description": "Absolute local directory to search"},
                "limit": {"type": "integer", "description": "Max duplicate groups to return (default: 50)"},
            },
            func=_tool_find_duplicate_files,
        )

        # ── Media / image tools ───────────────────────────────────
        self.register(
            name="take_screenshot",
            group='media',
            description="Capture a full-screen screenshot and save it",
            parameters={
                "save_path": {"type": "string", "description": "Output file path (optional, defaults to Pictures/EmberOS Screenshots)"},
            },
            func=_tool_take_screenshot,
        )
        self.register(
            name="resize_image",
            group='media',
            description="Resize an image to specified dimensions",
            parameters={
                "src": {"type": "string", "description": "Source image path"},
                "width": {"type": "integer", "description": "Target width in pixels"},
                "height": {"type": "integer", "description": "Target height in pixels"},
                "dst": {"type": "string", "description": "Output path (optional)"},
            },
            func=_tool_resize_image,
        )
        self.register(
            name="convert_image",
            group='media',
            description="Convert an image to a different format (PNG, JPEG, BMP, etc.)",
            parameters={
                "src": {"type": "string", "description": "Source image path"},
                "target_format": {"type": "string", "description": "Target format: png, jpg, bmp, webp, etc."},
                "dst": {"type": "string", "description": "Output path (optional)"},
            },
            func=_tool_convert_image,
        )
        self.register(
            name="rotate_image",
            group='media',
            description="Rotate an image by a given number of degrees",
            parameters={
                "src": {"type": "string", "description": "Source image path"},
                "degrees": {"type": "number", "description": "Rotation degrees (counter-clockwise)"},
                "dst": {"type": "string", "description": "Output path (optional)"},
            },
            func=_tool_rotate_image,
        )
        self.register(
            name="get_image_info",
            group='media',
            description="Get dimensions, mode, format, and size of an image",
            parameters={
                "src": {"type": "string", "description": "Image file path"},
            },
            func=_tool_get_image_info,
        )
        self.register(
            name="extract_audio",
            group='media',
            description="Extract audio track from a video file (requires FFmpeg)",
            parameters={
                "video_src": {"type": "string", "description": "Video file path"},
                "dst": {"type": "string", "description": "Output audio path (optional, defaults to MP3)"},
            },
            func=_tool_extract_audio,
        )
        self.register(
            name="extract_video_clip",
            group='media',
            description="Extract a time-range clip from a video file (requires FFmpeg)",
            parameters={
                "src": {"type": "string", "description": "Video file path"},
                "start": {"type": "string", "description": "Start time (e.g. 00:01:30 or 90)"},
                "duration": {"type": "string", "description": "Clip duration (e.g. 00:00:30 or 30)"},
                "dst": {"type": "string", "description": "Output path (optional)"},
            },
            func=_tool_extract_video_clip,
        )

        # ── System control tools ──────────────────────────────────
        self.register(
            name="battery_status",
            group='power',
            description="Check battery percentage and charging state",
            parameters={},
            func=_tool_battery_status,
        )
        self.register(
            name="lock_screen",
            group='power',
            description="Lock the Windows screen",
            parameters={},
            func=_tool_lock_screen,
        )
        self.register(
            name="sleep_system",
            group='power',
            description="Put the computer to sleep",
            parameters={},
            func=_tool_sleep_system,
        )
        self.register(
            name="shutdown_system",
            group='power',
            description="Shut down the computer",
            parameters={
                "delay_seconds": {"type": "integer", "description": "Delay before shutdown in seconds (default: 0)"},
            },
            func=_tool_shutdown_system,
        )
        self.register(
            name="restart_system",
            group='power',
            description="Restart the computer",
            parameters={
                "delay_seconds": {"type": "integer", "description": "Delay before restart in seconds (default: 0)"},
            },
            func=_tool_restart_system,
        )
        self.register(
            name="cancel_shutdown",
            group='power',
            description="Cancel a pending scheduled shutdown or restart",
            parameters={},
            func=_tool_cancel_shutdown,
        )
        self.register(
            name="volume_up",
            group='display',
            description="Increase system volume",
            parameters={
                "steps": {"type": "integer", "description": "Number of volume steps to increase (default: 2)"},
            },
            func=_tool_volume_up,
        )
        self.register(
            name="volume_down",
            group='display',
            description="Decrease system volume",
            parameters={
                "steps": {"type": "integer", "description": "Number of volume steps to decrease (default: 2)"},
            },
            func=_tool_volume_down,
        )
        self.register(
            name="mute_volume",
            group='display',
            description="Toggle mute on system volume",
            parameters={},
            func=_tool_mute_volume,
        )
        self.register(
            name="get_volume",
            group='display',
            description="Get the current system volume level",
            parameters={},
            func=_tool_get_volume,
        )
        self.register(
            name="get_brightness",
            group='display',
            description="Get the current screen brightness level",
            parameters={},
            func=_tool_get_brightness,
        )
        self.register(
            name="set_brightness",
            group='display',
            description="Set the screen brightness (0-100)",
            parameters={
                "level": {"type": "integer", "description": "Brightness level 0-100"},
            },
            func=_tool_set_brightness,
        )
        self.register(
            name="toggle_dark_mode",
            group='display',
            description="Toggle Windows dark/light mode",
            parameters={},
            func=_tool_toggle_dark_mode,
        )
        self.register(
            name="set_dark_mode",
            group='display',
            description="Enable or disable Windows dark mode explicitly",
            parameters={
                "enable": {"type": "boolean", "description": "True for dark mode, False for light mode"},
            },
            func=_tool_set_dark_mode,
        )

        # ── Window management tools ───────────────────────────────
        self.register(
            name="get_open_windows",
            group='windows',
            description="List all currently open windows",
            parameters={},
            func=_tool_get_open_windows,
        )
        self.register(
            name="minimize_all_windows",
            group='windows',
            description="Minimize all windows and show the desktop",
            parameters={},
            func=_tool_minimize_all_windows,
        )
        self.register(
            name="focus_window",
            group='windows',
            description="Bring a window to the foreground by title",
            parameters={
                "title_fragment": {"type": "string", "description": "Part of the window title to match"},
            },
            func=_tool_focus_window,
        )

        # ── Task management tools ─────────────────────────────────
        self.register(
            name="add_task",
            group='tasks',
            description="Add a new to-do task",
            parameters={
                "title": {"type": "string", "description": "Task description"},
                "due_date": {"type": "string", "description": "Optional ISO date"},
                "priority": {"type": "string", "description": "Priority: low, normal, high (default: normal)"},
            },
            func=_tool_add_task,
        )
        self.register(
            name="list_tasks",
            group='tasks',
            description="List pending tasks in the local database. The show_all option includes completed tasks.",
            parameters={
                "show_all": {"type": "boolean", "description": "Show completed tasks too (default: false)"},
            },
            func=_tool_list_tasks,
        )
        self.register(
            name="complete_task",
            group='tasks',
            description="Mark a task as completed by its ID",
            parameters={
                "task_id": {"type": "integer", "description": "Task ID to mark complete"},
            },
            func=_tool_complete_task,
        )
        self.register(
            name="remove_task",
            group='tasks',
            description="Delete a task by its ID",
            parameters={
                "task_id": {"type": "integer", "description": "Task ID to delete"},
            },
            func=_tool_remove_task,
        )
        self.register(
            name="clear_completed_tasks",
            group='tasks',
            description="Remove all completed tasks from the list",
            parameters={},
            func=_tool_clear_completed_tasks,
        )

        # ── Multi-document / synthesis tools ──────────────────────
        self.register(
            name="batch_read_folder",
            group='document_output',
            description=(
                "Read text from readable documents at the top level of a folder. "
                "Results have size limits and include skipped entries."
            ),
            parameters={
                "folder": {"type": "string", "description": "Folder path to read documents from"},
                "extensions": {
                    "type": "array",
                    "description": "Optional list of extensions to include, e.g. ['pdf', 'txt']",
                },
                "max_chars_per_file": {
                    "type": "integer",
                    "description": "Max characters to read per file (default: 4000)",
                },
            },
            func=_tool_batch_read_folder,
        )
        self.register(
            name="folder_explain",
            group='document_output',
            description=(
                "Return a structured description of what a folder contains: "
                "file counts by type, total size, and the five largest files"
            ),
            parameters={
                "folder": {"type": "string", "description": "Folder path to examine"},
            },
            func=_tool_folder_explain,
        )
        self.register(
            name="write_document",
            group='document_output',
            description=(
                "Write text content to a file. "
                "Supports TXT, Markdown (.md), PDF (requires fpdf2), and DOCX (requires python-docx). "
                "Requires the local format library for PDF or DOCX."
            ),
            parameters={
                "path": {
                    "type": "string",
                    "description": "Output file path including filename and extension",
                },
                "content": {"type": "string", "description": "Text content to write"},
                "fmt": {
                    "type": "string",
                    "description": "Format override: txt, md, pdf, docx (optional; inferred from extension)",
                },
            },
            func=_tool_write_document,
        )


        self.register(
            name="list_locations", group="discovery",
            description="List current accessible home and OS-known folder paths",
            parameters={}, func=_tool_list_locations)
        self.register(
            name="list_apps", group="apps", description="List installed application IDs and display names",
            parameters={}, func=_tool_list_apps)
        note_fields = {"title": {"type": "string", "maxLength": 4096, "description": "Nonempty note title."},
                       "content": {"type": "string", "description": "Note text. Total record limit 128 KiB."},
                       "tags": {"type": "array", "maxItems": 64,
                                "items": {"type": "string", "maxLength": 256},
                                "description": "Nonempty tags without commas."}}
        self.register(
            name="note_save", group="notes", description="Save a user-approved note in local memory",
            parameters=note_fields, func=self._save_note)
        self.register(
            name="note_update", group="notes", description="Replace a saved note by its exact ID after review.",
            parameters={"note_id": {"type": "integer"}, **note_fields}, func=self._update_note)
        self.register(
            name="note_query", group="notes", description="Search saved notes for a literal text phrase. Return note IDs and dates.",
            parameters={"query": {"type": "string", "maxLength": 1024,
                                  "description": "Literal phrase of at most 1024 UTF-8 bytes."},
                        "limit": {"type": "integer"}},
            func=self._search_notes)
        self.register(
            name="conversation_search", group="memory",
            description="Search retained text conversations for a literal phrase. Return session IDs, record IDs and dates.",
            parameters={"query": {"type": "string", "maxLength": 1024,
                                  "description": "Literal phrase of at most 1024 UTF-8 bytes."},
                        "limit": {"type": "integer"}},
            func=self._search_conversations)

    def _approved_memory_binding(self, name):
        binding = getattr(self._memory_dispatch, "binding", None)
        self._memory_dispatch.binding = None
        if binding is None or binding[0] != name:
            raise PolicyError("The memory operation requires an exact review.")
        return binding[1], binding[2]

    def _save_note(self, title: str, content: str, tags: list):
        expected, cancelled = self._approved_memory_binding("note_save")
        return self.notes_manager().add(title, content, tags, expected=expected, cancelled=cancelled)

    def _update_note(self, note_id: int, title: str, content: str, tags: list):
        expected, cancelled = self._approved_memory_binding("note_update")
        return self.notes_manager().replace(note_id, title, content, tags, expected=expected, cancelled=cancelled)

    def _search_notes(self, query: str, limit: int = 10):
        expected, _ = self._approved_memory_binding("note_query")
        return self.notes_manager().search(query, limit, expected=expected)

    def _search_conversations(self, query: str, limit: int = 10):
        expected, _ = self._approved_memory_binding("conversation_search")
        return self.conversation_store.search(query, limit, expected=expected)


# ── Built-in tool implementations ──────────────────────────────────

def _tool_read_file(path: str) -> str:
    from use_cases.file_analysis import read_document_text
    p = Path(path)
    if not p.is_absolute():
        p = ROOT_DIR / p
    return read_document_text(str(p), 16000)


def _tool_write_file(path: str, content: str) -> str:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT_DIR / p
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"Written {p.stat().st_size} bytes to {p}"


def _tool_list_locations():
    from emberos.known_folders import list_locations
    return list_locations()


def _tool_list_dir(path: str, limit: int = 100) -> dict:
    from emberos.config import protected_model_path
    from emberos.policy import scoped_entry
    from emberos.snapshot import private_recovery_path

    entries = []
    more = False
    for entry in Path(path).iterdir():
        if (not scoped_entry(entry) or protected_model_path(entry)
                or private_recovery_path(entry)):
            continue
        if len(entries) >= limit:
            more = True
            break
        entries.append({"path": str(entry), "type": "directory" if entry.is_dir() else "file"})
    return {"entries": sorted(entries, key=lambda entry: entry["path"]), "more": more}


def _tool_get_clipboard() -> str:
    import pyperclip
    return pyperclip.paste() or ""


def _tool_set_clipboard(text: str) -> str:
    import pyperclip
    pyperclip.copy(text)
    return "Clipboard updated"


def _tool_open_file(path: str) -> str:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT_DIR / p
    from use_cases.app_launcher import open_file_with_default_app
    return open_file_with_default_app(str(p))


def _tool_search_web(url: str) -> str:
    if not webbrowser.open(url):
        raise OSError("The browser did not accept the URL.")
    return f"Requested URL open: {url}"


def _tool_get_active_window() -> str:
    import pygetwindow as gw
    win = gw.getActiveWindow()
    return win.title if win else "(no active window)"


def _tool_close_window(title: str) -> str:
    import pygetwindow as gw
    windows = gw.getWindowsWithTitle(title)
    if not windows:
        return f"No window found with title: {title}"
    windows[0].close()
    return f"Closed window: {title}"


def _tool_get_system_info() -> dict:
    import platform
    from emberos.config import available_cpus
    info = {"cpu_arch": platform.machine(), "cpu_threads": available_cpus()}
    try:
        import psutil
        info["ram_bytes"] = psutil.virtual_memory().total
    except ImportError:
        pass
    return info


def _tool_kill_process(target: str) -> str:
    import psutil
    killed = []
    # Try as PID first
    try:
        pid = int(target)
        proc = psutil.Process(pid)
        proc.kill()
        return f"Killed process PID {pid}"
    except (ValueError, psutil.NoSuchProcess):
        pass

    # Try by name
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            if proc.info["name"] and target.lower() in proc.info["name"].lower():
                proc.kill()
                killed.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if killed:
        return f"Killed {len(killed)} process(es) matching '{target}': PIDs {killed}"
    return f"No process found matching '{target}'"


# ── File operation tool implementations ────────────────────────────

def _tool_find_files(query: str = "", search_root: str = None,
                     file_type: str = None, modified_within_days: int = None) -> list:
    from use_cases.file_ops import find_files
    return find_files(query or "", search_root, file_type, modified_within_days)


def _tool_organize_folder(folder: str, preview_only: bool = True, by_content: bool = False) -> dict:
    from use_cases.file_ops import organize_folder_by_type, preview_content_groups
    from emberos.snapshot import SnapshotManager
    if by_content:
        return preview_content_groups(folder, cancelled=_CHECKPOINT.get())
    return organize_folder_by_type(folder, preview_only=bool(preview_only), snapshot_mgr=SnapshotManager())


def _tool_move_file(src: str, dst: str) -> str:
    from use_cases.file_ops import move_file
    from emberos.snapshot import SnapshotManager
    return move_file(src, dst, SnapshotManager())


def _tool_copy_file(src: str, dst: str) -> str:
    from use_cases.file_ops import copy_file
    return copy_file(src, dst)


def _tool_rename_file(path: str, new_name: str) -> str:
    from use_cases.file_ops import rename_file
    from emberos.snapshot import SnapshotManager
    return rename_file(path, new_name, SnapshotManager())


def _tool_delete_file(path: str) -> str:
    from use_cases.file_ops import delete_file
    from emberos.snapshot import SnapshotManager
    return delete_file(path, SnapshotManager())


def _tool_get_file_info(path: str) -> dict:
    from use_cases.file_ops import get_file_info
    return get_file_info(path)


def _tool_create_directory(path: str) -> str:
    from use_cases.file_ops import create_directory
    return create_directory(path)


# ── System query tool implementations ──────────────────────────────

def _tool_disk_usage() -> str:
    from use_cases.system_queries import get_disk_usage
    return get_disk_usage()


def _tool_ram_status() -> str:
    from use_cases.system_queries import get_ram_status
    return get_ram_status()


def _tool_running_processes(filter_name: str = None) -> str:
    from use_cases.system_queries import get_running_processes
    return get_running_processes(filter_name)


def _tool_system_uptime() -> str:
    from use_cases.system_queries import get_system_uptime
    return get_system_uptime()


def _tool_cpu_info() -> str:
    from use_cases.system_queries import get_cpu_info
    return get_cpu_info(cancelled=_CHECKPOINT.get())


def _tool_cpu_temperature() -> str:
    from use_cases.system_queries import check_cpu_temperature
    return check_cpu_temperature(strict=True)


# ── App launcher tool implementation ───────────────────────────────

def _tool_launch_app(app_id: str) -> str:
    from use_cases.app_launcher import launch_app
    return launch_app(app_id)


# ── Document analysis tool implementations ─────────────────────────

def _tool_list_apps():
    from use_cases.app_launcher import list_apps
    return list_apps()


def _tool_grep_file(path: str, pattern: str, context_lines: int = 2,
                    case_sensitive: bool = False) -> str:
    from use_cases.file_analysis import grep_file
    return grep_file(path, pattern, context_lines, case_sensitive, strict=True)


def _tool_diff_files(path_a: str, path_b: str) -> str:
    from use_cases.file_analysis import diff_files
    return diff_files(path_a, path_b, strict=True)


def _tool_extract_patterns(path: str, pattern_types: list = None) -> dict:
    from use_cases.file_analysis import extract_patterns
    return extract_patterns(path, pattern_types)


# ── Archive tool implementations ────────────────────────────────────

def _tool_compress_to_zip(sources: list, dst: str = None) -> str:
    from use_cases.file_ops import compress_to_zip
    return compress_to_zip(sources, dst)


def _tool_extract_archive(src: str, dst: str = None) -> str:
    from use_cases.file_ops import extract_archive
    return extract_archive(src, dst)


def _tool_list_archive_contents(src: str) -> str:
    from use_cases.file_ops import list_archive_contents
    return list_archive_contents(src, strict=True)


# ── File discovery tool implementations ─────────────────────────────

def _tool_find_large_files(root: str = None, min_mb: float = 100,
                            limit: int = 20) -> list:
    from use_cases.file_ops import find_large_files
    return find_large_files(root, min_mb, limit)


def _tool_find_old_files(root: str = None, older_than_days: int = 365,
                          limit: int = 20) -> list:
    from use_cases.file_ops import find_old_files
    return find_old_files(root, older_than_days, limit)


def _tool_find_duplicate_files(root: str = None, limit: int = 50) -> dict:
    from use_cases.file_ops import find_duplicate_files
    return find_duplicate_files(root, limit)


# ── Media tool implementations ──────────────────────────────────────

def _tool_take_screenshot(save_path: str = None) -> str:
    from use_cases.media_ops import take_screenshot
    return take_screenshot(save_path)


def _tool_resize_image(src: str, width: int, height: int, dst: str = None) -> str:
    from use_cases.media_ops import resize_image
    return resize_image(src, width, height, dst)


def _tool_convert_image(src: str, target_format: str, dst: str = None) -> str:
    from use_cases.media_ops import convert_image
    return convert_image(src, target_format, dst)


def _tool_rotate_image(src: str, degrees: float, dst: str = None) -> str:
    from use_cases.media_ops import rotate_image
    return rotate_image(src, degrees, dst)


def _tool_get_image_info(src: str) -> str:
    from use_cases.media_ops import get_image_info
    return get_image_info(src, strict=True)


def _tool_extract_audio(video_src: str, dst: str = None) -> str:
    from use_cases.media_ops import extract_audio
    return extract_audio(video_src, dst)


def _tool_extract_video_clip(src: str, start: str, duration: str,
                              dst: str = None) -> str:
    from use_cases.media_ops import extract_video_clip
    return extract_video_clip(src, start, duration, dst)


# ── System control tool implementations ─────────────────────────────

def _tool_battery_status() -> str:
    from use_cases.system_queries import get_battery_status
    return get_battery_status()


def _tool_lock_screen() -> str:
    from use_cases.system_queries import lock_screen
    return lock_screen(strict=True)


def _tool_sleep_system() -> str:
    from use_cases.system_queries import sleep_system
    return sleep_system(strict=True)


def _tool_shutdown_system(delay_seconds: int = 0) -> str:
    from use_cases.system_queries import shutdown_system
    return shutdown_system(delay_seconds, strict=True)


def _tool_restart_system(delay_seconds: int = 0) -> str:
    from use_cases.system_queries import restart_system
    return restart_system(delay_seconds, strict=True)


def _tool_cancel_shutdown() -> str:
    from use_cases.system_queries import cancel_shutdown
    return cancel_shutdown(strict=True)


def _tool_volume_up(steps: int = 2) -> str:
    from use_cases.system_queries import volume_up
    return volume_up(steps)


def _tool_volume_down(steps: int = 2) -> str:
    from use_cases.system_queries import volume_down
    return volume_down(steps)


def _tool_mute_volume() -> str:
    from use_cases.system_queries import mute_volume
    return mute_volume()


def _tool_get_volume() -> str:
    from use_cases.system_queries import get_volume
    return get_volume()


def _tool_get_brightness() -> str:
    from use_cases.system_queries import get_brightness
    return get_brightness(strict=True)


def _tool_set_brightness(level: int) -> str:
    from use_cases.system_queries import set_brightness
    return set_brightness(level, strict=True)


def _tool_toggle_dark_mode() -> str:
    from use_cases.system_queries import toggle_dark_mode
    return toggle_dark_mode(strict=True)


def _tool_set_dark_mode(enable: bool) -> str:
    from use_cases.system_queries import set_dark_mode
    return set_dark_mode(enable, strict=True)


# ── Window management tool implementations ───────────────────────────

def _tool_get_open_windows() -> str:
    from use_cases.system_queries import get_open_windows
    return get_open_windows()


def _tool_minimize_all_windows() -> str:
    from use_cases.system_queries import minimize_all_windows
    return minimize_all_windows()


def _tool_focus_window(title_fragment: str) -> str:
    from use_cases.system_queries import focus_window
    return focus_window(title_fragment)


# ── Task management tool implementations ─────────────────────────────

_task_manager = None


def _get_task_manager():
    global _task_manager
    if _task_manager is None:
        from use_cases.tasks import TaskManager
        _task_manager = TaskManager()
    return _task_manager


def _tool_add_task(title: str, due_date: str = None, priority: str = "normal") -> str:
    return _add_task(_get_task_manager(), title, due_date, priority)


def _add_task(manager, title, due_date, priority):
    task = manager.add(title, due_date, priority)
    return f"Task #{task['id']} added: {task['title']} (priority: {task['priority']})"


def _tool_list_tasks(show_all: bool = False) -> str:
    return _list_tasks(_get_task_manager(), show_all)


def _list_tasks(mgr, show_all):
    tasks = mgr.list_all() if show_all else mgr.list_pending()
    if not tasks:
        return "No tasks found." if show_all else "No pending tasks."
    lines = []
    for t in tasks:
        done = "[x]" if t["completed"] else "[ ]"
        pri  = f"[{t['priority']}]" if t["priority"] != "normal" else ""
        due  = f" — due: {t['due_date']}" if t["due_date"] else ""
        lines.append(f"  #{t['id']} {done} {pri} {t['title']}{due}")
    label = "All tasks" if show_all else "Pending tasks"
    return f"{label} ({len(tasks)}):\n" + "\n".join(lines)


def _tool_complete_task(task_id: int) -> str:
    return _complete_task(_get_task_manager(), task_id)


def _complete_task(manager, task_id, *, expected=None):
    task = manager.complete(int(task_id), expected=expected)
    if task is None:
        raise ValueError(f"Task #{task_id} is unavailable or already completed.")
    return f"Task #{task_id} completed: {task['title']}"


def _tool_remove_task(task_id: int) -> str:
    return _remove_task(_get_task_manager(), task_id)


def _remove_task(manager, task_id):
    removed = manager.remove(int(task_id))
    return f"Task #{task_id} deleted." if removed else f"Task #{task_id} not found."


def _tool_clear_completed_tasks() -> str:
    return _clear_completed(_get_task_manager())


def _clear_completed(manager):
    count = manager.clear_completed()
    return f"Cleared {count} completed task(s)."


def _run_task_tool(manager, name, args):
    handlers = {
        "add_task": _add_task, "list_tasks": _list_tasks,
        "complete_task": _complete_task, "remove_task": _remove_task,
        "clear_completed_tasks": _clear_completed,
    }
    return handlers[name](manager, **args)


# ── Multi-document / synthesis tool implementations ──────────────────

def _tool_batch_read_folder(folder: str, extensions: list = None,
                             max_chars_per_file: int = 4000) -> dict:
    from use_cases.file_analysis import batch_read_folder
    return batch_read_folder(folder, extensions, max_chars_per_file, strict=True)


def _tool_folder_explain(folder: str) -> dict:
    from use_cases.file_analysis import folder_explain
    return folder_explain(folder)


def _tool_write_document(path: str, content: str, fmt: str = None) -> str:
    from use_cases.doc_gen import write_document
    return write_document(path, content, fmt)


def _tool_grep_folder(folder: str, pattern: str, extensions: list = None,
                      case_sensitive: bool = False) -> dict:
    from use_cases.file_analysis import grep_folder
    return grep_folder(folder, pattern, extensions=extensions, case_sensitive=case_sensitive, strict=True)
