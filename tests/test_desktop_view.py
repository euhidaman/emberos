"""Static resource checks for hosts without WPF."""
from pathlib import Path
import tempfile
import time
import re
import unittest
import xml.etree.ElementTree as ET


class DesktopView(unittest.TestCase):
    def test_file_selection_fits_an_ordinary_sentence(self):
        from emberos.desktop_control import file_reference

        path = str(Path(__file__).resolve())
        reference = file_reference(path, " ", " ")
        self.assertEqual(f"Can you rename {reference} to trip.mp4?", f'Can you rename "{path}" to trip.mp4?')
        self.assertEqual(file_reference(path, "e", "?"), f' "{path}"')
        self.assertEqual(file_reference(path, "", ""), f'"{path}" ')
        for invalid in ('a"b', "a\nb", "a\u202eb"):
            with self.assertRaises(ValueError):
                file_reference(invalid, "", "")

    def test_named_controls_and_resources(self):
        root = Path(__file__).resolve().parents[1] / "desktop"
        x = "{http://schemas.microsoft.com/winfx/2006/xaml}"
        theme = ET.parse(root / "Theme.xaml")
        keys = {e.get(x + "Key") for e in theme.iter()}
        for filename in ("Chat.xaml", "Picker.xaml", "Theme.xaml", "Compact.xaml"):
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

    def test_compact_resource_and_package_paths(self):
        root = Path(__file__).resolve().parents[1]
        xaml = ET.parse(root / "desktop" / "Compact.xaml")
        names = {node.get("Name"): node.tag.split("}")[-1] for node in xaml.iter()}
        source = (root / "desktop" / "CompactControl.cs").read_text()
        for control, name in re.findall(r'Get<(\w+)>\("(\w+)"\)', source):
            self.assertIn(name,names)
            if control != "FrameworkElement":
                self.assertEqual(control,names[name])
        self.assertEqual(xaml.getroot().get("ShowActivated"),"False")
        self.assertEqual(xaml.getroot().get("AllowsTransparency"),"True")
        self.assertEqual(xaml.getroot().get("Width"),"420")
        self.assertNotIn("Confirm", names)
        self.assertIn("CompactStop", names)
        for name in ("CompactTrigger","CompactSend","CompactTalk","CompactRead","CompactMute"):
            self.assertEqual(names[name], "Button")
        self.assertEqual(names["CompactInput"], "TextBox")
        self.assertIn("CompactPause", names)
        self.assertIn("CompactExpand", names)
        self.assertIn("ActivityDot", names)
        self.assertIn("CompactDetail", names)
        build = (root / "desktop" / "launch.cmd").read_text()
        self.assertIn("Compact.xaml,Compact.xaml",build)
        self.assertIn("desktop\\CompactControl.cs",build)
        self.assertIn("Compact.xaml",(root / "desktop" / "EmberOS.Desktop.csproj").read_text())
        native = ET.parse(root / "desktop" / "EmberOS.manifest")
        self.assertTrue(any(node.get("level") == "asInvoker" for node in native.iter()))
        self.assertTrue(any(node.text == "PerMonitorV2, PerMonitor" for node in native.iter()))
        self.assertIn("/win32manifest:desktop\\EmberOS.manifest",build)
        manifest = (root / "installer" / "emberos.wxs").read_text()
        for filename in ("desktop\\Compact.xaml","desktop\\CompactControl.cs","emberos\\desktop_control.py",
                         "desktop\\EmberOS.manifest"):
            self.assertIn(filename,manifest)

    def test_geometry_clamps_the_control(self):
        from emberos.desktop_control import clamp_position
        root = Path(__file__).resolve().parents[1]
        view = ET.parse(root / "desktop" / "Compact.xaml").getroot()
        width, height = int(view.get("Width")), int(view.get("MinHeight"))
        # Test coordinate arithmetic with the actual control dimensions.
        area = (-width, -height, width, height)
        x, y = clamp_position(area,width,height)
        self.assertEqual(x,-width//2)
        self.assertEqual(y,area[1]+8)
        self.assertEqual(clamp_position(area,width,height,(-2*width,-2*height)),area[:2])
        self.assertEqual(clamp_position(area,width,height,(width,height)),(0,0))
        self.assertIsNone(clamp_position((0,0,width-1,height),width,height))

    def test_double_escape_and_independent_controls(self):
        from emberos.desktop_control import escape_sequence
        first = time.monotonic_ns()
        stop, previous = escape_sequence(None,first)
        self.assertFalse(stop)
        self.assertEqual(escape_sequence(previous,first+650_000_000),(True,None))
        self.assertFalse(escape_sequence(previous,first+650_000_001)[0])
        self.assertFalse(escape_sequence(None,time.monotonic_ns())[0])
        root = Path(__file__).resolve().parents[1]
        wpf = (root / "desktop" / "Chat.cs").read_text()
        tk = (root / "emberos" / "gui.py").read_text()
        self.assertIn("e.IsRepeat",wpf)
        self.assertIn("escape.ElapsedMilliseconds <= 650",wpf)
        self.assertIn("compact.BindKeys(EscapeKey)",wpf)
        self.assertIn("escape_sequence(self.last_escape,time.monotonic_ns())",tk)
        self.assertIn("self.escape_down",tk)

    def test_task_controls_use_current_state_in_both_desktop_clients(self):
        root = Path(__file__).resolve().parents[1]
        tk = (root / "emberos" / "gui.py").read_text()
        wpf = (root / "desktop" / "Chat.cs").read_text()
        self.assertIn("target, generation = self._control_binding()", tk)
        self.assertIn("state=tk.NORMAL if self._can_stop()", tk)
        self.assertIn("can_stop = self._can_stop()", tk)
        self.assertIn("not current_task_reply(self.task_state, data)", tk)
        self.assertIn("if result is not None and not active:", tk)
        self.assertIn("string target = CurrentControlTarget();", wpf)
        self.assertIn('Find<Button>("StopTask").IsEnabled = CanStopTask();', wpf)
        self.assertIn("bool canStop = CanStopTask();", wpf)
        self.assertIn("!CurrentTaskReply(result)", wpf)
        self.assertIn("if (result != null && !active)", wpf)

    def test_blue_flame_uses_original_asset(self):
        from PIL import Image
        from emberos.desktop_control import flame_icon
        from scripts.generate_icon import generate_icon
        root = Path(__file__).resolve().parents[1]
        with Image.open(root / "desktop" / "EmberOS.ico") as original:
            alpha = original.convert("RGBA").getchannel("A").tobytes()
        icon = flame_icon()
        self.assertEqual(icon.getchannel("A").tobytes(),alpha)
        rgba = icon.tobytes()
        self.assertTrue(all(rgba[offset] <= rgba[offset + 2]
                            for offset in range(0, len(rgba), 4) if rgba[offset + 3]))
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "EmberOS.ico"
            generate_icon(output)
            with Image.open(output) as built:
                self.assertEqual(built.size,icon.size)
