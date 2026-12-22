"""Static checks for documentation and installer resources."""
import re
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from emberos.config import ROOT_DIR


WINDOWS_SCRIPTS = ("setup.ps1", "launch.ps1", "emberos.bat")


class RepositoryGuides(unittest.TestCase):
    def guide_paths(self):
        return [ROOT_DIR / name for name in (
            "README.md", "USER_GUIDE.md", "CONTRIBUTING.md", "desktop/README.md",
            "docs/offline-models.md", "docs/verification.md", "docs/packaging.md",
            "benchmarks/README.md", "docs/history/README.md",
            "docs/history/PROTOTYPE-AUDIT.md", "docs/history/PROTOTYPE-STATUS.md",
            "docs/history/WINDOWS-VERIFY.md", "docs/history/desktop-milestones.md",
        )]

    def test_local_links_and_anchors(self):
        for guide in self.guide_paths():
            content = guide.read_text(encoding="utf-8")
            for link in re.findall(r"\]\(([^)]+)\)", content):
                url = urlsplit(link)
                if url.scheme or url.netloc:
                    continue
                target = (guide.parent / unquote(url.path)).resolve() if url.path else guide
                with self.subTest(guide=guide.relative_to(ROOT_DIR), link=link):
                    self.assertTrue(target.is_file(), str(target))
                    if url.fragment:
                        headings = re.findall(r"^#{1,6}\s+(.+)$",
                                              target.read_text(encoding="utf-8"), re.M)
                        anchors = {
                            re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
                            for heading in headings
                        }
                        self.assertIn(unquote(url.fragment), anchors)

    def test_windows_entry_points(self):
        windows = ROOT_DIR / "scripts" / "windows"
        for name in WINDOWS_SCRIPTS:
            with self.subTest(name=name):
                self.assertFalse((ROOT_DIR / name).exists())
                script = windows / name
                self.assertTrue(script.is_file())
                content = script.read_text(encoding="utf-8")
                if script.suffix == ".ps1":
                    # Resolve two parent directories from the script location.
                    self.assertRegex(content, r"(?i)Split-Path\s+-Parent\s+\(\s*"
                                              r"Split-Path\s+-Parent\s+\$PSScriptRoot\s*\)")
                else:
                    self.assertIn(r"%~dp0..\..", content)
                    self.assertRegex(content, r'(?im)\bcall\s+"[^"\n]*\\desktop\\launch\.cmd"')
                    self.assertRegex(content, r"(?im)\s-m\s+emberos\.cli\s+%\*\s+"
                                              r'set\s+"?(\w+)=%ERRORLEVEL%"?\s+'
                                              r'popd\s+exit\s+/b\s+%\1%')

    def test_wix_destinations_and_shortcuts(self):
        tree = ElementTree.parse(ROOT_DIR / "installer" / "emberos.wxs")
        ns = {"w": "http://schemas.microsoft.com/wix/2006/wi"}
        self.assertEqual(tree.find(".//w:Package", ns).get("InstallScope"), "perUser")
        root = tree.find(".//w:Directory[@Id='INSTALLFOLDER']", ns)
        directories = {root.attrib["Id"]: PurePosixPath(".")}

        def collect_directories(parent):
            for child in parent.findall("w:Directory", ns):
                directories[child.attrib["Id"]] = (
                    directories[parent.attrib["Id"]] / child.attrib["Name"])
                collect_directories(child)

        collect_directories(root)
        files = {}
        installed = set()
        referenced = {ref.attrib["Id"] for ref in tree.findall(".//w:ComponentGroupRef", ns)}
        for group in tree.findall(".//w:ComponentGroup", ns):
            self.assertIn(group.attrib["Id"], referenced)
            for component in group.findall("w:Component", ns):
                for node in component.findall("w:File", ns):
                    source = node.attrib["Source"]
                    prefix = "$(var.ProjectRoot)\\"
                    self.assertTrue(source.startswith(prefix))
                    relative = PurePosixPath(source.removeprefix(prefix).replace("\\", "/"))
                    destination = directories[group.attrib["Directory"]] / node.get("Name", relative.name)
                    with self.subTest(source=relative):
                        self.assertTrue((ROOT_DIR / relative).is_file())
                        self.assertEqual(relative, destination)
                    files[node.attrib["Id"]] = destination
                    installed.add(destination)
                if directories.get(group.attrib["Directory"]) == PurePosixPath("config"):
                    self.assertEqual(component.get("Permanent"), "yes")
                    self.assertEqual(component.get("NeverOverwrite"), "yes")
                if directories.get(group.attrib["Directory"]) == PurePosixPath("scripts/windows"):
                    self.assertIsNotNone(component.find("w:RemoveFolder[@On='uninstall']", ns))
                    self.assertNotEqual(component.get("Permanent"), "yes")

        self.assert_installed_paths(installed)

        icon = tree.find(".//w:Icon[@Id='EmberOSIcon.ico']", ns)
        self.assertEqual(icon.attrib["SourceFile"], "$(var.SetupIcon)")
        self.assertEqual(tree.find(".//w:Property[@Id='ARPPRODUCTICON']", ns).get("Value"), icon.get("Id"))
        menu = tree.find(".//w:ComponentGroup[@Id='StartMenuShortcuts']", ns)
        self.assertEqual(menu.attrib["Directory"], "AppMenuFolder")
        component = menu.find("w:Component", ns)
        self.assertIsNotNone(component.find("w:RemoveFolder[@On='uninstall']", ns))
        self.assertNotEqual(component.get("Permanent"), "yes")
        for name, script in (("EmberOS Launch", "launch.ps1"), ("EmberOS Setup", "setup.ps1")):
            shortcut = component.find(f"w:Shortcut[@Name='{name}']", ns)
            self.assertIsNotNone(shortcut)
            self.assertEqual(shortcut.attrib["Target"],
                             r"[SystemFolder]WindowsPowerShell\v1.0\powershell.exe")
            self.assertEqual(shortcut.attrib["WorkingDirectory"], "INSTALLFOLDER")
            self.assertEqual(shortcut.attrib["Icon"], icon.attrib["Id"])
            argument = re.search(r'-File "\[#(\w+)\]"', shortcut.attrib["Arguments"])
            self.assertIsNotNone(argument)
            self.assertEqual(files[argument[1]], PurePosixPath("scripts/windows") / script)

    def assert_installed_paths(self, installed):
        manifest = ROOT_DIR / "installer/payload.txt"
        entries = manifest.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(entries), len(set(entries)))
        self.assertEqual(installed, {PurePosixPath(entry) for entry in entries})
        required = self.guide_paths() + [ROOT_DIR / "scripts/windows" / name
                                         for name in WINDOWS_SCRIPTS]
        for pattern in ("emberos/*.py", "emberos/*.json", "use_cases/*.py",
                        "desktop/*.py", "desktop/*.cs", "desktop/*.xaml", "desktop/*.cmd",
                        "desktop/*.ico", "desktop/*.csproj", "desktop/*.manifest",
                        "scripts/*.py", "scripts/*.cs", "benchmarks/*.py",
                        "config/default.json", "config/emberos.toml",
                        "installer/package.py", "installer/payload.txt"):
            required.extend(ROOT_DIR.glob(pattern))
        for path in required:
            with self.subTest(path=path):
                self.assertIn(PurePosixPath(path.relative_to(ROOT_DIR).as_posix()), installed)
        for name in WINDOWS_SCRIPTS:
            self.assertNotIn(PurePosixPath(name), installed)
        self.assertTrue(all(path.parts[0] not in {"env", "models", "data", "logs", "build", "tests"}
                            for path in installed))

    def test_nsis_destinations_and_shortcuts(self):
        with tempfile.TemporaryDirectory(prefix="emberos NSIS ") as directory:
            script_path = Path(directory) / "emberos.nsi"
            output = Path(directory) / "EmberOS Setup.exe"
            icon = Path(directory) / "EmberOS Setup.ico"
            subprocess.run([sys.executable, "-B", str(ROOT_DIR / "scripts/generate_icon.py"), str(icon)],
                           cwd=directory, check=True, capture_output=True, timeout=20)
            from PIL import Image
            with Image.open(icon) as generated:
                rgba = generated.convert("RGBA").tobytes()
                self.assertTrue(all(rgba[offset] <= rgba[offset + 2]
                                    for offset in range(0, len(rgba), 4) if rgba[offset + 3]))
            subprocess.run([sys.executable, "-B", str(ROOT_DIR / "installer/package.py"),
                            "nsis", str(script_path), str(output), "--icon", str(icon)], cwd=directory,
                           check=True, capture_output=True, timeout=20)
            script = script_path.read_text(encoding="utf-8-sig")
            quoted = str(icon.resolve()).replace("$", "$$").replace('"', r'$\"')
            for define in ("MUI_ICON", "MUI_UNICON"):
                self.assertIn(f'!define {define} "{quoted}"', script)

        self.assertIn("RequestExecutionLevel user", script)
        install = script.split('Section "Install"\n', 1)[1].split("SectionEnd", 1)[0]
        uninstall = script.split('Section "Uninstall"\n', 1)[1].split("SectionEnd", 1)[0]
        installed = set()
        destination = None
        overwrite = True
        preserved = set()
        for line in install.splitlines():
            out = re.fullmatch(r'\s*SetOutPath "?(\$INSTDIR(?:\\[^"]+)?)"?', line)
            if out:
                destination = PurePosixPath(out[1].removeprefix("$INSTDIR").lstrip("\\").replace("\\", "/"))
            mode = re.fullmatch(r"\s*SetOverwrite (on|off)", line)
            if mode:
                overwrite = mode[1] == "on"
            source = re.fullmatch(r'\s*File "([^"]+)"', line)
            if source:
                path = Path(source[1].replace("$$", "$"))
                self.assertTrue(path.is_file(), str(path))
                relative = PurePosixPath(path.relative_to(ROOT_DIR).as_posix())
                self.assertIsNotNone(destination)
                target = destination / path.name
                self.assertEqual(relative, target)
                self.assertNotIn(target, installed)
                installed.add(target)
                if not overwrite:
                    preserved.add(target)

        self.assert_installed_paths(installed)
        self.assertEqual(preserved, {PurePosixPath("config/default.json"),
                                     PurePosixPath("config/emberos.toml")})
        deleted = {PurePosixPath(path.replace("\\", "/")) for path in
                   re.findall(r'(?m)^\s*Delete "\$INSTDIR\\([^"]+)"', uninstall)}
        self.assertEqual(deleted, installed - preserved | {PurePosixPath("Uninstall.exe")})
        self.assertNotRegex(uninstall, r"(?im)^\s*RMDir /r ")

        # Resolve the quoted script and icon paths against the actual package.
        links = dict(re.findall(r'(?m)^\s*CreateShortCut "([^"]+)" (.+)$', install))
        for name, script_name in (("EmberOS Launch", "launch.ps1"), ("EmberOS Setup", "setup.ps1")):
            link = rf"$SMPROGRAMS\EmberOS\{name}.lnk"
            command = links[link]
            self.assertTrue(command.startswith(r'"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" '))
            argument = re.search(r'-File \$\\"\$INSTDIR\\([^"$]+)\$\\"', command)
            self.assertIsNotNone(argument, command)
            target = PurePosixPath(argument[1].replace("\\", "/"))
            self.assertEqual(target, PurePosixPath("scripts/windows") / script_name)
            self.assertIn(target, installed)
            self.assertIn(r'"$INSTDIR\Uninstall.exe"', command)
            self.assertLess(install.index(r'WriteUninstaller "$INSTDIR\Uninstall.exe"'),
                            install.index(f'CreateShortCut "{link}"'))

        self.assertIn(r'"$INSTDIR\Uninstall.exe"', links[r"$SMPROGRAMS\EmberOS\Uninstall.lnk"])
        self.assertIn(r'WriteUninstaller "$INSTDIR\Uninstall.exe"', install)
        self.assertIn(PurePosixPath("Uninstall.exe"), deleted)
        for link in links:
            self.assertIn(f'Delete "{link}"', uninstall)
        self.assertIn(r'RMDir "$SMPROGRAMS\EmberOS"', uninstall)

    def test_current_script_references(self):
        active = [path for path in self.guide_paths() if "history" not in path.parts]
        wix = ROOT_DIR / "installer/emberos.wxs"
        active.extend((wix, ROOT_DIR / "installer/build_installer.ps1",
                       ROOT_DIR / "installer/emberos.nsi.in"))
        for node in ElementTree.parse(wix).findall(".//{*}File"):
            source = node.attrib["Source"].removeprefix("$(var.ProjectRoot)\\")
            path = ROOT_DIR / source.replace("\\", "/")
            if path.suffix in {".py", ".cs", ".cmd", ".bat", ".ps1"}:
                active.append(path)
        for path in active:
            content = path.read_text(encoding="utf-8").replace("\\\\", "\\").replace("\\", "/")
            for match in re.finditer(r"\b(?:setup\.ps1|launch\.ps1|emberos\.bat)\b", content):
                with self.subTest(path=path.relative_to(ROOT_DIR), reference=match[0]):
                    self.assertTrue(content[:match.start()].endswith("scripts/windows/"))

    def test_wpf_resource_manifests(self):
        desktop = ROOT_DIR / "desktop"
        project = ElementTree.parse(desktop / "EmberOS.Desktop.csproj")
        resources = set(project.find(".//EmbeddedResource").attrib["Include"].split(";"))
        self.assertEqual(resources, {path.name for path in desktop.glob("*.xaml")})
        command = (desktop / "launch.cmd").read_text(encoding="utf-8")
        compiler_resources = dict(re.findall(r"/resource:desktop\\([^, ]+),([^ ]+)", command))
        self.assertEqual(compiler_resources, {name: name for name in resources})
        chat = (desktop / "Chat.cs").read_text(encoding="utf-8")
        loaded = set(re.findall(r'Load<[^>]+>\("([^"]+\.xaml)"\)', chat))
        self.assertEqual(loaded, resources)
        for name in resources:
            ElementTree.parse(desktop / name)
        manifest = project.find(".//ApplicationManifest").text
        self.assertIn(f"/win32manifest:desktop\\{manifest}", command)
        tree = ElementTree.parse(desktop / manifest)
        permission = tree.find(".//{*}requestedExecutionLevel")
        self.assertEqual(permission.attrib, {"level": "asInvoker", "uiAccess": "false"})

    def test_documented_cli_commands(self):
        # Exercise the actual CLI from the checkout without starting a service.
        result = subprocess.run(
            [sys.executable, "-B", "-m", "emberos.cli", "--help"],
            cwd=ROOT_DIR, text=True, capture_output=True, check=True, timeout=20)
        readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
        for command in re.findall(r"python -B -m emberos\.cli (\w[\w-]*)(?=\s|$)", readme):
            with self.subTest(command=command):
                self.assertRegex(result.stdout, rf"(?m)^\s+{re.escape(command)}\s")
        for command in re.findall(r"emberos\.bat (\w[\w-]*)(?=\s|$)", readme):
            if command not in {"gui", "desktop"}:
                self.assertRegex(result.stdout, rf"(?m)^\s+{re.escape(command)}\s")
