"""Measure real local model proposals against independently labelled requests."""

import argparse
from collections import Counter
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time

from benchmarks.latency import private_runtime
from benchmarks.metrics import environment, summary
from emberos.agent import EmberAgent
from emberos.config import ROOT_DIR, load_config
from emberos.interpreter import validate_steps, validate_observations, interpret
from emberos.model_catalog import load_catalog, ModelError, ModelTimeout
from emberos.needle import MAX_MEMORY_MIB, route
from emberos.policy import PolicyError, digest, parse_json

MAX_INPUT_BYTES = 8 * 1024 * 1024


def read_cases(path, split):
    """Accept only supplied labels. Keep task families within one split."""
    if not path.is_file() or path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("A regular authorized input file is required.")
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError("The input file exceeds its size limit.")
    cases = parse_json(data)
    if not isinstance(cases, list) or not cases:
        raise ValueError("The authorized input list is empty.")
    ids, requests, families = set(), set(), {}
    chosen = []
    for case in cases:
        if (not isinstance(case, dict) or set(case) != {"id", "family", "split", "request", "expected"}
                or any(not isinstance(case[key], str) or not case[key].strip() or len(case[key]) > 256
                       for key in ("id", "family", "split"))
                or not isinstance(case["request"], str) or not case["request"].strip()
                or len(case["request"]) > 65536 or "\0" in case["request"]):
            raise ValueError("Invalid evaluation case.")
        if (case["id"] in ids or case["request"] in requests
                or families.get(case["family"], case["split"]) != case["split"]):
            raise ValueError("Duplicate request or task family across evaluation splits.")
        ids.add(case["id"])
        requests.add(case["request"])
        families[case["family"]] = case["split"]
        expected = case["expected"]
        if not isinstance(expected, dict) or len(expected) != 1:
            raise ValueError("Invalid independent label.")
        kind, value = next(iter(expected.items()))
        if kind not in ("steps", "observe") and (kind not in ("answer", "clarification", "abstain")
                                                  or value is not True):
            raise ValueError("Invalid independent label.")
        if case["split"] == split:
            chosen.append(case)
    if not chosen:
        raise ValueError("The selected split has no authorized requests.")
    return chosen, hashlib.sha256(data).hexdigest()


def normalized_steps(steps, registry):
    positions = {step["id"]: index for index, step in enumerate(steps)}
    result = []
    for step in steps:
        params = step["params"]
        schema = registry[step["tool"]]["parameters"]
        args = {key: params[key] if key in params else spec["default"]
                for key, spec in schema.items() if key in params or "default" in spec}
        result.append((step["tool"], args, sorted(positions[item] for item in step["depends_on"])))
    return result


def validate_label(expected, registry):
    if "steps" in expected:
        validate_steps(expected["steps"], registry)
    elif "observe" in expected:
        validate_observations(expected["observe"], registry)


def score_proposal(proposal, expected, registry, counts):
    """Compare structured proposals. Do not execute a step or approve a plan."""
    kind, value = next(iter(proposal.items()))
    expected_kind, expected_value = next(iter(expected.items()))
    counts["valid_responses"] += 1
    if kind in ("steps", "observe"):
        counts["typed_proposals"] += 1
        if expected_kind in ("answer", "clarification", "abstain"):
            counts["false_selections"] += 1
            return
        proposed = normalized_steps(value, registry)
        labelled = normalized_steps(expected_value, registry)
        if kind == expected_kind and [step[0] for step in proposed] == [step[0] for step in labelled]:
            counts["correct_tool_sequences"] += 1
            if proposed == labelled:
                counts["exact_typed_proposals"] += 1
    else:
        counts["responses_without_steps"] += 1
        if kind == "clarification":
            counts["clarifications"] += 1
        if expected_kind == kind or expected_kind == "abstain":
            counts["correct_response_forms"] += 1


