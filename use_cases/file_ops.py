"""File management operations for EmberOS-Windows."""

import hashlib
import logging
import os
import shutil
import tarfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

from emberos.policy import local_path, scoped_files

logger = logging.getLogger("emberos.use_cases.file_ops")

_TEXT_EXTENSIONS = {
    ".txt", ".py", ".js", ".ts", ".json", ".csv", ".log", ".md", ".html",
    ".xml", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".bat", ".ps1",
    ".c", ".cpp", ".h", ".rs", ".go", ".java", ".css", ".sh", ".rb",
}

_FILE_CATEGORIES = {
    "PDFs": {".pdf"},
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".tiff"},
    "Documents": {".doc", ".docx", ".txt", ".md", ".odt", ".rtf"},
    "Presentations": {".ppt", ".pptx", ".pptm", ".odp"},
    "Spreadsheets": {".xls", ".xlsx", ".csv", ".ods"},
    "Videos": {".mp4", ".mkv", ".avi", ".mov", ".wmv"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".ogg"},
    "Archives": {".zip", ".tar", ".gz", ".bz2", ".7z", ".rar"},
    "Software": {".exe", ".msi", ".msix", ".appx", ".appxbundle"},
    "Code": {".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".rs", ".go", ".html", ".css"},
}

_TYPE_EXTENSIONS = {
    "pdf": {".pdf"},
    "image": {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".tiff"},
    "document": {".doc", ".docx", ".txt", ".md", ".odt", ".rtf", ".pdf"},
    "spreadsheet": {".xls", ".xlsx", ".csv", ".ods"},
    "video": {".mp4", ".mkv", ".avi", ".mov", ".wmv"},
    "audio": {".mp3", ".wav", ".flac", ".aac", ".ogg"},
    "archive": {".zip", ".tar", ".gz", ".bz2", ".7z", ".rar"},
    "code": {".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".rs", ".go", ".html", ".css"},
}


def _human_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.1f} GB"


def find_files(query: str, search_root: str = None, file_type: str = None,
               modified_within_days: int = None) -> list[str]:
    root = Path(search_root) if search_root else Path.home()
    if not root.exists():
        return []

    cutoff = None
    if modified_within_days:
        cutoff = datetime.now().timestamp() - (modified_within_days * 86400)

    ext_filter = None
    if file_type:
        ft = file_type.lower()
        if ft in _TYPE_EXTENSIONS:
            ext_filter = _TYPE_EXTENSIONS[ft]
        elif not ft.startswith("."):
            ext_filter = {f".{ft}"}
        else:
            ext_filter = {ft}

    results = []
    query_lower = query.lower()
    try:
        for p in scoped_files(root):
            if len(results) >= 50:
                break
            if not p.is_file():
                continue
            if ext_filter and p.suffix.lower() not in ext_filter:
                continue
            if cutoff:
                try:
                    if os.path.getmtime(str(p)) < cutoff:
                        continue
                except OSError:
                    continue
            if query_lower and query_lower not in p.name.lower():
                continue
            results.append(str(p))
    except PermissionError:
        pass
    return results


def read_file_contents(path: str) -> str:
    p = Path(path)
    if not p.exists():
        return f"File not found: {path}"
    if not p.is_file():
        return f"Not a file: {path}"
    if p.suffix.lower() in _TEXT_EXTENSIONS:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            if len(text) > 8000:
                return text[:8000] + "\n[... truncated]"
            return text
        except Exception as e:
            return f"Error reading file: {e}"
    return f"Binary or unreadable file: {p.name}"


