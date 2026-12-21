import unittest
from scripts.patch_bitnet import CPU_OPTIONS, configure


class StaticBuild(unittest.TestCase):
    def test_only_configure_is_patched_and_only_once(self):
        source = ('# ["cmake", "-B", "build"]\n'
                  'run_command(["cmake", "-B", "build", *FLAGS])\n'
                  'run_command(["cmake", "--build", "build"])\n')
        updated = configure(source)
        self.assertIn('"build", "-DBUILD_SHARED_LIBS=OFF", *FLAGS', updated)
        self.assertEqual(updated.count("-DBUILD_SHARED_LIBS=OFF"), 1)
        for option in CPU_OPTIONS:
            self.assertEqual(updated.count(f"-D{option}=OFF"), 1)
        self.assertEqual(configure(updated), updated)

    def test_unknown_or_conflicting_upstream_stops_build(self):
        for source in ['pass', 'run_command(["cmake", "-B", "build", "-DBUILD_SHARED_LIBS=ON"])',
                       'run_command(["cmake", "-B", "build", "-DGGML_CUDA=ON"])']:
            with self.assertRaises(ValueError):
                configure(source)
