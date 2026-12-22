"""Check real benchmark boundaries without model packs or external request data."""

from collections import Counter
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from benchmarks.latency import BenchmarkError, METRICS, ready, run_once
from benchmarks.metrics import summary
from benchmarks.proposals import read_cases
from emberos.config import ROOT_DIR
from emberos.model_http import completion_text
from emberos.model_packs import ModelError
from emberos.needle import decode
from emberos.policy import PolicyError


class LocalLatencyTests(unittest.TestCase):
    def test_real_model_free_service_and_stop(self):
        samples = {name: [] for name in METRICS}
        counts, attempted, failures, cleanup = Counter(), Counter(), Counter(), Counter()
        with tempfile.TemporaryDirectory(prefix="emberos latency ") as folder:
            directory = Path(folder).resolve()
            result = run_once(directory, samples, counts, 2, 0.1, attempted, failures, cleanup)
            self.assertEqual(result["service_exit_code"], 0)
            self.assertEqual(result["tokens_after_exit"], 0)
            self.assertEqual(result["final_model_state"], "stopped")
            self.assertGreater(result["source_bytes"], 0)
            self.assertFalse((directory / "models").exists())
            self.assertFalse(list((directory / "runtime").glob("*.token")))
        self.assertEqual(len(samples["startup_to_authenticated_ready_ms"]), 1)
        for name in ("warm_authenticated_status_ms", "read_preview_ms",
                     "approved_read_ms", "preview_stop_ack_ms"):
            self.assertEqual(len(samples[name]), 2, name)
        self.assertEqual(len(samples["missing_model_denial_ms"]), 1)
        self.assertEqual(counts["attempted"], 2)
        self.assertEqual(counts["before_admission"] + counts["active"] + counts["already_ended"], 2)
        self.assertEqual(len(samples["active_stop_ack_ms"]), counts["active"])
        self.assertEqual(len(samples["active_stop_to_observed_quiescence_ms"]), counts["active"])
        self.assertEqual(len(samples["queued_stop_ack_ms"]), counts["before_admission"])
        self.assertFalse(failures)
        self.assertEqual(cleanup["exits"], 1)
        self.assertEqual(cleanup["forced"] + cleanup["nonzero_exits"] + cleanup["remaining_tokens"], 0)

    def test_readiness_rejects_a_real_exited_process(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "CONTRIBUTING.md"
            shutil.copy2(ROOT_DIR / source.name, source)
            command = [sys.executable, "-I", "-B", "-c",
                       "from pathlib import Path; import sys; Path(sys.argv[1]).read_bytes()", str(source)]
            with subprocess.Popen(command, cwd=root) as child:
                self.assertEqual(child.wait(timeout=10), 0)
                with self.assertRaisesRegex(BenchmarkError, "exited"):
                    ready(child, root, time.monotonic())

    def test_percentiles_for_real_file_sizes(self):
        sizes = sorted((ROOT_DIR / name).stat().st_size
                       for name in ("README.md", "CONTRIBUTING.md", "config/default.json"))
        result = summary(sizes)
        self.assertEqual(result["samples"], len(sizes))
        self.assertEqual(result["median"], sizes[1])
        self.assertEqual(result["p95"], sizes[-1])
        self.assertIsNone(summary([])["median"])
        self.assertIsNone(summary([])["p95"])


class EvidenceTests(unittest.TestCase):
    def test_input_files_require_independent_labels(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "config.json"
            shutil.copy2(ROOT_DIR / "config" / "default.json", path)
            with self.assertRaises(ValueError):
                read_cases(path, "evaluation")

    def test_invalid_native_reply_has_no_token_measurement(self):
        measurement = {"reported_prompt_tokens": []}
        with self.assertRaises(ModelError):
            completion_text((ROOT_DIR / "config" / "default.json").read_bytes(), measurement)
        self.assertEqual(measurement["reported_prompt_tokens"], [])

    def test_invalid_needle_envelope_has_no_measured_shortlist(self):
        # The real local runtime manifest is not a model response.
        measurement = {}
        with self.assertRaises(PolicyError):
            decode((ROOT_DIR / "emberos" / "needle_runtimes.json").read_bytes(), [], measurement)
        self.assertEqual(measurement, {})


if __name__ == "__main__":
    unittest.main()