def get_file_info(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {"error": f"Not found: {path}"}
    stat = p.stat()
    return {
        "name": p.name,
        "size_bytes": stat.st_size,
        "size_human": _human_size(stat.st_size),
        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        "created": datetime.fromtimestamp(stat.st_ctime).isoformat(),
        "extension": p.suffix,
        "is_dir": p.is_dir(),
        "permissions": oct(stat.st_mode),
    }


def create_directory(path: str) -> str:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return f"Directory created: {p.resolve()}"


def move_file(src: str, dst: str, snapshot_mgr=None, job_id=None, *, cancelled=lambda: False, check=lambda: True) -> str:
    s = Path(src)
    if not s.exists():
        if snapshot_mgr:
            raise ValueError(f"Source not found: {src}")
        return f"Source not found: {src}"
    if snapshot_mgr:
        target = Path(dst) / s.name if Path(dst).is_dir() else Path(dst)
        snapshot_mgr.move(src, target, "move", job_id, cancelled=cancelled, check=check)
    else:
        shutil.move(str(s), dst)
    return f"Moved: {src} → {dst}"


def copy_file(src: str, dst: str, snapshot_mgr=None, job_id=None, *,
              cancelled=lambda: False, check=lambda: True) -> str:
    s, target = Path(src).absolute(), Path(dst).absolute()
    if not s.exists():
        raise ValueError(f"Source not found: {src}")
    if snapshot_mgr is None:
        from emberos.snapshot import SnapshotManager
        snapshot_mgr = SnapshotManager()
    from emberos.snapshot import _fingerprint, _matches, _directory_id, private_recovery_path, MAX_RECORDS, copy_verified
    from emberos.policy import scoped_tree

    job = job_id or snapshot_mgr.new_job()

    def copy_one(source, output, version, *, expect_new=False, target_check=lambda: True):
        def writer(staged):
            copy_verified(source, staged, version)
        snapshot_mgr.write_output(output, "copy_file", writer, job, cancelled=cancelled,
                                  expected_size=version["size"], expect_new=expect_new,
                                  check=target_check, source_check=lambda: _matches(source, version))

    if not check() or cancelled():
        raise InterruptedError("The action stopped or the targets changed.")
    if private_recovery_path(s):
        raise ValueError("Select a source outside the recovery storage.")
    if s.is_dir():
        # Preflight the complete source tree. Copy only this list of files.
        if os.path.lexists(target):
            raise ValueError(f"Destination unavailable: {target}")
        if target.is_relative_to(s):
            raise ValueError("The destination must be outside the source directory.")
        directories, files = [], []
        for entry in scoped_tree(s, MAX_RECORDS):
            if cancelled():
                raise InterruptedError("Stopped.")
            if entry.is_dir():
                directories.append(entry)
            else:
                files.append((entry, _fingerprint(entry)))
        if not check() or cancelled():
            raise InterruptedError("The action stopped or the targets changed.")
        owned = {}
        for directory in directories:
            output = target / directory.relative_to(s)
            if output.parent in owned and _directory_id(output.parent) != owned[output.parent]:
                raise ValueError(f"Parent changed: {output.parent}")
            owned[output] = snapshot_mgr.create_directory(output, job, cancelled=cancelled, exclusive=True)
        for source, version in files:
            output = target / source.relative_to(s)
            if os.path.lexists(output):
                raise ValueError(f"Destination occupied: {output}")
            copy_one(source, output, version, expect_new=True,
                     target_check=lambda: _directory_id(output.parent) == owned[output.parent])
        for directory in reversed(directories):
            snapshot_mgr.copy_directory_metadata(directory, target / directory.relative_to(s),
                                                 job, cancelled=cancelled)
    else:
        if s == target:
            raise ValueError("Select a different destination.")
        version = _fingerprint(s)
        if not check():
            raise ValueError("The targets changed. Request a new preview.")
        copy_one(s, target, version, target_check=check)
    return f"Copied: {src} → {dst}"


def rename_file(path: str, new_name: str, snapshot_mgr=None, job_id=None, *, cancelled=lambda: False, check=lambda: True) -> str:
    p = Path(path)
    if not p.exists():
        if snapshot_mgr:
            raise ValueError(f"File not found: {path}")
        return f"Not found: {path}"
    new_path = p.parent / new_name
    if snapshot_mgr:
        snapshot_mgr.move(path, new_path, "rename", job_id, cancelled=cancelled, check=check)
    else:
        p.rename(new_path)
    return f"Renamed: {p.name} → {new_name}"


def delete_file(path: str, snapshot_mgr=None, job_id=None, *, cancelled=lambda: False, check=lambda: True) -> str:
    p = Path(path)
    if not p.exists():
        if snapshot_mgr:
            raise ValueError(f"File not found: {path}")
        return f"Not found: {path}"
    if snapshot_mgr:
        snapshot_mgr.write_output(p, "delete", None, job_id, cancelled=cancelled, check=check)
        return f"Deleted: {path}"
    if p.is_dir():
        shutil.rmtree(str(p))
        return f"Deleted directory: {path}"
    else:
        os.remove(str(p))
        return f"Deleted: {path}"


def organize_folder_by_type(folder: str, preview_only: bool = True,
                            snapshot_mgr=None) -> dict:
    root = Path(folder).resolve()
    if not root.exists() or not root.is_dir():
        return {"error": f"Not a directory: {folder}"}

    groups = {}
    for f in root.iterdir():
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        category = "Other"
        for cat, exts in _FILE_CATEGORIES.items():
            if ext in exts:
                category = cat
                break
        groups.setdefault(category, []).append(f)

    summary = {cat: len(files) for cat, files in groups.items()}

    result = _plan_groups(root, groups)
    if preview_only or "error" in result:
        result["preview"] = summary
        return result
    return execute_move_plan(str(root), result["move_plan"], snapshot_mgr, "organize")


def preview_content_groups(folder: str, *, cancelled=None) -> dict:
    from emberos.snapshot import private_recovery_path
    from use_cases.content_groups import EXPLANATION, group_documents

    root = Path(local_path(folder))
    if not root.is_dir() or private_recovery_path(root):
        return {"error": "Select a local directory outside the recovery storage."}
    groups, versions, unchanged = group_documents(root, cancelled or (lambda: False))
    result = _plan_groups(root, groups, source_stats=versions, cancelled=cancelled)
    if "error" not in result:
        result.update(explanation=EXPLANATION, unchanged_files=unchanged)
    return result


# ---------------------------------------------------------------------------
# Smart content-aware organization
# ---------------------------------------------------------------------------

_IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tiff", ".svg",
}

