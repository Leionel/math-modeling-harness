from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import _common
import freeze_results
from qa import check_consistency, validate_contracts
from validation.obligations import build_validation_report, file_ref


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@contextlib.contextmanager
def _track_read_sha256():
    """Count underlying _common._read_sha256 calls per resolved path."""

    counts: Counter[Path] = Counter()
    original = _common._read_sha256

    def counting_reader(path: Path) -> str:
        counts[path.resolve()] += 1
        return original(path)

    with mock.patch.object(_common, "_read_sha256", side_effect=counting_reader):
        yield counts


class FileDigestCacheUnitTest(unittest.TestCase):
    def test_cache_keys_by_resolved_path_and_reads_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subdir = root / "nested"
            subdir.mkdir()
            target = root / "artifact.bin"
            target.write_bytes(b"hello-digest-cache")
            alias = subdir / ".." / "artifact.bin"

            cache = _common.FileDigestCache()
            with _track_read_sha256() as counts:
                first = _common.sha256_file(target, cache=cache)
                second = _common.sha256_file(alias, cache=cache)
                third = cache.sha256(target)
                ref = file_ref(alias, root, digest_cache=cache)

            self.assertEqual(first, second)
            self.assertEqual(first, third)
            self.assertEqual(ref, {"path": "artifact.bin", "sha256": first})
            self.assertEqual(counts[target.resolve()], 1)
            self.assertEqual(len(cache), 1)
            self.assertIn(alias, cache)

    def test_invalidate_forces_fresh_read_and_uncached_calls_have_no_global_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "mutable.txt"
            target.write_text("v1", encoding="utf-8")

            cache = _common.FileDigestCache()
            digest_v1 = _common.sha256_file(target, cache=cache)
            plain_dict: dict[Path, str] = {}
            self.assertEqual(_common.sha256_file(target, cache=plain_dict), digest_v1)

            target.write_text("v2", encoding="utf-8")
            # Uncached sha256_file and file_ref always read fresh bytes.
            digest_v2 = _common.sha256_file(target)
            self.assertNotEqual(digest_v1, digest_v2)
            self.assertEqual(file_ref(target, root)["sha256"], digest_v2)

            # Invalidating the cache drops the stale digest.
            cache.invalidate(target)
            self.assertNotIn(target, cache)
            self.assertEqual(_common.sha256_file(target, cache=cache), digest_v2)


