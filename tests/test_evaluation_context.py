from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "harness.py"
DEMO_DRIVER = ROOT / "examples" / "end_to_end" / "run_demo.py"
sys.path.insert(0, str(ROOT / "scripts"))

import artifact_dag_projector  # noqa: E402
import checker_dispatch  # noqa: E402
import harness_status  # noqa: E402
import ruleset  # noqa: E402
import runtime  # noqa: E402
import v2_gate_runtime  # noqa: E402
from qa import review_evidence  # noqa: E402
from runtime_state import load_runtime_state  # noqa: E402
from v2_gate_runtime import EvaluationContext, _v2_gate  # noqa: E402

VOLATILE_KEYS = {"generated_at", "recorded_at"}


def stable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items() if k not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [stable(item) for item in value]
    return value


def _script_name_from_cmd(cmd: Any) -> str:
    if isinstance(cmd, (list, tuple)):
        for arg in cmd:
            if str(arg).endswith(".py"):
                return Path(str(arg)).name
    return str(cmd)


class EvaluationContextDemoFixtureTest(unittest.TestCase):
    """Regression, parity, and isolation tests on the end-to-end demo-run fixture."""

    _tempdir: tempfile.TemporaryDirectory[str]
    demo_root: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls._tempdir = tempfile.TemporaryDirectory(prefix="eval-ctx-demo-")
        cls.demo_root = Path(cls._tempdir.name) / "demo-run"
        completed = subprocess.run(
            [sys.executable, str(DEMO_DRIVER), "--out", str(cls.demo_root), "--quiet"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"Failed to build demo-run fixture (exit={completed.returncode}):\n"
                f"{completed.stdout[-2000:]}\n{completed.stderr[-2000:]}"
            )
        # Ensure qa.check_artifact_dag is imported before _instrument patches
        # artifact_dag_projector.project_artifact_dag, so in-process dispatch
        # neither leaks a test mock into the cached module nor double-counts
        # the leaf checker's own projection call.
        checker_dispatch._load_checker_module(
            (ROOT / "scripts" / "qa" / "check_artifact_dag.py").resolve(),
            "qa.check_artifact_dag",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tempdir.cleanup()

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def _instrument(self, fn: Any) -> tuple[Any, list[str], dict[str, int]]:
        spawns: list[str] = []
        counts = {
            "project_artifact_dag": 0,
            "summarize_review": 0,
            "ruleset_fingerprint": 0,
        }

        orig_run = v2_gate_runtime.run_checker_command

        def wrapped_run(cmd: Any, *args: Any, **kwargs: Any) -> checker_dispatch.DispatchResult:
            spawns.append(_script_name_from_cmd(cmd))
            return orig_run(cmd, *args, **kwargs)

        orig_dag = artifact_dag_projector.project_artifact_dag

        def wrapped_dag(*args: Any, **kwargs: Any) -> Any:
            counts["project_artifact_dag"] += 1
            return orig_dag(*args, **kwargs)

        orig_review = review_evidence.summarize_review

        def wrapped_review(*args: Any, **kwargs: Any) -> Any:
            counts["summarize_review"] += 1
            return orig_review(*args, **kwargs)

        orig_ruleset = ruleset.ruleset_fingerprint

        def wrapped_ruleset(*args: Any, **kwargs: Any) -> Any:
            counts["ruleset_fingerprint"] += 1
            return orig_ruleset(*args, **kwargs)

        with (
            mock.patch.object(v2_gate_runtime, "run_checker_command", side_effect=wrapped_run),
            mock.patch.object(artifact_dag_projector, "project_artifact_dag", side_effect=wrapped_dag),
            mock.patch.object(review_evidence, "summarize_review", side_effect=wrapped_review),
            mock.patch.object(harness_status, "ruleset_fingerprint", side_effect=wrapped_ruleset),
        ):
            result = fn()

        return result, spawns, counts

    def test_get_state_deduplicates_leaf_checkers_and_in_process_helpers(self) -> None:
        view, spawns, counts = self._instrument(lambda: runtime.get_state(self.demo_root))
        self.assertEqual(view.exit_code, 0)
        self.assertTrue(view.payload["ok"])
        self.assertEqual(view.payload["first_blocked_gate"], "s1")

        # Each unique leaf checker executes at most once; at most 10 total dispatches.
        self.assertGreater(len(spawns), 0)
        self.assertLessEqual(len(spawns), 10, f"expected <= 10 leaf checker dispatches, got {len(spawns)}: {spawns}")
        self.assertNotIn("run_deterministic_qa.py", spawns)
        duplicates = [name for name in sorted(set(spawns)) if spawns.count(name) > 1]
        self.assertEqual(duplicates, [], f"duplicate leaf checker spawns detected: {spawns}")

        self.assertEqual(counts["project_artifact_dag"], 1)
        self.assertEqual(counts["summarize_review"], 1)
        self.assertEqual(counts["ruleset_fingerprint"], 1)

    def test_check_gate_w2_deduplicates_post_qa_leaf_checkers(self) -> None:
        view, spawns, counts = self._instrument(lambda: runtime.check_gate(self.demo_root, "W2"))
        self.assertEqual(view.exit_code, 0)
        self.assertTrue(view.payload["ok"])

        self.assertNotIn("run_deterministic_qa.py", spawns)
        duplicates = [name for name in sorted(set(spawns)) if spawns.count(name) > 1]
        self.assertEqual(duplicates, [], f"duplicate W2 leaf checker spawns detected: {spawns}")
        self.assertEqual(counts["project_artifact_dag"], 1)
        self.assertEqual(counts["summarize_review"], 1)

    def test_parity_between_runtime_api_and_cli_on_demo_run(self) -> None:
        status_cli = self._run_cli("status", "--project", str(self.demo_root), "--json")
        status_api = runtime.get_state(self.demo_root)
        self.assertEqual(status_api.exit_code, status_cli.returncode)
        self.assertEqual(stable(status_api.payload), stable(json.loads(status_cli.stdout)))

        for gate in ("m1", "w1", "w2", "s1"):
            gate_cli = self._run_cli("check", gate.upper(), "--project", str(self.demo_root))
            gate_api = runtime.check_gate(self.demo_root, gate)
            self.assertEqual(gate_api.exit_code, gate_cli.returncode, f"exit code mismatch for {gate}")
            self.assertEqual(stable(gate_api.payload), stable(json.loads(gate_cli.stdout)), f"payload mismatch for {gate}")

    def test_consecutive_get_state_calls_are_isolated_across_file_edits(self) -> None:
        contract_path = self.demo_root / "model_contract.json"
        original_bytes = contract_path.read_bytes()
        try:
            first = runtime.get_state(self.demo_root)
            self.assertEqual(first.exit_code, 0)
            self.assertTrue(first.payload["gates"]["w1"]["ok"])
            self.assertTrue(first.payload["gates"]["w2"]["ok"])

            # Modify a contract file between two consecutive get_state calls in the same process.
            contract = json.loads(original_bytes.decode("utf-8"))
            contract["run_id"] = "RUN-DRIFTED-ISOLATION-TEST"
            contract_path.write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")

            second = runtime.get_state(self.demo_root)
            self.assertEqual(second.exit_code, 0)
            self.assertNotEqual(
                second.payload["first_blocked_gate"],
                "s1",
                "modified model_contract.json must block an earlier gate on the next get_state call",
            )
            blocked_gate = second.payload["first_blocked_gate"]
            self.assertFalse(second.payload["gates"][blocked_gate]["ok"])
        finally:
            contract_path.write_bytes(original_bytes)

    def test_v2_gate_backward_compatible_without_context(self) -> None:
        manifest_path = self.demo_root / "run_manifest.json"
        state = load_runtime_state(manifest_path, project_root=self.demo_root, allow_legacy=False)
        ok, errors, warnings, evidence = _v2_gate(state, "m1")
        self.assertTrue(ok, errors)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertIn("checkers", evidence)


class EvaluationContextUnitTest(unittest.TestCase):
    """Focused unit tests for EvaluationContext immutability, bypasses, and in-memory schema checks."""

    def test_cached_checker_report_is_deep_copied(self) -> None:
        ctx = EvaluationContext()
        calls = 0

        def fake_run(*args: Any, **kwargs: Any) -> checker_dispatch.DispatchResult:
            nonlocal calls
            calls += 1
            return checker_dispatch.DispatchResult(
                returncode=0,
                stdout=json.dumps({"ok": True, "errors": [], "nested": {"flag": 1}}),
                stderr="",
                in_process=True,
            )

        with mock.patch.object(v2_gate_runtime, "run_checker_command", side_effect=fake_run):
            _, _, _, first = ctx.run_checker_raw("scripts/qa/check_units.py", ["--strict"], cwd=ROOT)
            self.assertEqual(calls, 1)
            assert isinstance(first, dict)
            first["nested"]["flag"] = 999
            first["errors"].append("mutated")

            _, _, _, second = ctx.run_checker_raw("scripts/qa/check_units.py", ["--strict"], cwd=ROOT)
            self.assertEqual(calls, 1)
            self.assertEqual(second, {"ok": True, "errors": [], "nested": {"flag": 1}})

    def test_mutating_output_checkers_are_not_memoized(self) -> None:
        ctx = EvaluationContext()
        calls = 0

        def fake_run(*args: Any, **kwargs: Any) -> checker_dispatch.DispatchResult:
            nonlocal calls
            calls += 1
            return checker_dispatch.DispatchResult(
                returncode=0,
                stdout=json.dumps({"ok": True, "call": calls}),
                stderr="",
                in_process=True,
            )

        with mock.patch.object(v2_gate_runtime, "run_checker_command", side_effect=fake_run):
            _, _, _, r1 = ctx.run_checker_raw(
                "scripts/qa/check_submission.py",
                ["--output", "/tmp/a.json"],
                cwd=ROOT,
            )
            _, _, _, r2 = ctx.run_checker_raw(
                "scripts/qa/check_submission.py",
                ["--output", "/tmp/a.json"],
                cwd=ROOT,
            )
            self.assertEqual(calls, 2)
            self.assertEqual(r1["call"], 1)
            self.assertEqual(r2["call"], 2)

            _, _, _, r3 = ctx.run_checker_raw(
                "scripts/qa/check_units.py",
                ["--strict"],
                cwd=ROOT,
                report_path=Path("/tmp/report.json"),
            )
            _, _, _, r4 = ctx.run_checker_raw(
                "scripts/qa/check_units.py",
                ["--strict"],
                cwd=ROOT,
                report_path=Path("/tmp/report.json"),
            )
            self.assertEqual(calls, 4)
            self.assertEqual(r3["call"], 3)
            self.assertEqual(r4["call"], 4)

    def test_review_schema_errors_validates_in_memory_without_tempfiles(self) -> None:
        with mock.patch.object(tempfile, "NamedTemporaryFile", side_effect=AssertionError("tempfile must not be used")):
            errors = review_evidence._schema_errors({"schema_version": "1.0"})
        self.assertTrue(errors, "incomplete review report should fail schema validation")


if __name__ == "__main__":
    unittest.main()