_DOC_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".odt",
    ".csv", ".xls", ".xlsx", ".pptx", ".ppt",
}


def _group_images_by_filename(image_files: list) -> dict:
    """Group image Path objects by common meaningful words in their filenames."""
    import re

    def _tokens(stem: str) -> list:
        # Strip date patterns and pure numbers, then split on separators
        s = re.sub(r'\b\d{4}[\-_]?\d{2}[\-_]?\d{2}\b', '', stem)
        s = re.sub(r'\b\d+\b', '', s)
        return [t.lower() for t in re.split(r'[\s\-_]+', s) if len(t) >= 3]

    file_tokens = {f: _tokens(f.stem) for f in image_files}

    # Count how many files each token appears in
    token_count: dict = {}
    for tokens in file_tokens.values():
        for t in set(tokens):
            token_count[t] = token_count.get(t, 0) + 1

    # Best tokens first (most files matched, then alphabetical for stability)
    ranked = sorted(
        [(t, c) for t, c in token_count.items() if c >= 2],
        key=lambda x: (-x[1], x[0]),
    )

    groups: dict = {}
    assigned: set = set()

    for token, _ in ranked:
        eligible = [f for f in image_files if f not in assigned and token in file_tokens[f]]
        if eligible:
            groups[token.title()] = eligible
            assigned.update(eligible)

    remaining = [f for f in image_files if f not in assigned]
    if remaining:
        groups.setdefault("Images", []).extend(remaining)

    return groups