class DigestCacheWorkflowRegressionTest(unittest.TestCase):
    def _build_project(self, root: Path) -> dict[str, Path]:
        shared_artifact = root / "artifacts" / "shared_data.bin"
        shared_artifact.parent.mkdir(parents=True, exist_ok=True)
        shared_artifact.write_bytes(b"shared-artifact-payload" * 128)
        shared_sha = _common.sha256_file(shared_artifact)

        source_path = root / "results" / "raw_results.json"
        _write_json(
            source_path,
            {
                "results": [
                    {
                        "result_id": "R1",
                        "question_id": "Q1",
                        "name": "Primary Metric",
                        "value": 1.25,
                        "display_value": "1.25",
                        "unit": "score",
                        "precision": 2,
                        "statistical_definition": "mean",
                        "boundary": "all",
                        "validation_status": "passed",
                    }
                ]
            },
        )

        code_path = root / "src" / "solve.py"
        code_path.parent.mkdir(parents=True, exist_ok=True)
        code_path.write_text("print('ok')\n", encoding="utf-8")

        model_path = root / "model_contract.json"
        model_doc = {
            "schema_version": "1.0",
            "project_id": "proj-cache",
            "run_id": "run-cache",
            "status": "ready",
            "questions": [{"question_id": "Q1", "outputs": ["y"]}],
            "data_sources": [
                {"data_id": "D1", "path": "artifacts/shared_data.bin", "sha256": shared_sha},
                {"data_id": "D2", "path": "artifacts/shared_data.bin", "sha256": shared_sha},
            ],
            "assumptions": [{"assumption_id": "A1"}],
            "terminology": [{"canonical": "score"}],
            "models": [
                {
                    "model_id": "M1",
                    "question_id": "Q1",
                    "problem_type": "statistical_inference",
                    "inputs": [],
                    "outputs": ["y"],
                    "variables": [{"symbol": "x"}],
                    "constraints": [{"constraint_id": "C1"}],
                    "validation": [{"check_id": "V1"}],
                    "validation_obligations": [
                        {
                            "obligation_id": "OB1",
                            "category": "uncertainty",
                            "acceptance": {
                                "left_metric_id": "m1",
                                "operator": "<=",
                                "right": {"kind": "literal", "value": 2.0},
                                "unit": "score",
                            },
                        },
                        {
                            "obligation_id": "OB2",
                            "category": "uncertainty",
                            "acceptance": {
                                "left_metric_id": "m1",
                                "operator": "<=",
                                "right": {"kind": "literal", "value": 3.0},
                                "unit": "score",
                            },
                        },
                    ],
                }
            ],
        }
        _write_json(model_path, model_doc)
        model_ref = file_ref(model_path, root)

        measurements_path = root / "validation" / "measurements.json"
        measurements_doc = {
            "schema_version": "1.0",
            "run_id": "run-cache",
            "observations": [
                {
                    "obligation_id": "OB1",
                    "metrics": [{"metric_id": "m1", "value": 1.0, "unit": "score", "locator": "row:1"}],
                },
                {
                    "obligation_id": "OB2",
                    "metrics": [{"metric_id": "m1", "value": 1.5, "unit": "score", "locator": "row:2"}],
                },
            ],
        }
        _write_json(measurements_path, measurements_doc)
        meas_ref = file_ref(measurements_path, root)

        # Build two separate validation reports sharing the same model_contract and measurements file
        # (each covering one obligation, or both referencing the same measurements_path).
        # Note: verify_validation_report evaluates all declared obligations on each report,
        # so we create one valid report for OB1+OB2 and also test multi-report inspection
        # in dedicated tests below.
        report_path = root / "validation" / "report.json"
        report_doc = build_validation_report(model_doc, measurements_doc, model_ref, meas_ref)
        _write_json(report_path, report_doc)

        frozen_path = root / "frozen_results.json"
        freeze_argv = [
            "freeze_results.py",
            "--source", str(source_path),
            "--output", str(frozen_path),
            "--project-root", str(root),
            "--run-id", "run-cache",
            "--model-contract", str(model_path),
            "--command", "python src/solve.py",
            "--code", str(code_path),
            "--input", str(shared_artifact),
            "--input", str(shared_artifact),
            "--input", str(shared_artifact),
            "--validation", str(report_path),
            "--force",
        ]
        with mock.patch.object(sys, "argv", freeze_argv), contextlib.redirect_stdout(io.StringIO()):
            rc = freeze_results.main()
        self.assertEqual(rc, 0)

        frozen_sha = _common.sha256_file(frozen_path)
        evidence_path = root / "evidence_registry.json"
        _write_json(
            evidence_path,
            {
                "schema_version": "1.0",
                "run_id": "run-cache",
                "source_snapshots": [
                    {"kind": "frozen_results", "path": "frozen_results.json", "sha256": frozen_sha},
                    {"kind": "frozen_results", "path": "frozen_results.json", "sha256": frozen_sha},
                ],
                "evidence": [
                    {
                        "evidence_id": f"EV{i}",
                        "type": "result",
                        "verification_status": "verified",
                        "result_ids": ["R1"],
                        "artifacts": [
                            {"path": "artifacts/shared_data.bin", "sha256": shared_sha},
                            {"path": "artifacts/shared_data.bin", "sha256": shared_sha},
                        ],
                    }
                    for i in range(1, 6)
                ],
            },
        )

        derived_path = root / "derived_results.json"
        _write_json(
            derived_path,
            {
                "schema_version": "1.0",
                "run_id": "run-cache",
                "status": "frozen",
                "derived_at": "2026-12-24T00:00:00+00:00",
                "frozen_results": {"path": "frozen_results.json", "sha256": frozen_sha},
                "derived": [
                    {
                        "derived_result_id": "DR1",
                        "question_id": "q1",
                        "type": "ratio",
                        "inputs": ["R1"],
                        "formula": "R1 / 1",
                        "value": 1.25,
                        "precision": 2,
                        "display_value": "1.25",
                        "unit": "score",
                    }
                ],
            },
        )

        manifest_path = root / "run_manifest.json"
        _write_json(
            manifest_path,
            {
                "schema_version": "1.0",
                "project_id": "proj-cache",
                "run_id": "run-cache",
                "integrity_mode": "submission",
                "model_contract": model_ref,
                "artifacts": [
                    {"path": "artifacts/shared_data.bin", "sha256": shared_sha},
                    {"path": "frozen_results.json", "sha256": frozen_sha},
                ],
                "competition_profile": {"official_rules": []},
                "ai_usage": [],
                "human_checkpoints": [],
            },
        )

        plan_path = root / "paper_plan.json"
        _write_json(
            plan_path,
            {
                "schema_version": "1.0",
                "run_id": "run-cache",
                "status": "ready",
                "requirements": [{"requirement_id": "REQ1", "claim_ids": ["CL1"]}],
                "sections": [{"section_id": "S1", "claim_ids": ["CL1"]}],
                "claims": [
                    {
                        "claim_id": "CL1",
                        "question_id": "Q1",
                        "section": "S1",
                        "claim_type": "observation",
                        "result_ids": ["R1"],
                        "evidence_ids": ["EV1"],
                        "text": "Metric is 1.25.",
                    }
                ],
                "figures": [],
                "tables": [],
                "terminology": [{"canonical": "score"}],
            },
        )

        return {
            "shared": shared_artifact,
            "source": source_path,
            "code": code_path,
            "model": model_path,
            "measurements": measurements_path,
            "report": report_path,
            "frozen": frozen_path,
            "evidence": evidence_path,
            "derived": derived_path,
            "manifest": manifest_path,
            "plan": plan_path,
        }

    def test_validate_contracts_reads_each_unique_file_at_most_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fx = self._build_project(root)
            model = _common.load_structured(fx["model"])
            manifest = _common.load_structured(fx["manifest"])
            frozen = _common.load_structured(fx["frozen"])
            evidence = _common.load_structured(fx["evidence"])
            plan = _common.load_structured(fx["plan"])
            paths = {
                "model_contract": fx["model"],
                "run_manifest": fx["manifest"],
                "frozen_results": fx["frozen"],
                "evidence_registry": fx["evidence"],
                "paper_plan": fx["plan"],
            }

            with _track_read_sha256() as counts:
                errors, _ = validate_contracts._cross_references(
                    model, manifest, frozen, evidence, plan, root=root, paths=paths
                )

            self.assertEqual(errors, [])
            for key in ("shared", "model", "measurements", "report", "frozen", "source", "code"):
                self.assertEqual(
                    counts[fx[key].resolve()],
                    1,
                    f"expected {key} ({fx[key]}) to be hashed once, got {counts[fx[key].resolve()]}",
                )

    def test_check_consistency_reads_each_unique_file_at_most_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fx = self._build_project(root)
            argv = [
                "check_consistency.py",
                "--paper-plan", str(fx["plan"]),
                "--frozen-results", str(fx["frozen"]),
                "--evidence-registry", str(fx["evidence"]),
                "--derived-results", str(fx["derived"]),
                "--project-root", str(root),
            ]
            stdout = io.StringIO()
            with _track_read_sha256() as counts, mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(stdout):
                rc = check_consistency.main()

            self.assertEqual(rc, 0, stdout.getvalue())
            self.assertEqual(counts[fx["shared"].resolve()], 1)
            self.assertEqual(counts[fx["frozen"].resolve()], 1)

    def test_inspect_validation_reports_and_freeze_main_read_each_unique_file_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fx = self._build_project(root)
            model = _common.load_structured(fx["model"])

            # Create a second identical report copy to force multiple iterations of raw_paths.
            report_copy = root / "validation" / "report_copy.json"
            report_copy.write_text(fx["report"].read_text(encoding="utf-8"), encoding="utf-8")

            # Passing both reports triggers duplicate-obligation error AFTER hashing both reports
            # and verifying both against the same model_contract and measurements file.
            with _track_read_sha256() as counts, self.assertRaisesRegex(
                ValueError, "appears in more than one report"
            ):
                freeze_results.inspect_validation_reports(
                    [str(fx["report"]), str(report_copy)],
                    root,
                    model,
                    fx["model"],
                )

            self.assertEqual(counts[fx["model"].resolve()], 1)
            self.assertEqual(counts[fx["measurements"].resolve()], 1)
            self.assertEqual(counts[fx["report"].resolve()], 1)
            self.assertEqual(counts[report_copy.resolve()], 1)

            # Full freeze_results.main() with repeated --input flags reads each unique file once.
            argv = [
                "freeze_results.py",
                "--source", str(fx["source"]),
                "--output", str(fx["frozen"]),
                "--project-root", str(root),
                "--run-id", "run-cache",
                "--model-contract", str(fx["model"]),
                "--command", "python src/solve.py",
                "--code", str(fx["code"]),
                "--input", str(fx["shared"]),
                "--input", str(fx["shared"]),
                "--input", str(fx["shared"]),
                "--validation", str(fx["report"]),
                "--force",
            ]
            with _track_read_sha256() as counts, mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                rc = freeze_results.main()

            self.assertEqual(rc, 0)
            for key in ("shared", "model", "measurements", "report", "source", "code"):
                self.assertEqual(counts[fx[key].resolve()], 1)

    def test_freeze_v2_caches_inputs_and_never_caches_output_across_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fx = self._build_project(root)
            fx["manifest"].unlink()
            shared_sha = _common.sha256_file(fx["shared"])
            source_sha = _common.sha256_file(fx["source"])
            receipt_path = root / "receipts" / "full.json"
            _write_json(
                receipt_path,
                {
                    "schema_version": "2.0",
                    "receipt_id": "rcpt-1",
                    "command_id": "cmd-1",
                    "run_id": "run-cache",
                    "stage": "full",
                    "exit_code": 0,
                    "input_refs": [
                        {"path": "artifacts/shared_data.bin", "sha256": shared_sha},
                        {"path": "artifacts/shared_data.bin", "sha256": shared_sha},
                    ],
                    "output_refs": [
                        {"path": "results/raw_results.json", "sha256": source_sha},
                    ],
                    "metadata": {"integrity_mode": "research", "outcome": "passed"},
                },
            )
            run_index_path = root / "run_index.json"
            _write_json(
                run_index_path,
                {
                    "schema_version": "2.0",
                    "receipts": [{"receipt_id": "rcpt-1", "selected": True, "receipt_path": "receipts/full.json"}],
                },
            )
            output_path = root / "frozen_v2.json"
            # Pre-create output_path and bind a freeze receipt to its pre-write bytes to confirm
            # the freeze_receipt check on output is NOT cached across write_json.
            output_path.write_text('{"placeholder": true}\n', encoding="utf-8")
            pre_write_sha = _common.sha256_file(output_path)
            freeze_receipt_path = root / "receipts" / "freeze.json"
            _write_json(
                freeze_receipt_path,
                {
                    "schema_version": "2.0",
                    "receipt_id": "rcpt-freeze",
                    "run_id": "run-cache",
                    "stage": "freeze",
                    "exit_code": 0,
                    "output_refs": [{"path": "frozen_v2.json", "sha256": pre_write_sha}],
                },
            )
            argv = [
                "freeze_results.py",
                "--source", str(fx["source"]),
                "--output", str(output_path),
                "--project-root", str(root),
                "--run-id", "run-cache",
                "--model-contract", str(fx["model"]),
                "--receipt", str(receipt_path),
                "--freeze-receipt", str(freeze_receipt_path),
                "--run-index", str(run_index_path),
                "--code", str(fx["code"]),
                "--input", str(fx["shared"]),
                "--input", str(fx["shared"]),
                "--validation", str(fx["report"]),
                "--force",
            ]
            with _track_read_sha256() as counts, mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                rc = freeze_results.main()

            self.assertEqual(rc, 0)
            self.assertEqual(counts[fx["shared"].resolve()], 1)
            self.assertEqual(counts[fx["source"].resolve()], 1)
            self.assertEqual(counts[fx["model"].resolve()], 1)
            self.assertEqual(counts[fx["measurements"].resolve()], 1)
            # Post-write file has a new SHA-256 distinct from pre_write_sha.
            self.assertNotEqual(_common.sha256_file(output_path), pre_write_sha)

    def test_hash_drift_errors_remain_unchanged_in_all_three_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fx = self._build_project(root)

            # 1. Tamper with shared artifact -> validate_contracts & check_consistency must report exact errors.
            fx["shared"].write_bytes(b"tampered-artifact-bytes")

            model = _common.load_structured(fx["model"])
            manifest = _common.load_structured(fx["manifest"])
            frozen = _common.load_structured(fx["frozen"])
            evidence = _common.load_structured(fx["evidence"])
            plan = _common.load_structured(fx["plan"])
            paths = {
                "model_contract": fx["model"],
                "run_manifest": fx["manifest"],
                "frozen_results": fx["frozen"],
                "evidence_registry": fx["evidence"],
                "paper_plan": fx["plan"],
            }
            errors, _ = validate_contracts._cross_references(
                model, manifest, frozen, evidence, plan, root=root, paths=paths
            )
            self.assertIn(
                "evidence EV1.artifacts[0] sha256 does not match artifacts/shared_data.bin",
                errors,
            )

            cc_argv = [
                "check_consistency.py",
                "--paper-plan", str(fx["plan"]),
                "--frozen-results", str(fx["frozen"]),
                "--evidence-registry", str(fx["evidence"]),
                "--derived-results", str(fx["derived"]),
                "--project-root", str(root),
            ]
            stdout = io.StringIO()
            with mock.patch.object(sys, "argv", cc_argv), contextlib.redirect_stdout(stdout):
                rc = check_consistency.main()
            self.assertEqual(rc, 1)
            cc_report = json.loads(stdout.getvalue())
            self.assertFalse(cc_report["ok"])
            self.assertIn(
                "evidence EV1 artifact hash drift: artifacts/shared_data.bin",
                cc_report["errors"],
            )

            # 2. Tamper with frozen_results.json -> check_consistency must report derived_results sha256 drift.
            fx["frozen"].write_text(fx["frozen"].read_text(encoding="utf-8") + " ", encoding="utf-8")
            stdout2 = io.StringIO()
            with mock.patch.object(sys, "argv", cc_argv), contextlib.redirect_stdout(stdout2):
                rc2 = check_consistency.main()
            self.assertEqual(rc2, 1)
            cc_report2 = json.loads(stdout2.getvalue())
            self.assertIn(
                "derived_results were not computed from the supplied frozen_results file: sha256 drift",
                cc_report2["errors"],
            )

            # 3. Tamper with measurements.json -> freeze_results must fail with exact error message.
            fx["measurements"].write_text(
                fx["measurements"].read_text(encoding="utf-8") + "\n",
                encoding="utf-8",
            )
            freeze_argv = [
                "freeze_results.py",
                "--source", str(fx["source"]),
                "--output", str(root / "frozen_out.json"),
                "--project-root", str(root),
                "--run-id", "run-cache",
                "--model-contract", str(fx["model"]),
                "--command", "python src/solve.py",
                "--code", str(fx["code"]),
                "--validation", str(fx["report"]),
                "--force",
            ]
            stderr = io.StringIO()
            with mock.patch.object(sys, "argv", freeze_argv), contextlib.redirect_stderr(stderr):
                rc3 = freeze_results.main()
            self.assertEqual(rc3, 1)
            self.assertIn(
                f"validation report measurement_snapshot does not match current file: {fx['report']}",
                stderr.getvalue(),
            )


if __name__ == "__main__":
    unittest.main()
