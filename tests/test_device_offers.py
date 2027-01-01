"""Check live device offers and prevent conflicting proposals."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from emberos.needle import _conflicting_subject
from emberos.tools import ToolRegistry
from use_cases import system_queries


class DeviceOffers(unittest.TestCase):
    def test_sensor_visibility_depends_on_live_data(self):
        registry = ToolRegistry()
        sensors = {"battery_status", "cpu_temperature"}
        def offered():
            return {entry["name"] for entry in registry.list_tools(names=sensors)}

        with patch.object(system_queries, "psutil", None):
            self.assertEqual(offered(), set())
        platform = SimpleNamespace(Error=RuntimeError, sensors_battery=lambda: None,
                                   sensors_temperatures=lambda: {})
        with patch.object(system_queries, "psutil", platform):
            self.assertEqual(offered(), set())
            platform.sensors_battery = lambda: object()
            self.assertEqual(offered(), {"battery_status"})
            platform.sensors_temperatures = lambda: {"core": [object()]}
            self.assertEqual(offered(), sensors)
            with patch.object(platform, "sensors_battery", side_effect=OSError):
                self.assertEqual(offered(), {"cpu_temperature"})

    def test_wrong_subject_can_only_block_a_proposal(self):
        registry = {tool["name"]: tool for tool in ToolRegistry().list_tools(
            names={"system_uptime", "ram_status"})}
        if len(registry) != 2:
            self.skipTest("Both measurements must be available.")
        uptime = registry["system_uptime"]
        ram = registry["ram_status"]
        self.assertTrue(_conflicting_subject(uptime, registry, "Check my RAM."))
        self.assertTrue(_conflicting_subject(uptime, registry, "How much memory is free?"))
        self.assertFalse(_conflicting_subject(ram, registry, "How much RAM is free?"))
        self.assertFalse(_conflicting_subject(ram, registry, "Check my memory."))
        self.assertFalse(_conflicting_subject(uptime, registry, "Show me the uptime."))
        self.assertFalse(_conflicting_subject(ram, registry, "Program"))