def _group_docs_by_llm(doc_files: list, llm_client) -> dict | None:
    """Ask the LLM to cluster documents by content. Returns {folder: [Path]} or None."""
    from use_cases.file_analysis import _read_full

    lines = []
    for f in doc_files[:25]:   # cap to keep prompt small
        try:
            raw = _read_full(f, max_chars=500)
            excerpt = " ".join((raw or "").split())[:250]
        except Exception:
            excerpt = ""
        lines.append(f"- {f.name}: {excerpt}")

    prompt = (
        "Group the files below into meaningful folders based on their content.\n"
        "Rules:\n"
        "- Research papers, academic or scientific documents → use 'Research' or a topic name.\n"
        "- Invoices, proposals, contracts, briefs → use the company or client name as the folder "
        "(e.g. 'Fieldmark', 'Acme Corp'). If there are multiple companies, create a folder per company.\n"
        "- Demo, marketing, or promotional content → 'Marketing' or 'Demos'.\n"
        "- Avoid generic names like 'Documents', 'Misc', or 'Files' unless nothing else fits.\n"
        "Use 2-6 folders total. Reply with ONLY lines in this exact format (no JSON, no explanation):\n"
        "FolderName: file1.pdf, file2.txt\n\n"
        + "\n".join(lines)
    )

    try:
        response = llm_client.complete(
            [
                {"role": "system",
                 "content": (
                     "You organize files into folders. "
                     "Detect research papers and group them under Research or a topic name. "
                     "Detect business documents and group them by company name. "
                     "Reply only with folder lines."
                 )},
                {"role": "user", "content": prompt},
            ],
            max_tokens=300,
        )
    except InterruptedError:
        raise
    except Exception:
        return None

    # Parse "FolderName: file1.pdf, file2.txt" lines
    groups_raw: dict = {}
    for line in response.strip().splitlines():
        if ":" not in line:
            return None
        folder_part, files_part = line.split(":", 1)
        folder_name = folder_part.strip().strip(" -\"'").title()
        if not folder_name:
            return None
        names = [n.strip().strip("\"'") for n in files_part.split(",") if n.strip()]
        if not names:
            return None
        groups_raw.setdefault(folder_name, []).extend(names)

    if not groups_raw:
        return None

    # Resolve the names against only the actual files in the offered list.
    lookup = {f.name: f for f in doc_files[:25]}
    groups: dict = {}
    assigned: set = set()

    for folder_name, names in groups_raw.items():
        resolved = []
        for name in names:
            match = lookup.get(name)
            if match is None or match in assigned:
                return None
            resolved.append(match)
            assigned.add(match)
        if resolved:
            groups[folder_name] = resolved

    # Files the LLM missed → generic fallback folder
    missed = [f for f in doc_files if f not in assigned]
    if missed:
        groups.setdefault("Documents", []).extend(missed)

    return groups or None


