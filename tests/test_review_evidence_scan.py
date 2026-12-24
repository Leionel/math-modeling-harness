"""Regression tests for single-pass review scanning, in-memory schema
validation, and shared DAG/bundle/status metadata.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "wp2_runtime"
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import harness_status  # noqa: E402
import qa.review_evidence as review_evidence  # noqa: E402
import qa.validate_contracts as validate_contracts  # noqa: E402
import v2_gate_runtime  # noqa: E402
from qa.run_review import register_review_report  # noqa: E402
from runtime_state import load_runtime_state  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class ReviewEvidenceScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="review-scan-")
        self.project = Path(self.temp.name)
        shutil.copy2(FIXTURE / "competition_profile.json", self.project / "competition_profile.json")
        shutil.copy2(FIXTURE / "rules.txt", self.project / "rules.txt")
        (self.project / "model.json").write_text("{}\n", encoding="utf-8")
        (self.project / "paper.txt").write_text("draft v1\n", encoding="utf-8")
        (self.project / "abstract.txt").write_text("abstract v1\n", encoding="utf-8")
        (self.project / "conclusion.txt").write_text("conclusion v1\n", encoding="utf-8")
        (self.project / "frozen.json").write_text('{"results": []}\n', encoding="utf-8")
        (self.project / "evidence.json").write_text('{"evidence": []}\n', encoding="utf-8")
        self.report_counter = 0
        self._write_manifest(preset="research", run_id="demo-run")
        write_json(self.project / "run_index.json", {
            "schema_version": "2.0", "projection": "receipt_selection", "run_id_scope": "demo-run",
            "receipts": [], "selection": {"policy_ref": {}, "selected_receipt_ids": []},
        })
        artifact_rows = [
            ("MODEL-1", "model_contract", "model.json"),
            ("PAPER-1", "paper", "paper.txt"),
            ("ABSTRACT-1", "abstract", "abstract.txt"),
            ("CONCLUSION-1", "conclusion", "conclusion.txt"),
            ("FROZEN-1", "frozen_results", "frozen.json"),
            ("EVIDENCE-1", "evidence_registry", "evidence.json"),
        ]
        write_json(self.project / "artifact_dag.json", {
            "schema_version": "2.0", "run_id": "demo-run", "projection": "artifact_identity_dependency",
            "nodes": [{
                "artifact_id": artifact_id, "role": role, "path": path,
                "producer_id": "test", "dependencies": [], "lifecycle": "immutable",
                "freshness": "current", "digest_owner": "artifact_dag",
                "digest_algorithm": "sha256", "sha256": sha256(self.project / path),
                "version": "1", "created_at": "2026-08-20T00:00:00Z",
            } for artifact_id, role, path in artifact_rows],
        })

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write_manifest(self, *, preset: str = "research", run_id: str = "demo-run") -> None:
        write_json(self.project / "run_manifest.json", {
            "schema_version": "2.0", "project_id": "scan-project", "run_id": run_id, "status": "active",
            "stage": "writing", "preset": preset, "profile_overrides": {},
            "competition_profile_ref": {"path": "competition_profile.json", "profile_id": "wp2-fixture"},
            "roots": {
                "model_contract": {"path": "model.json"}, "run_index": {"path": "run_index.json"},
                "artifact_dag": {"path": "artifact_dag.json"},
                "paper": {"path": "paper.txt"}, "abstract": {"path": "abstract.txt"},
                "conclusion": {"path": "conclusion.txt"},
                "frozen_results": {"path": "frozen.json"},
                "evidence_registry": {"path": "evidence.json"},
            },
            "control": {"selection_policy": {"owner": "run_manifest.control", "rule": "exactly one", "version": "2.0"}},
            "safety": {}, "ai_usage": [], "human_checkpoints": [],
        })

    def _make_bundle(self) -> Path:
        bundle_dir = self.project / "reports" / "review" / "bundle" / "demo-run-test"
        bundle_dir.mkdir(parents=True, exist_ok=True)
        member = bundle_dir / "model_contract.json"
        member.write_text("{}\n", encoding="utf-8")
        manifest = bundle_dir / "bundle_manifest.json"
        write_json(manifest, {
            "schema_version": "1.0", "run_id": "demo-run", "created_at": "2026-08-20T00:00:00Z",
            "perspectives": ["semantic_critic"],
            "files": [{
                "role": "model_contract", "artifact_id": "MODEL-1",
                "source_path": "model.json", "path": member.name, "sha256": sha256(member),
            }],
        })
        return manifest

    def _make_report(
        self,
        perspective: str = "semantic_critic",
        *,
        run_id: str = "demo-run",
        reviewed_at: str | None = None,
        review_mode: str = "self_critic",
        independence_level: str = "L0_same_context",
        degraded: bool = True,
        bundle_manifest: Path | None = None,
        superseded_by: str | None = None,
    ) -> dict:
        self.report_counter += 1
        reviewed_at = reviewed_at or (
            datetime(2026, 8, 20, tzinfo=timezone.utc) + timedelta(minutes=self.report_counter)
        ).isoformat()
        role_rows = (
            [("MODEL-1", "model_contract", "model.json"), ("FROZEN-1", "frozen_results", "frozen.json"),
             ("EVIDENCE-1", "evidence_registry", "evidence.json"), ("PAPER-1", "paper", "paper.txt"),
             ("ABSTRACT-1", "abstract", "abstract.txt"), ("CONCLUSION-1", "conclusion", "conclusion.txt")]
            if perspective == "semantic_critic"
            else [("PAPER-1", "paper", "paper.txt"), ("ABSTRACT-1", "abstract", "abstract.txt"),
                  ("CONCLUSION-1", "conclusion", "conclusion.txt")]
        )
        report: dict = {
            "schema_version": "1.0",
            "report_id": f"REV-{perspective}-{self.report_counter:03d}",
            "run_id": run_id,
            "project_id": "scan-project",
            "perspective": perspective,
            "review_mode": review_mode,
            "independence_level": independence_level,
            "degraded_independence": degraded,
            "reviewed_at": reviewed_at,
            "reviewed_artifacts": [
                {"artifact_id": aid, "role": role, "path": path, "sha256": sha256(self.project / path)}
                for aid, role, path in role_rows
            ],
            "rubric_ref": f"references/review/{perspective}.md",
            "findings": [],
            "verdict": "pass",
            "superseded_by": superseded_by,
        }
        if bundle_manifest is not None:
            report["bundle_ref"] = {
                "path": bundle_manifest.relative_to(self.project).as_posix(),
                "sha256": sha256(bundle_manifest),
            }
        return report

    def _write_report(
        self,
        perspective: str = "semantic_critic",
        *,
        name: str | None = None,
        run_id: str = "demo-run",
        reviewed_at: str | None = None,
        review_mode: str = "self_critic",
        independence_level: str = "L0_same_context",
        degraded: bool = True,
        bundle_manifest: Path | None = None,
        superseded_by: str | None = None,
        register: bool = True,
    ) -> Path:
        report = self._make_report(
            perspective,
            run_id=run_id,
            reviewed_at=reviewed_at,
            review_mode=review_mode,
            independence_level=independence_level,
            degraded=degraded,
            bundle_manifest=bundle_manifest,
            superseded_by=superseded_by,
        )
        ts = f"20260820T01{self.report_counter:04d}000000Z"
        path = self.project / "reports" / "review" / (name or f"{perspective}-{run_id}-{ts}.json")
        if independence_level in {"L1_fresh_context", "L2_independent_model"} and bundle_manifest is not None:
            receipt_id = f"REC-scan-{self.report_counter}"
            receipt_path = self.project / "receipts" / f"review-{self.report_counter}.json"
            report["execution_receipt_ref"] = {
                "receipt_id": receipt_id,
                "path": receipt_path.relative_to(self.project).as_posix(),
            }
            write_json(path, report)
            write_json(receipt_path, {
                "schema_version": "2.0", "receipt_id": receipt_id, "command_id": f"CMD-{self.report_counter}",
                "run_id": run_id, "stage": "review", "argv": ["test-reviewer"], "cwd": str(bundle_manifest.parent),
                "exit_code": 0, "started_at": report["reviewed_at"], "finished_at": report["reviewed_at"], "duration_s": 0.01,
                "stdout_path": "", "stderr_path": "",
                "input_refs": [{"path": bundle_manifest.relative_to(self.project).as_posix(), "artifact_id": "ART-IN",
                                "critical": True, "sha256": sha256(bundle_manifest), "digest_owner": "command_receipt"}],
                "output_refs": [{"path": path.relative_to(self.project).as_posix(), "artifact_id": "ART-OUT",
                                 "critical": True, "sha256": sha256(path), "digest_owner": "command_receipt"}],
                "selection": {"selected": False},
                "metadata": {"integrity_mode": "submission", "io_hashes_bound": True, "outcome": "success",
                             "note": f"review:{perspective}:{review_mode}:{independence_level}"},
            })
        else:
            write_json(path, report)
        if register:
            register_review_report(self.project, report, path)
        return path

    def test_schema_errors_validates_in_memory_with_cached_schema_and_zero_temp_files(self) -> None:
        report = self._make_report()
        validate_contracts._SCHEMA_CACHE.clear()
        orig_load = validate_contracts.load_structured
        schema_loads: list[Path] = []

        def tracking_load(path: Path):
            schema_loads.append(Path(path).resolve())
            return orig_load(path)

        with (
            patch.object(validate_contracts, "load_structured", side_effect=tracking_load),
            patch.object(tempfile, "NamedTemporaryFile", side_effect=AssertionError("temp file must not be created")),
        ):
            self.assertEqual(review_evidence._schema_errors(report), [])
            self.assertEqual(review_evidence._schema_errors(report), [])
            self.assertEqual(review_evidence._schema_errors(report), [])

        self.assertEqual(schema_loads, [review_evidence.REVIEW_SCHEMA_PATH.resolve()])

    def test_evaluate_w2_skips_foreign_canonical_reports_and_deterministic_qa_logs(self) -> None:
        self._write_report("semantic_critic", run_id="demo-run")
        self._write_report("judge_lens", run_id="demo-run")

        foreign_ts = self._write_report("semantic_critic", run_id="old-run-001", register=False)
        foreign_t = self._write_report(
            "judge_lens",
            name="judge_lens-old-run-002-t99.json",
            run_id="old-run-002",
            register=False,
        )
        qa_log = self.project / "reports" / "review" / "deterministic_qa-20260820T000000Z.json"
        write_json(qa_log, {"ok": True, "errors": []})

        loaded_paths: list[Path] = []
        orig_load = review_evidence.load_structured
        scandir_calls = 0
        orig_scandir = os.scandir

        def tracking_load(path: Path):
            loaded_paths.append(Path(path).resolve())
            return orig_load(path)

        def tracking_scandir(path):
            nonlocal scandir_calls
            if Path(path).resolve() == (self.project / "reports" / "review").resolve():
                scandir_calls += 1
            return orig_scandir(path)

        with (
            patch.object(review_evidence, "load_structured", side_effect=tracking_load),
            patch.object(os, "scandir", side_effect=tracking_scandir),
            patch.object(tempfile, "NamedTemporaryFile", side_effect=AssertionError("temp file must not be created")),
        ):
            _, errors = review_evidence.evaluate_w2_review(self.project, "research", run_id="demo-run")

        self.assertFalse(errors, errors)
        self.assertEqual(scandir_calls, 1)
        self.assertNotIn(foreign_ts.resolve(), loaded_paths)
        self.assertNotIn(foreign_t.resolve(), loaded_paths)
        self.assertNotIn(qa_log.resolve(), loaded_paths)
        dag_loads = [p for p in loaded_paths if p.name == "artifact_dag.json"]
        self.assertEqual(len(dag_loads), 1)

    def test_non_canonical_perspective_and_dag_registered_custom_paths_are_inspected(self) -> None:
        self._write_report(
            "semantic_critic",
            name="semantic_critic-manual.json",
            run_id="demo-run",
            register=True,
        )
        self._write_report(
            "judge_lens",
            name="custom_registered_judge.json",
            run_id="demo-run",
            register=True,
        )
        summary, errors = review_evidence.evaluate_w2_review(self.project, "research", run_id="demo-run")
        self.assertFalse(errors, errors)
        self.assertEqual(
            summary["perspectives"]["semantic_critic"]["report_path"],
            "reports/review/semantic_critic-manual.json",
        )
        self.assertEqual(
            summary["perspectives"]["judge_lens"]["report_path"],
            "reports/review/custom_registered_judge.json",
        )

    def test_bundle_manifest_is_hashed_and_parsed_once_per_perspective(self) -> None:
        self._write_manifest(preset="submission", run_id="demo-run")
        bundle = self._make_bundle()
        self._write_report(
            "semantic_critic",
            run_id="demo-run",
            review_mode="fresh_context",
            independence_level="L1_fresh_context",
            degraded=False,
            bundle_manifest=bundle,
        )
        self._write_report("judge_lens", run_id="demo-run")

        orig_load = review_evidence.load_structured
        orig_sha = review_evidence.sha256_file
        bundle_loads = 0
        bundle_hashes = 0

        def tracking_load(path: Path):
            nonlocal bundle_loads
            if Path(path).resolve() == bundle.resolve():
                bundle_loads += 1
            return orig_load(path)

        def tracking_sha(path: Path):
            nonlocal bundle_hashes
            if Path(path).resolve() == bundle.resolve():
                bundle_hashes += 1
            return orig_sha(path)

        with (
            patch.object(review_evidence, "load_structured", side_effect=tracking_load),
            patch.object(review_evidence, "sha256_file", side_effect=tracking_sha),
        ):
            _, errors = review_evidence.evaluate_w2_review(self.project, "submission", run_id="demo-run")

        self.assertFalse(errors, errors)
        self.assertEqual(bundle_loads, 1)
        self.assertEqual(bundle_hashes, 1)

    def test_v2_status_scans_review_directory_at_most_once_across_review_view_and_w2_gate(self) -> None:
        self._write_report("semantic_critic", run_id="demo-run")
        self._write_report("judge_lens", run_id="demo-run")
        state = load_runtime_state(self.project / "run_manifest.json", project_root=self.project)

        orig_scan = review_evidence._scan_review_evidence
        scan_calls = 0

        def tracking_scan(*args, **kwargs):
            nonlocal scan_calls
            scan_calls += 1
            return orig_scan(*args, **kwargs)

        def fake_gate(gate_state, gate, *, review_evaluation=None):
            if gate != "w2":
                return True, [], [], {}
            errors: list[str] = []
            evidence: dict = {}
            # Invoke the real W2 review-consumption path with the shared evaluation.
            if review_evaluation is not None:
                review_summary, review_errors = review_evaluation
            else:
                review_summary, review_errors = review_evidence.evaluate_w2_review(
                    gate_state.root, gate_state.preset, run_id=gate_state.run_id,
                )
            errors.extend(review_errors)
            evidence["review"] = review_summary
            return not errors, errors, [], evidence

        with (
            patch.object(review_evidence, "_scan_review_evidence", side_effect=tracking_scan),
            patch.object(harness_status, "_v2_gate", side_effect=fake_gate),
        ):
            payload = harness_status._v2_status(state)

        self.assertEqual(scan_calls, 1)
        self.assertEqual(payload["gates"]["w2"]["status"], "pass")
        self.assertTrue(payload["review"]["perspectives"]["semantic_critic"]["executed"])

        # Also verify v2_gate_runtime._v2_gate_w2 directly reuses review_evaluation without rescanning.
        scan_calls = 0
        shared_eval = review_evidence.evaluate_w2_review(self.project, "research", run_id="demo-run")
        with patch.object(review_evidence, "_scan_review_evidence", side_effect=tracking_scan):
            errors: list[str] = []
            evidence: dict = {}
            with (
                patch.object(v2_gate_runtime, "_v2_dispatch_contracts"),
                patch.object(v2_gate_runtime, "_v2_run_safety_checker"),
                patch.object(v2_gate_runtime, "_v2_checkpoint_required"),
                patch.object(v2_gate_runtime, "_v2_run_checker"),
            ):
                v2_gate_runtime._v2_gate_w2(
                    state, state.capabilities, errors, evidence, review_evaluation=shared_eval,
                )
        self.assertEqual(scan_calls, 0)
        self.assertIn("review", evidence)

    def test_benchmark_300_historical_files_meets_latency_and_io_bounds(self) -> None:
        base_dt = datetime(2026, 8, 1, tzinfo=timezone.utc)
        review_dir = self.project / "reports" / "review"
        review_dir.mkdir(parents=True, exist_ok=True)
        for i in range(300):
            dt = base_dt + timedelta(minutes=i)
            ts = dt.strftime("%Y%m%dT%H%M%S000000Z")
            if i % 5 == 0:
                write_json(review_dir / f"deterministic_qa-{ts}.json", {"ok": True, "errors": []})
            else:
                persp = "semantic_critic" if i % 2 == 0 else "judge_lens"
                rid = f"old-run-{i // 10:03d}"
                rep = self._make_report(persp, run_id=rid, reviewed_at=dt.isoformat())
                write_json(review_dir / f"{persp}-{rid}-{ts}.json", rep)

        self._write_report("semantic_critic", run_id="demo-run")
        self._write_report("judge_lens", run_id="demo-run")

        # Warmup schema cache
        _, errors = review_evidence.evaluate_w2_review(self.project, "research", run_id="demo-run")
        self.assertFalse(errors, errors)

        runs = 10
        t0 = time.perf_counter()
        with patch.object(tempfile, "NamedTemporaryFile", side_effect=AssertionError("temp file must not be created")):
            for _ in range(runs):
                _, errors = review_evidence.evaluate_w2_review(self.project, "research", run_id="demo-run")
                self.assertFalse(errors, errors)
        avg_ms = (time.perf_counter() - t0) * 1000 / runs
        self.assertLess(avg_ms, 30.0, f"evaluate_w2_review took {avg_ms:.2f}ms at N=300 (expected <= 30ms)")


if __name__ == "__main__":
    unittest.main()
