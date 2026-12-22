"""Static checks for documentation and installer resources."""
import re
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from emberos.config import ROOT_DIR


class RepositoryGuides(unittest.TestCase):
    def guide_paths(self):
        return [ROOT_DIR / "README.md", ROOT_DIR / "USER_GUIDE.md",
                ROOT_DIR / "desktop" / "README.md", *ROOT_DIR.glob("docs/**/*.md")]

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

    def test_documentation_is_in_both_installers(self):
        tree = ElementTree.parse(ROOT_DIR / "installer" / "emberos.wxs")
        prefix = "$(var.ProjectRoot)\\"
        wix_files = set()
        for element in tree.iter("{http://schemas.microsoft.com/wix/2006/wi}File"):
            source = element.attrib["Source"]
            self.assertTrue(source.startswith(prefix))
            relative = Path(source.removeprefix(prefix).replace("\\", "/"))
            self.assertTrue((ROOT_DIR / relative).is_file(), str(relative))
            wix_files.add(relative.as_posix())

        script = (ROOT_DIR / "installer" / "build_installer.ps1").read_text(encoding="utf-8")
        nsis_files = set()
        for source in re.findall(r'^\s*File "\$ROOT\\([^"]+)"', script, re.M):
            matches = list(ROOT_DIR.glob(source.replace("\\", "/")))
            self.assertTrue(matches, source)
            nsis_files.update(path.relative_to(ROOT_DIR).as_posix() for path in matches)

        for guide in self.guide_paths():
            relative = guide.relative_to(ROOT_DIR).as_posix()
            with self.subTest(guide=relative):
                self.assertIn(relative, wix_files)
                self.assertIn(relative, nsis_files)