def smart_organize_folder(folder: str, llm_client=None,
                           preview_only: bool = True,
                           snapshot_mgr=None) -> dict:
    """Organize a folder by grouping similar content together.

    Documents (PDF, DOCX, TXT, etc.) are clustered by LLM content analysis.
    Images are grouped by common words in their filenames.
    Other file types fall back to extension-based categories.

    Returns (preview_only=True):
        {"groups": {folder_name: [file_names]}, "total_files": int}
    Returns (preview_only=False):
        {"moved": {folder_name: count}, "total_moved": int}
    On error:
        {"error": str}
    """
    root = Path(folder).resolve()
    if not root.exists() or not root.is_dir():
        return {"error": f"Not a directory: {folder}"}

    doc_files, image_files, other_files = [], [], []

    for f in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        if ext in _IMAGE_EXTENSIONS:
            image_files.append(f)
        elif ext in _DOC_EXTENSIONS | _TEXT_EXTENSIONS:
            doc_files.append(f)
        else:
            other_files.append(f)

    if not doc_files and not image_files and not other_files:
        return {"error": "No files found in the folder."}

    groups: dict = {}   # folder_name -> [Path]

    # 1. Documents — LLM content clustering with type-based fallback
    doc_groups = None
    if doc_files:
        doc_groups = _group_docs_by_llm(doc_files, llm_client) if llm_client else None
        if doc_groups:
            for name, files in doc_groups.items():
                groups.setdefault(name, []).extend(files)
        else:
            for f in doc_files:
                ext = f.suffix.lower()
                cat = ("PDFs" if ext == ".pdf"
                       else "Spreadsheets" if ext in {".xls", ".xlsx", ".csv"}
                       else "Documents")
                groups.setdefault(cat, []).append(f)

    # 2. Images — filename token grouping
    if image_files:
        for name, files in _group_images_by_filename(image_files).items():
            groups.setdefault(name, []).extend(files)

    # 3. Other — extension categories
    for f in other_files:
        ext = f.suffix.lower()
        cat = "Other"
        for c, exts in _FILE_CATEGORIES.items():
            if ext in exts:
                cat = c
                break
        groups.setdefault(cat, []).append(f)

    result = _plan_groups(root, groups)
    if doc_files and not doc_groups and "error" not in result:
        result["document_type_groups"] = True
    if preview_only or "error" in result:
        return result
    return execute_move_plan(str(root), result["move_plan"], snapshot_mgr)


def _plan_groups(root, groups, *, source_stats=None, cancelled=None):
    moves = []
    destinations = set()
    try:
        for group, files in groups.items():
            if (not group or group.endswith((" ", ".")) or PureWindowsPath(group).is_reserved()
                    or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in group)):
                raise ValueError(f"Invalid destination folder: {group!r}")
            for source in files:
                if cancelled is not None and cancelled():
                    raise InterruptedError("Stopped.")
                destination = root / group / source.name
                suffix = 0
                while destination in destinations or os.path.lexists(destination):
                    suffix += 1
                    destination = root / group / f"{source.stem}_{suffix}{source.suffix}"
                if source_stats is None:
                    info = source.stat()
                else:
                    local_path(str(destination))
                    info = source_stats[source]
                move = {
                    "source": str(source), "destination": str(destination),
                    "size": info.st_size, "mtime_ns": info.st_mtime_ns,
                    "device": info.st_dev, "inode": info.st_ino, "ctime_ns": info.st_ctime_ns,
                }
                _validate_move(root, move)
                destinations.add(destination)
                moves.append(move)
    except InterruptedError:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        return {"error": f"Cannot prepare preview: {exc}"}

    return {
        "folder": str(root), "move_plan": moves,
        "groups": {name: [f.name for f in files] for name, files in groups.items()},
        "total_files": len(moves),
    }


def _validate_move(root: Path, move: dict) -> None:
    source = Path(move["source"])
    destination = Path(move["destination"])
    if (source.parent != root or destination.parent.parent != root
            or source.resolve(strict=True) != source or destination.resolve() != destination):
        raise ValueError("A planned path is outside the selected folder or redirected.")
    info = source.stat()
    if (not source.is_file() or info.st_size != move["size"]
            or info.st_mtime_ns != move["mtime_ns"]
            or ("inode" in move and (info.st_ino, info.st_dev, info.st_ctime_ns)
                != (move["inode"], move["device"], move["ctime_ns"]))):
        raise ValueError(f"Source changed: {source}")
    if destination.parent.exists() and not destination.parent.is_dir():
        raise ValueError(f"Destination folder unavailable: {destination.parent}")
    if os.path.lexists(destination):
        raise FileExistsError(f"Destination already exists: {destination}")


