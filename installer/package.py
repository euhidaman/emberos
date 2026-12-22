"""Build and install the offline source payload with the standard library."""
import argparse
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile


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


def build_archive(root, output):
    verify_wix(root)
    paths = source_paths(root)
    # Exclusive creation keeps an existing archive intact on build failure.
    with output.open("xb") as stream:
        try:
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                for relative in paths:
                    archive.write(root / relative, relative.as_posix())
        except BaseException:
            stream.close()
            output.unlink()
            raise
    return len(paths)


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


def render_nsis(root, output, icon, version="1.0.0"):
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
    template = (root / "installer/emberos.nsi.in").read_text(encoding="utf-8")
    if not icon.is_file():
        raise FileNotFoundError("Generate the blue installer icon before the NSIS build.")
    header, sidebar = write_bitmaps(icon, output.parent)
    return (template.replace("@VERSION@", version)
            .replace("@CHECK_DIRECTORIES@", nsis_checks(parents))
            .replace("@CHECK_FILES@", nsis_checks(paths))
            .replace("@HEADER@", nsis_quote(header))
            .replace("@SIDEBAR@", nsis_quote(sidebar))
            .replace("@OUTPUT@", nsis_quote(output))
            .replace("@ICON@", nsis_quote(icon.resolve()))
            .replace("@INSTALL_PAYLOAD@", "\n".join(install_lines))
            .replace("@UNINSTALL_PAYLOAD@", "\n".join(uninstall_lines)))


def main():
    parser = argparse.ArgumentParser(description="Manage the local EmberOS source package.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("build", "install", "upgrade", "remove"):
        subparser = commands.add_parser(command)
        subparser.add_argument("path", type=Path)
    commands.add_parser("verify-wix")
    nsis = commands.add_parser("nsis")
    nsis.add_argument("script", type=Path)
    nsis.add_argument("output", type=Path)
    nsis.add_argument("--icon", required=True, type=Path)
    nsis.add_argument("--version", default="1.0.0")
    args = parser.parse_args()

    try:
        if args.command == "build":
            count = build_archive(ROOT, args.path)
        elif args.command in ("install", "upgrade"):
            count = install(ROOT, args.path, upgrade=args.command == "upgrade")
        elif args.command == "remove":
            count = remove(ROOT, args.path)
        elif args.command == "verify-wix":
            count = verify_wix(ROOT)
        else:
            script = render_nsis(ROOT, args.output.absolute(), args.icon, args.version)
            args.script.write_text(script, encoding="utf-8-sig")
            count = len(source_paths(ROOT))
        print(f"{args.command}: {count} package files.")
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        parser.exit(1, f"Package operation failed. {exc}\n")


if __name__ == "__main__":
    main()