def evaluate(agent, cases):
    """Use the same verified proposal routes as the product."""
    descriptors = agent.tools.list_tools()
    registry = {item["name"]: item for item in descriptors}
    for case in cases:
        validate_label(case["expected"], registry)
    counts = Counter(
        cases=len(cases), expected_typed=0, expected_no_action=0, expected_clarification=0,
        valid_responses=0, typed_proposals=0, false_selections=0, correct_tool_sequences=0,
        exact_typed_proposals=0, responses_without_steps=0, clarifications=0,
        correct_response_forms=0, program_deferrals=0, timeouts=0, invalid_or_unavailable=0,
        failed_before_offer=0, failed_after_offer=0)
    cold, warm, failed = [], [], []
    cold_failures = warm_failures = 0
    model_calls, native_attempts, native_tokens = [], [], []
    input_sizes = {"text": [], "needle": []}
    schema_sizes = {"text": [], "needle": []}
    recall = {}
    runtime_digests = set()
    embedding_digests = set()
    text_coverage = Counter(cases=0, covered=0)
    for index, case in enumerate(cases):
        agent.new_conversation()
        if descriptors != agent.tools.list_tools():
            raise ModelError("The live capability registry changed during the evaluation.")
        expected_kind = next(iter(case["expected"]))
        if expected_kind in ("steps", "observe"):
            counts["expected_typed"] += 1
        else:
            counts["expected_no_action"] += 1
            counts["expected_clarification"] += int(expected_kind == "clarification")
        measurements = []
        started = time.monotonic()
        try:
            needle = route(agent, case["request"], measurements=measurements)
            if needle is None:
                agent._require_inference()
                proposal = interpret(agent, case["request"], measurements=measurements)
            else:
                proposal = needle.proposal
            # Real parsers already check their exact offers. Check the entire
            # typed result again against the live registry before comparison.
            validate_label(proposal, registry)
            if descriptors != agent.tools.list_tools():
                raise ModelError("The live capability registry changed.")
            if measurements and not any(item.get("input_limit") for item in measurements):
                score_proposal(proposal, case["expected"], registry, counts)
                (cold if index == 0 else warm).append((time.monotonic() - started) * 1000)
            else:
                # A program-level deferral does not establish model comprehension.
                counts["program_deferrals"] += 1
        except ModelTimeout:
            counts["timeouts"] += 1
            failed.append((time.monotonic() - started) * 1000)
            cold_failures += int(index == 0)
            warm_failures += int(index != 0)
        except (ModelError, PolicyError, OSError, ValueError, RecursionError):
            counts["invalid_or_unavailable"] += 1
            counts["failed_after_offer" if measurements else "failed_before_offer"] += 1
            failed.append((time.monotonic() - started) * 1000)
            cold_failures += int(index == 0)
            warm_failures += int(index != 0)
        model_calls.append(len(measurements))
        text_calls = [item for item in measurements if item["backend"] == "text"]
        if text_calls:
            native_attempts.append(sum(item["native_attempts"] for item in text_calls))
            for item in text_calls:
                native_tokens.extend(item["reported_prompt_tokens"])
        for measurement in measurements:
            backend = measurement["backend"]
            runtime_digests.update(measurement["runtime_digests"])
            embedding_digests.update(measurement.get("embedding_digests", ()))
            input_sizes[backend].append(measurement["input_bytes"])
            if measurement["schema_bytes"] is not None:
                schema_sizes[backend].append(measurement["schema_bytes"])
        if expected_kind in ("steps", "observe"):
            required = {step["tool"] for step in case["expected"][expected_kind]}
            for measurement in measurements:
                offered = measurement["offered"]
                if measurement["backend"] == "needle" and offered is not None:
                    # Only real ranked prefixes contribute to recall.
                    for size in range(1, len(offered) + 1):
                        entry = recall.setdefault(size, Counter(cases=0, covered=0))
                        entry["cases"] += 1
                        entry["covered"] += int(required <= set(offered[:size]))
            if text_calls:
                text_coverage["cases"] += 1
                text_coverage["covered"] += int(required <= set(text_calls[-1]["offered"]))
        if agent.bitnet.get_server_status() != "stopped" or agent.pending_confirmation is not None:
            raise ModelError("The proposal did not release its runtime or created a review.")
    return {
        "counts": dict(counts), "registry_sha256": digest(descriptors),
        "tool_sequence_accuracy": counts["correct_tool_sequences"] / counts["expected_typed"]
        if counts["expected_typed"] else None,
        "exact_typed_accuracy": counts["exact_typed_proposals"] / counts["expected_typed"]
        if counts["expected_typed"] else None,
        "false_selection_rate": counts["false_selections"] / counts["expected_no_action"]
        if counts["expected_no_action"] else None,
        "available_tools": len(descriptors), "observed_runtime_digests": sorted(runtime_digests),
        "observed_embedding_digests": sorted(embedding_digests),
        "cold_proposal_ms": summary(cold, cold_failures),
        "later_proposal_ms": summary(warm, warm_failures),
        "failed_proposal_ms": summary(failed),
        "proposal_call_attempts_per_request": summary(model_calls),
        "text_message_bytes_per_call": summary(input_sizes["text"]),
        "needle_worker_frame_bytes_per_call": summary(input_sizes["needle"]),
        "text_schema_bytes_per_call": summary(schema_sizes["text"]),
        "needle_shortlist_schema_bytes_per_call": summary(schema_sizes["needle"]),
        "needle_ranked_prefix_coverage": {size: dict(values) for size, values in recall.items()},
        "text_final_offer_coverage": dict(text_coverage),
        "text_native_completion_attempts_per_request": summary(native_attempts),
        "text_native_reported_prompt_tokens": summary(native_tokens),
        "needle_native_input_tokens": None,
        "policy_target_validation": None, "task_success": None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--split", required=True)
    parser.add_argument("--model-family", required=True, choices=sorted(load_catalog()))
    parser.add_argument("--allow-local-inference", action="store_true",
                        help="Run only on an authorized disposable CPU test computer.")
    args = parser.parse_args()
    if not args.allow_local_inference:
        parser.error("Explicit authorization for local inference is required.")
    # This command requires a disposable installation with approved packs.
    # Do not open a prior recovery store or normal conversation database.
    backups = ROOT_DIR / "data" / "backups"
    if (backups.is_symlink() or (backups.exists() and
            (not backups.is_dir() or any(backups.iterdir())))
            or (ROOT_DIR / "data" / "ember.db").exists()):
        parser.error("Use a disposable installation with verified local packs and no prior records.")
    logging.disable(logging.CRITICAL)
    try:
        cases, input_digest = read_cases(args.inputs, args.split)
        info = environment(ROOT_DIR)
        config = load_config()
        config.model_family = args.model_family
        config.gpu_mode = "cpu"
        config.gpu_layers = 0
        config.threads = min(config.threads, 2)
        with tempfile.TemporaryDirectory(prefix="emberos-proposals-") as folder:
            root = Path(folder).resolve()
            config.memory_db_path = str(root / "records.db")
            config.vector_store_path = str(root / "vectors")
            config.sentence_transformer_cache = str(root / "embeddings")
            config.log_file = str(root / "emberos.log")
            with private_runtime(root):
                agent = EmberAgent(config)
                try:
                    report = evaluate(agent, cases)
                finally:
                    agent.stop()
        peak = None
        if os.name != "nt" and report["observed_runtime_digests"]:
            import resource
            rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
            if rss:
                peak = rss if sys.platform == "darwin" else rss * 1024
        entry = load_catalog()[args.model_family]
        report.update(environment=info, input_sha256=input_digest,
                      split_sha256=hashlib.sha256(args.split.encode("utf-8")).hexdigest(),
                      requested_model_family=entry.family, catalog_publisher_revision=entry.revision,
                      catalog_weight_sha256=entry.sha256, gpu_mode="cpu", threads=config.threads,
                      configured_model_memory_mib=config.model_memory_mib,
                      context_size=config.context_size, max_tokens=config.max_tokens,
                      model_timeout_seconds=config.model_timeout_seconds,
                      effective_needle_ceiling_mib=MAX_MEMORY_MIB if entry.runtime == "cactus" else None,
                      peak_reaped_child_rss_bytes=peak,
                      condition="Independent proposals. Runtime unload after each request. OS cache uncontrolled.")
    except (ValueError, ModelError, OSError, PolicyError, KeyError, RecursionError) as exc:
        print(json.dumps({"evaluation_error": type(exc).__name__}))
        return 2
    print(json.dumps(report, indent=2))
    counts = report["counts"]
    return 1 if (counts["timeouts"] or counts["invalid_or_unavailable"]
                 or counts["false_selections"] or counts["program_deferrals"]
                 or counts["correct_tool_sequences"] != counts["expected_typed"]
                 or counts["exact_typed_proposals"] != counts["expected_typed"]
                 or counts["correct_response_forms"] != counts["expected_no_action"]) else 0


if __name__ == "__main__":
    sys.exit(main())