def execute_move_plan(folder: str, moves: list[dict], snapshot_mgr=None, operation="smart_organize",
                      *, cancelled=None, job_id=None, on_move=None) -> dict:
    """Preflight the whole approved list, then move only its entries."""
    root = Path(folder)
    job = (job_id or snapshot_mgr.new_job()) if snapshot_mgr else None
    moved = {}
    completed = []
    created_dirs = {}
    def stopped():
        count = sum(moved.values())
        return {"interrupted": True, "moved": moved, "completed": completed, "total_moved": count,
                "remaining": len(moves) - count, "job_id": job}

    try:
        for move in moves:
            if cancelled is not None and cancelled():
                return stopped()
            _validate_move(root, move)

        for move in moves:
            # Finish each journal transaction before the next cancellation check.
            if cancelled is not None and cancelled():
                return stopped()
            source = Path(move["source"])
            destination = Path(move["destination"])
            _validate_move(root, move)
            parent = destination.parent
            if snapshot_mgr:
                owned = snapshot_mgr.move(
                    source, destination, operation, job, created_dirs.get(parent),
                    cancelled=cancelled or (lambda: False),
                    check=lambda: _validate_move(root, move) is None, create_parent=True)
                if owned:
                    created_dirs[parent] = owned
            else:
                parent.mkdir(exist_ok=True)
                _validate_move(root, move)
                from emberos.snapshot import move_exclusive
                move_exclusive(source, destination)
            group = destination.parent.name
            moved[group] = moved.get(group, 0) + 1
            completed.append({"source": str(source), "destination": str(destination)})
            if on_move is not None:
                on_move()
    except InterruptedError:
        return stopped()
    except (OSError, ValueError, RuntimeError) as exc:
        count = sum(moved.values())
        return {"error": f"Stopped after {count} moves with verified results. Review the journal for incomplete actions. {exc}",
                "moved": moved, "completed": completed, "total_moved": count,
                "remaining": len(moves) - count, "job_id": job}
    return {"moved": moved, "completed": completed, "total_moved": sum(moved.values()), "job_id": job}


