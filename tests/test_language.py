"""Language boundary checks. No model reply or audio is simulated."""

import ast
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from emberos import snapshot
from emberos.agent import EmberAgent
from emberos.config import Config, ROOT_DIR
from emberos.interpreter import CapabilityOffer, SYSTEM, parse_proposal, validate_steps, validate_observations
from emberos.model_http import ContextLimit
from emberos.model_packs import ModelError
from emberos.policy import DENIED, MAX_CALLS, PolicyError
from use_cases.file_analysis import read_document_text


class LanguageBoundary(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        previous = snapshot.BACKUP_DIR
        snapshot.BACKUP_DIR = self.root / "journal"
        self.addCleanup(setattr, snapshot, "BACKUP_DIR", previous)
        self.source = self.root / "README.md"
        shutil.copy2(ROOT_DIR / "README.md", self.source)
        self.agent = EmberAgent(Config(memory_db_path=str(self.root / "memory.db"),
                                       model_path=str(self.root / "absent.gguf"),
                                       model_pack_dir=str(self.root / "packs")))
        self.addCleanup(self.agent.stop)

    def test_actual_project_data_does_not_parse_as_model_response(self):
        offered = {tool["name"]: tool for tool in self.agent.tools.list_tools()}
        for path in (self.source, ROOT_DIR / "config" / "default.json",
                     ROOT_DIR / "emberos" / "model_catalog.json"):
            with self.subTest(file=path.name):
                with self.assertRaises(PolicyError):
                    parse_proposal(path.read_text(encoding="utf-8"), offered, {})

    def test_proposals_require_full_offered_schema(self):
        step = {"id": "read", "depends_on": [], "tool": "read_file",
                "params": {"path": str(self.source)}}
        with self.assertRaises(PolicyError):
            validate_steps([step], {})
        schema = next(tool for tool in self.agent.tools.list_tools() if tool["name"] == "read_file")
        self.assertEqual(validate_steps([step], {"read_file": schema}), [step])
        self.assertIsNone(self.agent.pending_confirmation)

    def test_full_input_and_context_bound(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        messages = self.agent.ctx_manager.get_messages_for_llm(
            self.agent.session_id, "Interpret the request.", text, 512)
        self.assertEqual(json.loads(messages[-1]["content"])["latest"]["request"], text)
        with self.assertRaises(ModelError):
            self.agent.ctx_manager.get_messages_for_llm(
                self.agent.session_id, "Interpret the request.",
                (ROOT_DIR / "emberos" / "tools.py").read_text(encoding="utf-8"), 512)
        self.assertEqual(self.agent.bitnet.get_server_status(), "stopped")

    def test_compact_catalog_and_shortlist_use_exact_live_descriptors(self):
        descriptors = self.agent.tools.list_tools()
        offer = CapabilityOffer(descriptors)
        request = {"request": (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")}
        initial = offer.messages(self.agent, SYSTEM, request, 512)
        directory = json.loads(initial[0]["content"].split("\nCapability directory: ", 1)[1])
        self.assertEqual({name for members in directory.values() for name in members}, set(offer.registry))
        self.assertEqual(directory, offer.directory(offer.detailed))
        detailed = offer.directory(set(offer.groups))
        for descriptor in descriptors:
            group = detailed[descriptor["group"]]
            self.assertEqual(group[descriptor["name"]], descriptor["description"])
        self.assertNotIn("Offered tool schemas:", initial[0]["content"])
        self.assertEqual(json.loads(initial[-1]["content"])["latest"], request)

        selected = ["read_file", "list_tasks"]
        offer.select_tools(selected)
        narrowed = offer.messages(self.agent, SYSTEM, request, 512)
        schemas = json.loads(narrowed[0]["content"].split("\nOffered tool schemas: ", 1)[1])
        self.assertEqual(schemas, [offer.registry[name] for name in selected])
        self.assertEqual(json.loads(narrowed[-1]["content"])["latest"], request)
        read = {"id": "read", "depends_on": [], "tool": "read_file",
                "params": {"path": str(self.source)}}
        self.assertEqual(validate_steps([read], offer.offered), [read])

        offer.select_tools(["list_tasks"])
        offer.messages(self.agent, SYSTEM, request, 512)
        with self.assertRaises(PolicyError):
            validate_steps([read], offer.offered)
        offer.select_tools(list(reversed(selected)))
        with self.assertRaisesRegex(ModelError, "repeated"):
            offer.messages(self.agent, SYSTEM, request, 512)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_group_expansion_preserves_request_at_context_limit(self):
        descriptors = self.agent.tools.list_tools()
        request = {"request": self.source.read_text(encoding="utf-8")}
        expanded = CapabilityOffer(descriptors)
        expanded.expand_groups(["tasks"])
        messages = expanded.messages(self.agent, SYSTEM, request, 512)
        size = sum(len(message["content"].encode("utf-8")) + 64 for message in messages)
        # Derive the limit from the actual scoped input.
        self.agent.config.context_size = (size + 3) // 4 + 512

        offer = CapabilityOffer(descriptors)
        compact = offer.messages(self.agent, SYSTEM, request, 512)
        self.assertEqual(offer.detailed, set())
        self.assertEqual(json.loads(compact[-1]["content"])["latest"], request)
        self.assertEqual(offer.directory(set()), json.loads(
            compact[0]["content"].split("\nCapability directory: ", 1)[1]))
        offer.expand_groups(["tasks"])
        scoped = offer.messages(self.agent, SYSTEM, request, 512)
        self.assertEqual(scoped, messages)
        self.assertEqual(offer.offered, {})
        with self.assertRaisesRegex(ModelError, "repeated"):
            offer.messages(self.agent, SYSTEM, request, 512)

        oversized = {"request": (ROOT_DIR / "emberos" / "tools.py").read_text(encoding="utf-8")}
        with self.assertRaises(ContextLimit):
            CapabilityOffer(descriptors).messages(self.agent, SYSTEM, oversized, 512)

    def test_initial_directory_preserves_available_history(self):
        descriptors = self.agent.tools.list_tools()
        request = {"request": (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")}
        previous = self.source.read_text(encoding="utf-8")
        self.agent.conv_store.add(self.agent.session_id, "user", previous)
        compact = CapabilityOffer(descriptors)
        compact.detailed = set()
        messages = compact.messages(self.agent, SYSTEM, request, 512)
        history = json.loads(messages[-1]["content"])
        self.assertTrue(history["history_complete"])
        size = sum(len(message["content"].encode("utf-8")) + 64 for message in messages)
        self.agent.config.context_size = (size + 3) // 4 + 512

        offer = CapabilityOffer(descriptors)
        actual = offer.messages(self.agent, SYSTEM, request, 512)
        self.assertEqual(offer.detailed, set())
        self.assertEqual(actual, messages)
        self.assertEqual(history["history"][0]["data"], previous)
        offer.select_tools(["read_file"])
        with self.assertRaisesRegex(ContextLimit, "context limit for prior records"):
            offer.messages(self.agent, SYSTEM, request, 512)
        self.assertIsNone(self.agent.pending_confirmation)

    def test_capability_selection_rejects_prohibited_and_invalid_ids(self):
        offer = CapabilityOffer(self.agent.tools.list_tools())
        available = list(offer.registry)
        for names in ([], [available[0], available[0]], available[:MAX_CALLS + 1], sorted(DENIED)):
            with self.subTest(names=names):
                with self.assertRaises(PolicyError):
                    offer.select_tools(names)
        for denied in DENIED:
            self.assertNotIn(denied, offer.registry)
            with self.assertRaises(PolicyError):
                offer.select_tools([denied])
        with self.assertRaises(PolicyError):
            offer.expand_groups([available[0]])
        self.assertEqual(offer.offered, {})
        # Every live capability can enter a bounded schema offer.
        seen = set()
        for index in range(0, len(available), MAX_CALLS):
            names = available[index:index + MAX_CALLS]
            offer.select_tools(names)
            self.assertEqual(offer.offered, {name: offer.registry[name] for name in names})
            seen.update(offer.offered)
        self.assertEqual(seen, set(available))
        self.assertIsNone(self.agent.pending_confirmation)
        self.assertEqual(self.agent.bitnet.get_server_status(), "stopped")

    def test_document_limit_uses_actual_file_size(self):
        content = self.source.read_text(encoding="utf-8")
        self.assertEqual(read_document_text(str(self.source), len(content)), content)
        with self.assertRaisesRegex(ValueError, "text limit"):
            read_document_text(str(self.source), len(content) - 1)

    def test_duplicate_effect_rejects_entire_plan(self):
        target = self.root / "copy.md"
        steps = [{"id": ident, "depends_on": [], "tool": "copy_file",
                  "params": {"src": str(self.source), "dst": str(target)}}
                 for ident in ("first", "second")]
        self.assertIn("repeats an effect", self.agent.run_operations(steps))
        self.assertFalse(target.exists())
        self.assertIsNone(self.agent.pending_confirmation)

    def test_failed_read_blocks_dependent_effect(self):
        # Use a real project binary as a file without a text reader.
        image = self.root / "EmberOS.ico"
        shutil.copy2(ROOT_DIR / "desktop" / "EmberOS.ico", image)
        steps = [{"id": "read", "depends_on": [], "tool": "read_file",
                  "params": {"path": str(image)}},
                 {"id": "delete", "depends_on": ["read"], "tool": "delete_file",
                  "params": {"path": str(self.source)}}]
        original = self.source.read_bytes()
        self.agent.run_operations(steps)
        identity = self.agent.pending_confirmation["identity"]
        result = self.agent.decide_preview("approve", identity)
        self.assertIn("no local text reader", result)
        self.assertEqual(self.source.read_bytes(), original)

    def test_observation_boundary_uses_live_read_schemas(self):
        offered = {item["name"]: item for item in self.agent.tools.list_tools()}
        read = {"id": "read", "depends_on": [], "tool": "read_file",
                "params": {"path": str(self.source)}}
        effect = {"id": "copy", "depends_on": [], "tool": "copy_file",
                  "params": {"src": str(self.source), "dst": str(self.root / self.source.name)}}
        self.assertEqual(validate_observations([read], offered), [read])
        with self.assertRaises(PolicyError):
            validate_observations([read, effect], offered)
        analysis = {"id": "analysis", "depends_on": [], "tool": "summarize_file",
                    "params": {"path": str(self.source)}}
        with self.assertRaises(PolicyError):
            validate_observations([analysis], offered)
        with self.assertRaises(PolicyError):
            validate_steps([analysis, {**effect, "depends_on": ["analysis"]}], offered)

    def test_approved_observation_records_actual_read_before_model_check(self):
        # Exercise the typed observation boundary with a real project document.
        # No model generates a proposal or a continuation in this test.
        original = self.source.read_text(encoding="utf-8")
        request = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        steps = [{"id": "read", "depends_on": [], "tool": "read_file",
                  "params": {"path": str(self.source)}}]

        def preview():
            prepared, decisions, registry_digest = self.agent._prepare_proposals(steps, observations_only=True)
            response, continuation = self.agent._observe(prepared, decisions, registry_digest,
                                                         self.agent._continuation(request))
            self.assertIsNone(continuation)
            return response

        self.agent._run(preview)
        pending = self.agent.pending_confirmation
        self.assertIsNotNone(pending)
        self.assertEqual(pending["continuation"]["request"], request)
        self.assertEqual(pending["continuation"]["observations"], [])
        self.assertIn("unavailable", self.agent.decide_preview("approve", pending["identity"]))
        self.assertIsNone(self.agent.pending_confirmation)
        records = self.agent.conv_store.get_recent(self.agent.session_id)
        evidence, = [json.loads(row["tool_calls"]) for row in records if row["role"] == "tool_result"]
        self.assertEqual(evidence["status"], "settled")
        self.assertEqual(evidence["result"], original)
        self.assertEqual(evidence["params"]["path"], str(self.source))
        self.assertEqual(self.agent.bitnet.get_server_status(), "stopped")

    def test_identical_observation_cannot_repeat_within_a_request(self):
        text = (ROOT_DIR / "config" / "default.json").read_text(encoding="utf-8")
        steps = [{"id": "cpu", "depends_on": [], "tool": "cpu_info", "params": {}}]

        def observe():
            prepared, decisions, registry_digest = self.agent._prepare_proposals(steps, observations_only=True)
            response, continuation = self.agent._observe(prepared, decisions, registry_digest,
                                                          self.agent._continuation(text))
            self.assertIn("CPU:", response)
            self.assertIsNotNone(continuation)
            self.assertEqual(len(continuation["observations"]), 1)
            return self.agent._observe(prepared, decisions, registry_digest, continuation)

        self.assertIn("repeated an unchanged observation", self.agent._run(observe))
        outcomes = [row for row in self.agent.conv_store.get_recent(self.agent.session_id)
                    if row["role"] == "tool_result"]
        self.assertEqual(len(outcomes), 1)

    def test_partial_move_evidence_uses_actual_committed_paths(self):
        from use_cases.file_ops import execute_move_plan, organize_folder_by_type
        inbox = self.root / "inbox"
        inbox.mkdir()
        for path in (ROOT_DIR / "README.md", ROOT_DIR / "config" / "default.json"):
            shutil.copy2(path, inbox / path.name)
        originals = {path.name: path.read_bytes() for path in inbox.iterdir()}
        manager = self.agent.snapshot_mgr
        job = manager.new_job()

        def stop_after_committed():
            return any(entry.get("job_id") == job and entry.get("state") == "committed"
                       for entry in manager.list_snapshots())

        plan = organize_folder_by_type(str(inbox))["move_plan"]
        result = execute_move_plan(str(inbox), plan, manager, cancelled=stop_after_committed, job_id=job)
        self.assertTrue(result["interrupted"])
        self.assertEqual(result["total_moved"], len(result["completed"]))
        self.assertGreater(result["total_moved"], 0)
        self.assertLess(result["total_moved"], len(plan))
        for entry in result["completed"]:
            source, destination = Path(entry["source"]), Path(entry["destination"])
            self.assertFalse(source.exists())
            self.assertEqual(destination.read_bytes(), originals[source.name])
        manager.rollback_last_batch()
        self.assertEqual({path.name: path.read_bytes() for path in inbox.iterdir()}, originals)

    def test_history_keeps_each_settled_and_failed_step(self):
        image = self.root / "EmberOS.ico"
        shutil.copy2(ROOT_DIR / "desktop" / "EmberOS.ico", image)
        target = self.root / "copy.md"
        steps = [
            {"id": "actual", "depends_on": [], "tool": "read_file", "params": {"path": str(self.source)}},
            {"id": "binary", "depends_on": ["actual"], "tool": "read_file", "params": {"path": str(image)}},
            {"id": "copy", "depends_on": ["binary"], "tool": "copy_file",
             "params": {"src": str(self.source), "dst": str(target)}},
        ]
        self.agent.run_operations(steps)
        self.agent.decide_preview("approve", self.agent.pending_confirmation["identity"])
        history = self.agent.conv_store.get_recent(self.agent.session_id)
        outcomes = [(row["role"], json.loads(row["tool_calls"])) for row in history if row["tool_calls"]]
        self.assertEqual([role for role, _ in outcomes], ["tool_result", "tool_failure"])
        self.assertEqual([data["step_id"] for _, data in outcomes], ["actual", "binary"])
        self.assertEqual(outcomes[0][1]["result"], self.source.read_text(encoding="utf-8"))
        self.assertIn("no local text reader", outcomes[1][1]["result"])
        self.assertFalse(target.exists())

    def test_strict_folder_observations_read_actual_content(self):
        # A copied binary with a document extension must produce a skipped entry.
        binary = self.root / "invalid.docx"
        shutil.copy2(ROOT_DIR / "desktop" / "EmberOS.ico", binary)
        for tool, params in (
            ("batch_read_folder", {"folder": str(self.root), "extensions": ["md", "docx"],
                                   "max_chars_per_file": 16000}),
            ("grep_folder", {"folder": str(self.root), "extensions": ["md", "docx"],
                             "pattern": self.source.stem}),
        ):
            with self.subTest(tool=tool):
                steps = [{"id": "read", "depends_on": [], "tool": tool, "params": params}]
                self.agent.run_operations(steps)
                response = self.agent.decide_preview("approve", self.agent.pending_confirmation["identity"])
                self.assertIn(binary.name, response)
                record = next(row for row in reversed(self.agent.conv_store.get_recent(self.agent.session_id))
                              if row["role"] == "tool_result")
                output = json.loads(record["tool_calls"])["result"]
                self.assertTrue(any(binary.name in str(item) for item in output["skipped"]))
                if tool == "batch_read_folder":
                    document, = output["files"]
                    self.assertEqual(document["text"], self.source.read_text(encoding="utf-8"))

    def test_approved_analysis_reports_missing_model(self):
        original = self.source.read_bytes()
        self.agent.run_operations([{"id": "analysis", "depends_on": [],
                                    "tool": "summarize_file",
                                    "params": {"path": str(self.source)}}])
        result = self.agent.decide_preview("approve", self.agent.pending_confirmation["identity"])
        self.assertIn("unavailable", result)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(self.agent.bitnet.get_server_status(), "stopped")

    def test_manual_cpu_diagnostics_without_model(self):
        schemas = {item["name"] for item in self.agent.tools.list_tools()}
        self.assertIn("cpu_info", schemas)
        result = self.agent.run_operations([{"id": "cpu", "depends_on": [],
                                             "tool": "cpu_info", "params": {}}])
        self.assertIn("CPU:", result)
        self.assertIsNone(self.agent.pending_confirmation)
        if "ram_status" in schemas:
            result = self.agent.run_operations([{"id": "ram", "depends_on": [],
                                                 "tool": "ram_status", "params": {}}])
            self.assertIn("GiB available", result)
            self.assertIsNone(self.agent.pending_confirmation)
        self.assertEqual(self.agent.bitnet.get_server_status(), "stopped")

    def test_note_save_and_query_use_sqlite(self):
        self.agent.notes_mgr.set_consent(True)
        title = self.source.name
        text = self.source.read_text(encoding="utf-8")
        self.agent.run_operations([{"id": "note", "depends_on": [], "tool": "note_save",
                                    "params": {"title": title, "content": text, "tags": []}}])
        self.agent.decide_preview("approve", self.agent.pending_confirmation["identity"])
        self.assertEqual(self.agent.notes_mgr.count(), 1)
        self.agent.run_operations([{"id": "notes", "depends_on": [], "tool": "note_query",
                                    "params": {"query": title}}])
        result = self.agent.decide_preview("approve", self.agent.pending_confirmation["identity"])
        self.assertIn(title, result)
        self.assertEqual(self.agent.notes_mgr.search(title)[0]["content"], text)


class LanguageSourceRegression(unittest.TestCase):
    def test_legacy_routers_are_absent_from_product_entry_points(self):
        for name in ("router.py", "file_intent.py"):
            self.assertFalse((ROOT_DIR / "emberos" / name).exists())
        from xml.etree import ElementTree
        wix = ElementTree.parse(ROOT_DIR / "installer" / "emberos.wxs")
        for node in wix.findall(".//{http://schemas.microsoft.com/wix/2006/wi}File"):
            source = node.get("Source", "").replace("\\", "/")
            if source.startswith("$(var.ProjectRoot)/"):
                self.assertTrue((ROOT_DIR / source.removeprefix("$(var.ProjectRoot)/")).is_file(), source)
        prohibited = {"_route_special_intents", "_route_via_manifest", "_check_confirmation",
                      "_extract_tool_calls", "_build_handler_map", "voice_intent",
                      "relevant_names", "TOOL_MANIFEST", "APP_ALIASES", "_TOOL_CATEGORIES"}
        for filename in ("agent.py", "policy.py", "voice.py", "service.py", "gui.py", "cli.py"):
            tree = ast.parse((ROOT_DIR / "emberos" / filename).read_text(encoding="utf-8"))
            names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
            names.update(node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))
            self.assertFalse(names & prohibited, filename)

    def test_desktop_buttons_use_typed_paths(self):
        wpf = (ROOT_DIR / "desktop" / "Chat.cs").read_text(encoding="utf-8")
        tk = (ROOT_DIR / "emberos" / "gui.py").read_text(encoding="utf-8")
        self.assertIn('Operation("Memory status", "ram_status"', wpf)
        self.assertIn('Review("approve")', wpf)
        self.assertIn('Review("cancel")', wpf)
        self.assertIn('"approval"', tk)
        self.assertIn('"action": "rollback"', tk)
        self.assertIn('client.PostAsync("dialogue",body)', wpf)
        self.assertIn('SendRequest("Review revision", "revision"', wpf)
        self.assertIn('pause_generation=pause', wpf)
        self.assertIn('f"{self.api_base}/dialogue"', tk)
        self.assertIn('self._start_query(dict(self.revision_offer), "revision")', tk)
        self.assertNotIn("Tool JSON", tk)
