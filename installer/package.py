"""Build and install the offline source payload with the standard library."""
import argparse
from contextlib import contextmanager, nullcontext
from email.parser import BytesParser
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import sysconfig
import tempfile
from xml.etree import ElementTree
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("installer/payload.txt")
CONFIG_FILES = {Path("config/default.json"), Path("config/emberos.toml")}
PATH_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def manifest_paths(file):
    """Read exact, portable file names from the trusted distribution manifest."""
    paths = []
    seen = set()
    for line in file.read_text(encoding="utf-8").splitlines():
        parts = line.split("/")
        if any(not PATH_PART.fullmatch(part) or part.endswith(".") for part in parts):
            raise ValueError("Invalid path in the package manifest.")
        name = line.casefold()
        if name in seen:
            raise ValueError("Duplicate path in the package manifest.")
        seen.add(name)
        paths.append(Path(*parts))
    if not paths or MANIFEST not in paths or not CONFIG_FILES.issubset(paths):
        raise ValueError("The package manifest is incomplete.")
    return paths


def path_info(path):
    """Reject a link or a Windows reparse point before any file operation."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"The package contains a redirected path: {path}")
    return info


def checked_file(root, relative, *, required):
    current = root
    for part in relative.parts[:-1]:
        current /= part
        info = path_info(current)
        if info is not None and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"A package directory is occupied by a file: {current}")
    path = root / relative
    info = path_info(path)
    if info is None:
        if required:
            raise FileNotFoundError(f"Missing package resource: {relative}")
    elif not stat.S_ISREG(info.st_mode):
        raise ValueError(f"The package resource is not a regular file: {path}")
    return path


def source_paths(root):
    paths = manifest_paths(checked_file(root, MANIFEST, required=True))
    for relative in paths:
        checked_file(root, relative, required=True)
    return paths


def target_directory(source, destination):
    # Resolve the parent so standard platform paths such as macOS /var work.
    destination = destination.absolute()
    target = destination.parent.resolve(strict=True) / destination.name
    if (target == source or target.is_relative_to(source) or source.is_relative_to(target)
            or (target / ".git").exists() or (target / ".git").is_symlink()):
        raise ValueError("Select a separate installation directory outside the source tree.")
    info = path_info(target)
    if info is not None:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("The installation path is occupied by a file.")
        if target.samefile(source):
            raise ValueError("Select a separate installation directory outside the source tree.")
    return target


def hash_manifest(manifest):
    """Read an explicit SHA-256 inventory of authorized local media."""
    entries = {}
    seen = set()
    info = path_info(manifest)
    if info is None or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Supply an independent regular media manifest file.")
    for line in manifest.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})  (.+)", line)
        if match is None:
            raise ValueError("Use SHA-256, two spaces, and a relative media path on each line.")
        digest, name = match.groups()
        parts = name.split("/")
        if (any(not PATH_PART.fullmatch(part) or part.endswith(".") or
                PureWindowsPath(part).is_reserved() for part in parts[:-1])
                or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*", parts[-1])
                or parts[-1].endswith(".") or PureWindowsPath(parts[-1]).is_reserved()):
            raise ValueError(f"Invalid media path: {name}")
        if name.casefold() in seen:
            raise ValueError(f"Duplicate media path: {name}")
        seen.add(name.casefold())
        entries[Path(*parts)] = digest.lower()
    if not entries:
        raise ValueError("The media manifest is empty.")
    return entries


WINDOWS_RUNTIME_FILES = {
    "python.exe", "pythonw.exe", "python3.dll", "python311.dll",
    "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt", "NEWS.txt",
}
WINDOWS_RUNTIME_REQUIRED = {
    Path("python/python.exe"), Path("python/python311.dll"), Path("python/python3.dll"),
    Path("python/LICENSE.txt"), Path("python/Lib/os.py"),
    Path("python/Lib/encodings/__init__.py"), Path("python/Lib/venv/__init__.py"),
    Path("python/Lib/ensurepip/__init__.py"), Path("python/Lib/venv/scripts/nt/python.exe"),
    Path("python/DLLs/_ctypes.pyd"), Path("python/DLLs/_sqlite3.pyd"), Path("python/DLLs/_ssl.pyd"),
}


def check_media_paths(entries, *, windows=False):
    """Accept wheels and, for Windows, a clean native Python layout."""
    wheels = set()
    for path in entries:
        parts = path.parts
        if len(parts) == 2 and parts[0] == "wheels" and path.suffix == ".whl":
            fields = path.stem.split("-")
            if len(fields) not in (5, 6) or not all(fields):
                raise ValueError(f"Invalid wheel name: {path}")
            distribution = re.sub(r"[_.]+", "-", fields[0]).casefold()
            if distribution in wheels:
                raise ValueError(f"Supply one wheel per distribution: {path}")
            wheels.add(distribution)
            continue
        if windows and len(parts) >= 2 and parts[0] == "python":
            if len(parts) == 2 and parts[1] in WINDOWS_RUNTIME_FILES:
                continue
            state = {"site-packages", "__pycache__", "__pypackages__", "pyvenv.cfg"}
            suffix = path.suffix.lower()
            if len(parts) >= 3 and state.isdisjoint(part.casefold() for part in parts):
                if parts[1] == "DLLs" and len(parts) == 3 and suffix in {".dll", ".pyd", ".txt"}:
                    continue
                if parts[1] == "tcl" and suffix in {
                        ".tcl", ".tm", ".enc", ".msg", ".txt", ".gif", ".png", ".xbm",
                        ".ppm", ".ico", ".n", ".html", ".lib", ".dll", ".pro"}:
                    continue
                if parts[1] == "Lib" and suffix in {".py", ".pyw", ".txt", ".pem", ".cfg", ".zip"}:
                    continue
                if parts[1:4] == ("Lib", "venv", "scripts") and suffix in {
                        ".exe", ".bat", ".ps1", ".fish", ".csh", ""}:
                    continue
                if (parts[1:-1] == ("Lib", "ensurepip", "_bundled") and
                        path.name.startswith(("pip-", "setuptools-")) and suffix == ".whl"):
                    continue
        raise ValueError(f"The media path is outside the permitted layout: {path}")
    if not wheels:
        raise ValueError("Supply the complete local wheel set in wheels/.")
    required = {"requests", "click", "rich", "prompt-toolkit", "psutil", "pillow"}
    if windows:
        required.update({"pywin32", "pystray", "pyperclip", "pygetwindow", "setuptools"})
    if not required.issubset(wheels):
        raise ValueError("Missing base wheels: " + ", ".join(sorted(required - wheels)))
    if windows and not WINDOWS_RUNTIME_REQUIRED.issubset(entries):
        missing = WINDOWS_RUNTIME_REQUIRED.difference(entries)
        raise ValueError("Missing native Python resources: " +
                         ", ".join(path.as_posix() for path in sorted(missing)))


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_wheel(path):
    """Reject a non-wheel archive before it becomes part of the media."""
    with ZipFile(path) as archive:
        metadata = [name for name in archive.namelist() if name.endswith(".dist-info/WHEEL")]
        if len(metadata) != 1:
            raise ValueError(f"Missing or ambiguous wheel metadata: {path.name}")
        directory = metadata[0].removesuffix("WHEEL")
        if not {directory + "METADATA", directory + "RECORD"}.issubset(archive.namelist()):
            raise ValueError(f"Incomplete wheel metadata: {path.name}")
        info = BytesParser().parsebytes(archive.read(directory + "METADATA"), headersonly=True)
        distribution, version = path.stem.split("-")[:2]
        name = re.sub(r"[-_.]+", "_", info.get("Name", "")).casefold()
        if (name != re.sub(r"[_.]+", "_", distribution).casefold()
                or info.get("Version", "").casefold() != version.casefold()):
            raise ValueError(f"Wheel name or version mismatch: {path.name}")
        if archive.testzip() is not None:
            raise ValueError(f"Damaged wheel: {path.name}")


def manifest_text(entries):
    return "".join(f"{digest}  {path.as_posix()}\n" for path, digest in entries.items())


def stage_approved_files(root, destination, entries):
    """Copy only the approved files, and verify the bytes of the private copy."""
    destination.mkdir()
    for relative, digest in entries.items():
        source = checked_file(root, relative, required=True)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.lstat().st_nlink != 1:
            raise ValueError(f"Use an independent media file: {relative}")
        shutil.copyfile(source, target)
        if file_digest(target) != digest:
            raise ValueError(f"SHA-256 mismatch: {relative}")


def pe_machine(path):
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) == 64 and header[:2] == b"MZ":
            stream.seek(struct.unpack_from("<I", header, 60)[0])
            signature = stream.read(6)
            if len(signature) == 6 and signature[:4] == b"PE\0\0":
                return struct.unpack_from("<H", signature, 4)[0]
    raise ValueError(f"Invalid Windows executable: {path.name}")


def stage_media(manifest, destination, *, windows=False):
    if os.name == "nt":
        from ctypes import c_wchar_p, windll
        drive = manifest.absolute().anchor
        if (not re.fullmatch(r"[A-Za-z]:\\", drive) or
                windll.kernel32.GetDriveTypeW(c_wchar_p(drive)) not in (2, 3, 5)):
            raise ValueError("Use approved media on a local drive.")
        for parent in manifest.absolute().parents:
            path_info(parent)
    # Check the selected directory before the first read from its inventory.
    path_info(manifest.parent)
    root = manifest.parent.resolve(strict=True)
    entries = hash_manifest(manifest)
    check_media_paths(entries, windows=windows)
    stage_approved_files(root, destination, entries)
    for relative in entries:
        if relative.parts[0] == "wheels":
            check_wheel(destination / relative)
    if windows:
        machine = pe_machine(destination / "python/python.exe")
        if (machine not in {0x014c, 0x8664, 0xaa64} or
                any(machine != pe_machine(destination / path) for path in entries
                    if path.parts[0] == "python" and path.suffix.lower() in {".exe", ".dll", ".pyd"})):
            raise ValueError("The native Python executable and DLL must have the same supported architecture.")
    return entries


def build_archive(root, output, wheel_manifest=None):
    verify_wix(root)
    paths = source_paths(root)
    temporary = (tempfile.TemporaryDirectory(prefix="emberos-archive-")
                 if wheel_manifest else nullcontext(None))
    with temporary as directory:
        media = Path(directory) / "media" if directory else None
        entries = stage_media(wheel_manifest, media) if wheel_manifest else {}
        # Exclusive creation keeps an existing archive intact on build failure.
        with output.open("xb") as stream:
            try:
                with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                    for relative in paths:
                        archive.write(root / relative, relative.as_posix())
                    for relative in entries:
                        archive.write(media / relative, relative.as_posix())
                    if entries:
                        archive.writestr("wheels.sha256", manifest_text(entries))
            except BaseException:
                stream.close()
                output.unlink()
                raise
    return len(paths) + len(entries) + bool(entries)


def existing_installation(target):
    marker = checked_file(target, MANIFEST, required=False)
    if marker.is_file():
        return set(manifest_paths(marker))
    catalog = checked_file(target, Path("emberos/model_catalog.json"), required=False)
    module = checked_file(target, Path("emberos/__init__.py"), required=False)
    if catalog.is_file() and module.is_file():
        # Prior releases used this layout without an inventory file.
        return None
    if not catalog.exists() and not module.exists():
        # A removed portable installation retains its configuration.
        for relative in CONFIG_FILES:
            checked_file(target, relative, required=True)
        return set(CONFIG_FILES)
    raise ValueError("The existing installation is incomplete.")


def empty_directories(root, paths):
    parents = {parent for relative in paths for parent in relative.parents
               if parent != Path(".")}
    for relative in sorted(parents, key=lambda path: len(path.parts), reverse=True):
        try:
            (root / relative).rmdir()
        except OSError:
            pass  # Keep directories with user files or local dependencies.


class RecoveryError(OSError):
    pass


@contextmanager
def package_lock(target):
    staging = target / ".emberos-update"
    try:
        staging.mkdir()
    except FileExistsError as exc:
        raise ValueError(
            "An update or removal is active or interrupted. Check .emberos-update before retry."
        ) from exc
    keep_backup = False
    try:
        yield staging
    except RecoveryError:
        keep_backup = True
        raise
    finally:
        if not keep_backup:
            shutil.rmtree(staging)


def restore_files(target, attempted, staging):
    recovery_error = None
    for relative in reversed(attempted):
        try:
            if (staging / "new" / relative).exists():
                continue  # The replacement did not take effect.
            backup = staging / "old" / relative
            destination = target / relative
            if backup.exists():
                backup.replace(destination)
            else:
                destination.unlink(missing_ok=True)
        except OSError as exc:
            recovery_error = exc
    if recovery_error is not None:
        raise recovery_error


def apply_files(source, target, paths, staging):
    """Prepare new files and backups before the first replacement."""
    for relative in paths:
        incoming = staging / "new" / relative
        incoming.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, incoming)
        destination = target / relative
        if destination.exists():
            backup = staging / "old" / relative
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, backup)

    attempted = []
    try:
        for relative in paths:
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            # Record the attempt before the rename. A signal can arrive after
            # the native operation, while Python has yet to record its result.
            attempted.append(relative)
            (staging / "new" / relative).replace(destination)
    except BaseException:
        try:
            restore_files(target, attempted, staging)
        except BaseException as exc:
            raise RecoveryError(f"Update recovery failed. Keep the backup at {staging}.") from exc
        raise


def install(source, destination, *, upgrade=False):
    paths = source_paths(source)
    target = target_directory(source, destination)
    if upgrade:
        if not target.is_dir():
            raise ValueError("The installation directory is absent. Use install.")
    else:
        target.mkdir()  # Reserve a new directory without replacing an existing path.

    updates = []
    try:
        with package_lock(target) as staging:
            old_paths = existing_installation(target) if upgrade else set()
            for relative in paths:
                path = checked_file(target, relative, required=False)
                if relative in CONFIG_FILES and path.exists():
                    continue
                if old_paths is not None and relative not in old_paths and path.exists():
                    raise FileExistsError(
                        f"A new package resource conflicts with an existing file: {relative}")
                updates.append(relative)
            # Publish the new inventory after all other files.
            updates.remove(MANIFEST)
            updates.append(MANIFEST)
            apply_files(source, target, updates, staging)
    except BaseException:
        if not upgrade:
            empty_directories(target, updates)
            try:
                target.rmdir()
            except OSError:
                pass
        raise
    return len(updates)


def remove(source, destination):
    target = target_directory(source, destination)
    paths = source_paths(source)
    with package_lock(target):
        installed = checked_file(target, MANIFEST, required=True)
        if set(manifest_paths(installed)) != set(paths):
            raise ValueError("Use the media that matches the installed payload.")
        removable = [relative for relative in paths if relative not in CONFIG_FILES
                     and relative != MANIFEST]
        for relative in removable:
            checked_file(target, relative, required=False)
        for relative in removable:
            (target / relative).unlink(missing_ok=True)
        installed.unlink()
        empty_directories(target, removable + [MANIFEST])
    return len(removable) + 1


def verify_wix(root):
    """Require the native MSI inventory to match the portable payload."""
    paths = {relative.as_posix() for relative in source_paths(root)}
    tree = ElementTree.parse(root / "installer/emberos.wxs")
    install_root = tree.find(".//{*}Directory[@Id='INSTALLFOLDER']")
    if install_root is None:
        raise ValueError("The MSI has no installation directory.")
    directories = {}

    def collect(directory, relative):
        directories[directory.attrib["Id"]] = relative
        for child in directory.findall("{*}Directory"):
            collect(child, relative / child.attrib["Name"])

    collect(install_root, Path("."))
    referenced = {node.attrib["Id"] for node in tree.findall(".//{*}ComponentGroupRef")}
    files = []
    for group in tree.findall(".//{*}ComponentGroup"):
        if group.attrib["Id"] not in referenced:
            raise ValueError("An MSI component group is absent from the feature.")
        for node in group.findall(".//{*}File"):
            prefix = "$(var.ProjectRoot)\\"
            source = node.attrib["Source"]
            directory = directories.get(group.attrib["Directory"])
            if not source.startswith(prefix) or directory is None:
                raise ValueError("The MSI contains a resource outside the project.")
            relative = Path(source.removeprefix(prefix).replace("\\", "/"))
            destination = directory / node.get("Name", relative.name)
            if relative != destination:
                raise ValueError(f"The MSI resource has an incorrect destination: {relative}")
            files.append(relative.as_posix())
    if len(files) != len(paths) or set(files) != paths:
        raise ValueError("The MSI resource inventory differs from the package manifest.")
    return len(paths)


def nsis_quote(value):
    # NSIS interprets dollar signs in quoted strings.
    return str(value).replace("$", "$$").replace('"', '$\\"')


def nsis_checks(paths):
    return "\n".join(
        f'    !insertmacro CheckPackagePath "${{PREFIX}}" "$INSTDIR\\{PureWindowsPath(path)}"'
        for path in paths
    )


def render_nsis(root, output, icon, version="1.0.0", *, media=None, media_paths=()):
    # Only the Windows EXE build needs the artwork module and Pillow.
    from wizard_art import write_bitmaps

    if (not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,5}", version)
            or any(int(n) > limit for n, limit in zip(version.split("."), (255, 255, 65535)))):
        raise ValueError("Use a version from 0.0.0 to 255.255.65535.")
    version = ".".join(str(int(n)) for n in version.split("."))
    paths = source_paths(root)
    parents = sorted({parent for relative in paths for parent in relative.parents
                      if parent != Path(".")}, key=lambda path: (len(path.parts), path.as_posix()))
    install_lines = []
    uninstall_lines = []
    last_directory = None
    for relative in paths:
        name = PureWindowsPath(relative)
        if name.parent != last_directory:
            destination = "$INSTDIR" + ("\\" + str(name.parent) if name.parent.parts else "")
            install_lines.append(f'    SetOutPath "{destination}"')
            install_lines.append("    IfErrors install_failed")
            last_directory = name.parent
        if relative in CONFIG_FILES:
            install_lines.append(f'    ${{IfNot}} ${{FileExists}} "$INSTDIR\\{name}"')
            install_lines.append("    SetOverwrite off")
        install_lines.append(f'    File "{nsis_quote(root / relative)}"')
        install_lines.append("    IfErrors install_failed")
        if relative in CONFIG_FILES:
            install_lines.append("    SetOverwrite on")
            install_lines.append("    ${EndIf}")
        else:
            uninstall_lines.append(f'    Delete "$INSTDIR\\{name}"')
    # A locked file must stop removal. A folder with user files can stay.
    uninstall_lines.append("    IfErrors remove_failed")
    for parent in reversed(parents):
        uninstall_lines.append(f'    RMDir "$INSTDIR\\{PureWindowsPath(parent)}"')
    media_lines = []
    last_directory = None
    for relative in media_paths:
        name = PureWindowsPath(relative)
        if name.parent != last_directory:
            destination = "$MediaDir" + ("\\" + str(name.parent) if name.parent.parts else "")
            media_lines.extend((f'    SetOutPath "{destination}"', "    IfErrors install_failed"))
            last_directory = name.parent
        media_lines.extend((f'    File "{nsis_quote(media / relative)}"',
                            "    IfErrors install_failed"))
    media_length = max((len(str(PureWindowsPath(path))) + 1 for path in media_paths), default=0)
    template = (root / "installer/emberos.nsi.in").read_text(encoding="utf-8")
    if not icon.is_file():
        raise FileNotFoundError("Generate the blue installer icon before the NSIS build.")
    header, sidebar = write_bitmaps(icon, output.parent)
    return (template.replace("@VERSION@", version)
            .replace("@BUNDLED@", "1" if media_paths else "0")
            .replace("@MEDIA_LENGTH@", str(media_length))
            .replace("@MEDIA_SHA256@", file_digest(media / "media.sha256") if media_paths else "")
            .replace("@MEDIA_PAYLOAD@", "\n".join(media_lines))
            .replace("@CHECK_DIRECTORIES@", nsis_checks(parents))
            .replace("@CHECK_FILES@", nsis_checks(paths))
            .replace("@HEADER@", nsis_quote(header))
            .replace("@SIDEBAR@", nsis_quote(sidebar))
            .replace("@OUTPUT@", nsis_quote(output))
            .replace("@ICON@", nsis_quote(icon.resolve()))
            .replace("@INSTALL_PAYLOAD@", "\n".join(install_lines))
            .replace("@UNINSTALL_PAYLOAD@", "\n".join(uninstall_lines)))


def verify_native_windows_media(root, media, work):
    """Test the actual relocated Python and all wheels before the EXE build."""
    # Use a fresh project copy and a private profile. Setup starts no service.
    project = work / "Project copy"
    project.mkdir()
    for relative in source_paths(root):
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, target)
    home = work / "home"
    home.mkdir()
    temporary = work / "temp"
    temporary.mkdir()
    system = Path(os.environ["SystemRoot"])
    powershell = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT")
           if key in os.environ}
    env.update({key: str(home) for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")})
    env.update({key: str(temporary) for key in ("TEMP", "TMP")})
    env.update(PATH=str(system / "System32"), PYTHONDONTWRITEBYTECODE="1",
               PYTHONNOUSERSITE="1", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               CUDA_VISIBLE_DEVICES="", HIP_VISIBLE_DEVICES="")
    python = media / "python/python.exe"
    probe = ("import ctypes, ensurepip, pathlib, sqlite3, ssl, sys, sysconfig, venv; "
             "assert sys.platform == 'win32' and sys.version_info[:2] == (3, 11); "
             "assert sysconfig.get_platform() == sys.argv[1]; "
             "assert pathlib.Path(sys.base_prefix).samefile(pathlib.Path(sys.executable).parent); "
             "assert pathlib.Path(sysconfig.get_path('stdlib')).samefile("
             "pathlib.Path(sys.executable).parent / 'Lib')")
    subprocess.run([str(python), "-I", "-S", "-B", "-c", probe, sysconfig.get_platform()],
                   cwd=project, env=env, check=True)
    subprocess.run([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
                    str(project / "scripts/windows/setup.ps1"), "-PythonExecutable", str(python),
                    "-OfflineWheels", str(media / "wheels"), "-ExactWheels", "-SkipShortcuts",
                    "-MediaSha256", file_digest(media / "media.sha256")],
                   cwd=project, env=env, check=True)
    subprocess.run([str(project / "env/venv/Scripts/python.exe"), "-B", "-m", "emberos.cli", "--help"],
                   cwd=project, env=env, check=True)


def build_offline_exe(root, output, icon, version, manifest, compiler):
    """Build from tested native media in a private temporary directory."""
    if os.name != "nt" or sys.version_info[:2] != (3, 11):
        raise ValueError("Build with native Windows Python 3.11 to verify the offline runtime and wheels.")
    if output.exists() or output.is_symlink():
        raise FileExistsError("Select a new output file for the offline EXE.")
    verify_wix(root)
    with tempfile.TemporaryDirectory(prefix="emberos-offline-") as directory:
        work = Path(directory).resolve()
        media = work / "media"
        entries = stage_media(manifest, media, windows=True)
        receipt = Path("media.sha256")
        inventory = manifest_text(entries).encode("utf-8")
        (media / receipt).write_bytes(inventory)
        verify_native_windows_media(root, media, work)
        # The native setup must not change any approved input file.
        for relative, digest in entries.items():
            if file_digest(checked_file(media, relative, required=True)) != digest:
                raise ValueError(f"Native verification changed an approved file: {relative}")
        if (media / receipt).read_bytes() != inventory:
            raise ValueError("The approved media inventory changed.")
        exe = work / "EmberOS-Windows-Offline-Setup.exe"
        script = work / "EmberOS.nsi"
        script.write_text(render_nsis(root, exe, icon, version, media=media,
                                      media_paths=[*entries, receipt]),
                          encoding="utf-8-sig")
        subprocess.run([str(compiler.resolve(strict=True)), "/WX", str(script)], check=True, cwd=work)
        # Copy the completed EXE to a new output file.
        with exe.open("rb") as source, output.open("xb") as target:
            try:
                shutil.copyfileobj(source, target)
            except BaseException:
                target.close()
                output.unlink()
                raise
    return len(source_paths(root)) + len(entries) + 1


def main():
    parser = argparse.ArgumentParser(description="Manage the local EmberOS source package.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("build", "install", "upgrade", "remove"):
        subparser = commands.add_parser(command)
        subparser.add_argument("path", type=Path)
        if command == "build":
            subparser.add_argument("--wheel-manifest", type=Path)
    commands.add_parser("verify-wix")
    verify = commands.add_parser("verify-media")
    verify.add_argument("manifest", type=Path)
    verify.add_argument("--windows", action="store_true")
    nsis = commands.add_parser("nsis")
    nsis.add_argument("script", type=Path)
    nsis.add_argument("output", type=Path)
    nsis.add_argument("--icon", required=True, type=Path)
    nsis.add_argument("--version", default="1.0.0")
    offline = commands.add_parser("offline-exe")
    offline.add_argument("output", type=Path)
    offline.add_argument("--icon", required=True, type=Path)
    offline.add_argument("--version", default="1.0.0")
    offline.add_argument("--manifest", required=True, type=Path)
    offline.add_argument("--makensis", required=True, type=Path)
    args = parser.parse_args()

    try:
        if args.command == "build":
            count = build_archive(ROOT, args.path, args.wheel_manifest)
        elif args.command in ("install", "upgrade"):
            count = install(ROOT, args.path, upgrade=args.command == "upgrade")
        elif args.command == "remove":
            count = remove(ROOT, args.path)
        elif args.command == "verify-wix":
            count = verify_wix(ROOT)
        elif args.command == "verify-media":
            with tempfile.TemporaryDirectory(prefix="emberos-media-") as directory:
                count = len(stage_media(args.manifest, Path(directory) / "media", windows=args.windows))
        elif args.command == "offline-exe":
            count = build_offline_exe(ROOT, args.output.absolute(), args.icon, args.version,
                                      args.manifest, args.makensis)
        else:
            script = render_nsis(ROOT, args.output.absolute(), args.icon, args.version)
            args.script.write_text(script, encoding="utf-8-sig")
            count = len(source_paths(ROOT))
        print(f"{args.command}: {count} package files.")
    except (OSError, ValueError, ElementTree.ParseError, BadZipFile, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Package operation failed. {exc}\n")


if __name__ == "__main__":
    main()
