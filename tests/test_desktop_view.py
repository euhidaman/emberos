"""Static resource checks for hosts without WPF."""
from pathlib import Path
import re
import unittest
import xml.etree.ElementTree as ET


class DesktopView(unittest.TestCase):
    def test_named_controls_and_resources(self):
        root = Path(__file__).resolve().parents[1] / "desktop"
        x = "{http://schemas.microsoft.com/winfx/2006/xaml}"
        theme = ET.parse(root / "Theme.xaml")
        keys = {e.get(x + "Key") for e in theme.iter()}
        for filename in ("Chat.xaml", "Picker.xaml", "Theme.xaml"):
            markup = (root / filename).read_text(encoding="utf8")
            ET.fromstring(markup)
            for key in re.findall(r"\{StaticResource ([\w]+)\}", markup):
                self.assertIn(key, keys)
        chat = ET.parse(root / "Chat.xaml")
        names = {e.get("Name", e.get(x + "Name")): e.tag.split("}")[-1] for e in chat.iter()}
        source = (root / "Chat.cs").read_text(encoding="utf8")
        for control, name in re.findall(r'Find<(\w+)>\("(\w+)"\)', source):
            self.assertIn(name, names)
            if control != "FrameworkElement":
                self.assertEqual(control, names[name])
        for key in re.findall(r'BrushFor\("(\w+)"\)', source):
            self.assertIn(key, keys)
        self.assertEqual(names["StopTask"], "Button")