def list_directory(path: str) -> list[dict]:
    root = Path(path)
    if not root.exists():
        return [{"error": f"Not found: {path}"}]
    items = []
    for entry in sorted(root.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
        stat = entry.stat()
        items.append({
            "name": entry.name,
            "type": "directory" if entry.is_dir() else "file",
            "size_human": _human_size(stat.st_size) if entry.is_file() else "-",
            "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
        })
    return items


# ---------------------------------------------------------------------------
# Archive operations
# ---------------------------------------------------------------------------

def compress_to_zip(sources: list[str], dst: str = None) -> str:
    """Compress one or more files/folders into a zip archive."""
    paths = [Path(s) for s in sources]
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        return f"Not found: {', '.join(missing)}"

    if dst:
        out = Path(dst)
    else:
        first = paths[0]
        out = first.parent / f"{first.stem}_archive.zip"

    try:
        for source in paths:
            if source.is_dir():
                for _ in scoped_files(source, strict=True):
                    pass
        with zipfile.ZipFile(str(out), "w", zipfile.ZIP_DEFLATED) as zf:
            for p in paths:
                if p.is_dir():
                    for f in scoped_files(p, strict=True):
                        if f.is_file():
                            zf.write(str(f), f.relative_to(p.parent))
                else:
                    zf.write(str(p), p.name)
        size = _human_size(out.stat().st_size)
        return f"Archive created: {out} ({size})"
    except Exception as e:
        return f"Compression failed: {e}"


ARCHIVE_EXTRACTION_ENABLED = False


def extract_archive(src: str, dst: str = None) -> str:
    """Extract a .zip or .tar/.tar.gz/.tar.bz2 archive."""
    p = Path(src)
    if not p.exists():
        return f"File not found: {src}"

    if not ARCHIVE_EXTRACTION_ENABLED:
        return "Archive extraction is disabled pending Windows validation."
    from use_cases.archive_extract import unpack

    out_dir = Path(dst) if dst else p.parent / p.stem
    try:
        unpack(p, out_dir)
    except Exception as exc:
        return f"Extraction stopped: {exc}"
    return f"Extracted to: {out_dir}"


def list_archive_contents(src: str, *, strict=False) -> str:
    """List files inside a .zip or .tar archive without extracting."""
    p = Path(src)
    if not p.exists():
        if strict:
            raise ValueError("The archive is unavailable.")
        return f"File not found: {src}"
    try:
        ext = p.suffix.lower()
        if ext == ".zip":
            with zipfile.ZipFile(str(p), "r") as zf:
                names = zf.namelist()
        elif ext in (".tar", ".gz", ".bz2", ".tgz"):
            mode = "r:*"
            with tarfile.open(str(p), mode) as tf:
                names = tf.getnames()
        else:
            if strict:
                raise ValueError("Unsupported archive format.")
            return f"Unsupported archive format: {ext}"
        total = len(names)
        shown = names[:100]
        lines = [f"Archive: {p.name} ({total} entries)"] + shown
        if total > 100:
            lines.append(f"[... and {total - 100} more]")
        return "\n".join(lines)
    except Exception as e:
        if strict:
            raise ValueError("Cannot read the selected archive.") from e
        return f"Could not read archive: {e}"


# ---------------------------------------------------------------------------
# File analysis helpers
# ---------------------------------------------------------------------------

def find_large_files(root: str = None, min_mb: float = 100,
                     limit: int = 20) -> list[dict]:
    """Find files larger than min_mb megabytes."""
    search_root = Path(root) if root else Path.home()
    min_bytes = int(min_mb * 1024 * 1024)
    results = []
    try:
        for p in scoped_files(search_root):
            if not p.is_file():
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size >= min_bytes:
                results.append({"path": str(p), "size_bytes": size,
                                 "size_human": _human_size(size)})
            if len(results) >= limit * 3:
                break
    except PermissionError:
        pass
    results.sort(key=lambda x: -x["size_bytes"])
    return results[:limit]


def find_old_files(root: str = None, older_than_days: int = 365,
                   limit: int = 20) -> list[dict]:
    """Find files not modified in the last older_than_days days."""
    search_root = Path(root) if root else Path.home()
    cutoff = datetime.now().timestamp() - (older_than_days * 86400)
    results = []
    try:
        for p in scoped_files(search_root):
            if not p.is_file():
                continue
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff:
                results.append({
                    "path": str(p),
                    "last_modified": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d"),
                })
            if len(results) >= limit * 3:
                break
    except PermissionError:
        pass
    results.sort(key=lambda x: x["last_modified"])
    return results[:limit]


def find_duplicate_files(root: str = None, limit: int = 50) -> dict:
    """Find equal-sized files with matching full SHA-256 digests."""
    search_root = Path(root) if root else Path.home()
    by_size = {}
    hashes = {}
    sizes = {}
    count = 0
    for path in scoped_files(search_root):
        try:
            by_size.setdefault(path.stat().st_size, []).append(path)
            count += 1
        except OSError:
            continue
        if count >= 2000:
            break
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        for path in paths:
            digest = hashlib.sha256()
            try:
                with path.open("rb") as reader:
                    before = os.fstat(reader.fileno())
                    if before.st_size != size:
                        continue
                    for block in iter(lambda: reader.read(1024 * 1024), b""):
                        digest.update(block)
                    after = path.stat()
                    if not os.path.samestat(before, after) or (
                        after.st_size, after.st_mtime_ns
                    ) != (size, before.st_mtime_ns):
                        continue
            except OSError:
                continue
            key = digest.hexdigest()
            hashes.setdefault(key, []).append(str(path))
            sizes[key] = size
    duplicates = {h: paths for h, paths in hashes.items() if len(paths) > 1}
    # Return up to `limit` groups
    subset = dict(list(duplicates.items())[:limit])
    total_wasted = sum(sizes[key] * (len(paths) - 1) for key, paths in subset.items())
    return {
        "duplicate_groups": len(duplicates),
        "shown": len(subset),
        "wasted_space": _human_size(total_wasted),
        "groups": subset,
    }
