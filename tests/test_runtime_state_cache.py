"""Regression tests for RuntimeState read caching and O(L) freeze-lineage resolution."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from collections import Counter
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import _common
import artifact_dag_projector
import harness_status
import runtime_state
import v2_gate_runtime
from qa import review_evidence
from views import question_workbench


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _write_text(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _build_v2_fixture(root: Path) -> Path:
    profile = {
        "schema_version": "2.0",
        "profile_id": "CACHE-TEST-PROFILE",
        "status": "verified",
        "official_rules": [{"id": "RULE-1"}],
        "official_submission_endpoints": [{"id": "EP-1"}],
    }
    _write_json(root / "competition_profile.json", profile)

    model_sha = _write_json(root / "model_contract.json", {"schema_version": "2.0", "run_id": "run-cache"})
    evidence_sha = _write_json(root / "evidence_registry.json", {"schema_version": "2.0", "run_id": "run-cache"})
    plan_sha = _write_json(root / "paper_plan.json", {"schema_version": "2.0", "run_id": "run-cache"})
    abstract_sha = _write_text(root / "abstract.txt", "Abstract text.\n")
    paper_sha = _write_text(root / "paper.txt", "Paper body text.\n")
    conclusion_sha = _write_text(root / "conclusion.txt", "Conclusion text.\n")
    input_sha = _write_json(root / "input.json", {"x": 1})
    raw_sha = _write_json(root / "raw_results.json", {"results": [{"id": "R1", "value": 42}]})

    results_list = [{"id": "R1", "value": 42}]
    results_sha = hashlib.sha256(
        json.dumps(results_list, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    frozen_payload = {
        "schema_version": "2.0",
        "run_id": "run-cache",
        "status": "frozen",
        "claimable": True,
        "validation_verdict": "PASS",
        "command": "receipt:REC-FULL-1",
        "results": results_list,
        "results_sha256": results_sha,
        "model_contract_snapshot": {"path": "model_contract.json", "sha256": model_sha},
        "source_snapshot": {"path": "raw_results.json", "sha256": raw_sha},
        "input_snapshot": [{"path": "input.json", "sha256": input_sha}],
        "code_snapshot": [],
        "validation_snapshot": [],
    }
    frozen_sha = _write_json(root / "frozen_results.json", frozen_payload)

    smoke_receipt = {
        "schema_version": "2.0",
        "receipt_id": "REC-SMOKE-1",
        "run_id": "run-cache",
        "stage": "smoke",
        "exit_code": 0,
        "input_refs": [{"path": "input.json", "sha256": input_sha}],
        "output_refs": [],
    }
    full_receipt = {
        "schema_version": "2.0",
        "receipt_id": "REC-FULL-1",
        "run_id": "run-cache",
        "stage": "full",
        "exit_code": 0,
        "selection": {"selected": True},
        "input_refs": [{"path": "input.json", "sha256": input_sha}],
        "output_refs": [{"path": "raw_results.json", "sha256": raw_sha, "digest_owner": "command_receipt"}],
    }
    freeze_receipt = {
        "schema_version": "2.0",
        "receipt_id": "REC-FREEZE-1",
        "run_id": "run-cache",
        "stage": "freeze",
        "exit_code": 0,
        "input_refs": [{"path": "raw_results.json", "sha256": raw_sha}],
        "output_refs": [
            {
                "artifact_id": "ART-FROZEN",
                "path": "frozen_results.json",
                "sha256": frozen_sha,
                "digest_owner": "command_receipt",
            }
        ],
    }
    _write_json(root / "receipts" / "smoke.json", smoke_receipt)
    _write_json(root / "receipts" / "full.json", full_receipt)
    _write_json(root / "receipts" / "freeze.json", freeze_receipt)

    run_index = {
        "schema_version": "2.0",
        "projection": "receipt_selection",
        "selection": {"selected_receipt_ids": ["REC-FULL-1"]},
        "receipts": [
            {"receipt_id": "REC-SMOKE-1", "receipt_path": "receipts/smoke.json", "run_id": "run-cache", "stage": "smoke", "selected": False},
            {"receipt_id": "REC-FULL-1", "receipt_path": "receipts/full.json", "run_id": "run-cache", "stage": "full", "selected": True},
            {"receipt_id": "REC-FREEZE-1", "receipt_path": "receipts/freeze.json", "run_id": "run-cache", "stage": "freeze", "selected": False},
        ],
    }
    _write_json(root / "run_index.json", run_index)

    dag = {
        "schema_version": "2.0",
        "nodes": [
            {
                "artifact_id": "ART-MODEL",
                "role": "model_contract",
                "path": "model_contract.json",
                "lifecycle": "mutable",
                "dependencies": [],
                "digest_owner": "artifact_dag",
                "digest_algorithm": "sha256",
                "sha256": model_sha,
            },
            {
                "artifact_id": "ART-EVIDENCE",
                "role": "evidence_registry",
                "path": "evidence_registry.json",
                "lifecycle": "mutable",
                "dependencies": [],
                "digest_owner": "artifact_dag",
                "digest_algorithm": "sha256",
                "sha256": evidence_sha,
            },
            {
                "artifact_id": "ART-PLAN",
                "role": "paper_plan",
                "path": "paper_plan.json",
                "lifecycle": "mutable",
                "dependencies": [],
                "digest_owner": "artifact_dag",
                "digest_algorithm": "sha256",
                "sha256": plan_sha,
            },
            {
                "artifact_id": "ART-FROZEN",
                "role": "frozen_results",
                "path": "frozen_results.json",
                "lifecycle": "frozen",
                "dependencies": [],
                "producer_receipt_id": "REC-FREEZE-1",
                "digest_owner": "command_receipt:REC-FREEZE-1",
            },
            {
                "artifact_id": "ART-ABSTRACT",
                "role": "abstract",
                "path": "abstract.txt",
                "lifecycle": "mutable",
                "dependencies": [],
                "digest_owner": "artifact_dag",
                "digest_algorithm": "sha256",
                "sha256": abstract_sha,
            },
            {
                "artifact_id": "ART-PAPER",
                "role": "paper",
                "path": "paper.txt",
                "lifecycle": "mutable",
                "dependencies": [],
                "digest_owner": "artifact_dag",
                "digest_algorithm": "sha256",
                "sha256": paper_sha,
            },
            {
                "artifact_id": "ART-CONCLUSION",
                "role": "conclusion",
                "path": "conclusion.txt",
                "lifecycle": "mutable",
                "dependencies": [],
                "digest_owner": "artifact_dag",
                "digest_algorithm": "sha256",
                "sha256": conclusion_sha,
            },
        ],
    }
    _write_json(root / "artifact_dag.json", dag)

    manifest = {
        "schema_version": "2.0",
        "project_id": "cache-test",
        "run_id": "run-cache",
        "preset": "research",
        "status": "in_progress",
        "stage": "w2",
        "competition_profile_ref": {"path": "competition_profile.json", "profile_id": "CACHE-TEST-PROFILE"},
        "roots": {
            "artifact_dag": {"path": "artifact_dag.json"},
            "run_index": {"path": "run_index.json"},
        },
        "human_checkpoints": [
            {"checkpoint_id": "CP-M1", "stage": "m1", "decision": "confirm", "actor_class": "human"},
            {"checkpoint_id": "CP-P2", "stage": "p2", "decision": "confirm", "actor_class": "human"},
            {"checkpoint_id": "CP-W1", "stage": "w1", "decision": "confirm", "actor_class": "human"},
            {"checkpoint_id": "CP-W2", "stage": "w2", "decision": "confirm", "actor_class": "human"},
        ],
    }
    manifest_path = root / "run_manifest.json"
    _write_json(manifest_path, manifest)
    return manifest_path


class RuntimeStateCacheTest(unittest.TestCase):
    def _instrument(self):
        load_counts: Counter[Path] = Counter()
        hash_counts: Counter[Path] = Counter()
        orig_load = _common.load_structured
        orig_hash = _common.sha256_file

        def tracked_load(path: Path) -> Any:
            load_counts[Path(path).resolve()] += 1
            return orig_load(path)

        def tracked_hash(path: Path) -> str:
            hash_counts[Path(path).resolve()] += 1
            return orig_hash(path)

        patches = [
            patch.object(_common, "load_structured", side_effect=tracked_load),
            patch.object(runtime_state, "load_structured", side_effect=tracked_load),
            patch.object(v2_gate_runtime, "load_structured", side_effect=tracked_load),
            patch.object(harness_status, "load_structured", side_effect=tracked_load),
            patch.object(review_evidence, "load_structured", side_effect=tracked_load),
            patch.object(_common, "sha256_file", side_effect=tracked_hash),
            patch.object(runtime_state, "sha256_file", side_effect=tracked_hash),
            patch.object(v2_gate_runtime, "sha256_file", side_effect=tracked_hash),
            patch.object(artifact_dag_projector, "sha256_file", side_effect=tracked_hash),
            patch.object(review_evidence, "sha256_file", side_effect=tracked_hash),
            patch.object(question_workbench, "sha256_file", side_effect=tracked_hash),
        ]
        return load_counts, hash_counts, patches

    def test_status_report_and_w2_gate_parse_and_hash_each_file_once(self) -> None:
        with tempfile.TemporaryDirectory(prefix="runtime-cache-io-") as tmp:
            root = Path(tmp).resolve()
            manifest_path = _build_v2_fixture(root)
            manifest = _common.load_structured(manifest_path)

            # 1) status_report() across all gates through w2/s1
            load_counts, hash_counts, patches = self._instrument()
            with patch.object(v2_gate_runtime, "_v2_run_checker", return_value=True):
                for p in patches:
                    p.start()
                try:
                    report = harness_status.status_report(manifest, root, manifest_path)
                finally:
                    for p in patches:
                        p.stop()

            self.assertTrue(report["ok"])
            self.assertEqual(load_counts[(root / "artifact_dag.json").resolve()], 1)
            self.assertEqual(load_counts[(root / "run_index.json").resolve()], 1)
            for receipt_name in ("smoke.json", "full.json", "freeze.json"):
                self.assertEqual(load_counts[(root / "receipts" / receipt_name).resolve()], 1)
            for hashed_path, count in hash_counts.items():
                self.assertEqual(count, 1, f"{hashed_path} hashed {count} times during status_report()")

            # 2) Direct _v2_gate(state, "w2")
            load_counts2, hash_counts2, patches2 = self._instrument()
            state = runtime_state.load_runtime_state(manifest_path, project_root=root, allow_legacy=False)
            with patch.object(v2_gate_runtime, "_v2_run_checker", return_value=True):
                for p in patches2:
                    p.start()
                try:
                    v2_gate_runtime._v2_gate(state, "w2")
                finally:
                    for p in patches2:
                        p.stop()

            self.assertEqual(load_counts2[(root / "artifact_dag.json").resolve()], 1)
            self.assertLessEqual(load_counts2[(root / "run_index.json").resolve()], 1)
            for receipt_name in ("smoke.json", "full.json", "freeze.json"):
                self.assertLessEqual(load_counts2[(root / "receipts" / receipt_name).resolve()], 1)
            for hashed_path, count in hash_counts2.items():
                self.assertEqual(count, 1, f"{hashed_path} hashed {count} times during _v2_gate('w2')")

    def test_runtime_state_frozen_repr_compare_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="runtime-cache-iso-") as tmp:
            root = Path(tmp).resolve()
            manifest_path = _build_v2_fixture(root)
            state_a = runtime_state.load_runtime_state(manifest_path, project_root=root, allow_legacy=False)
            state_b = runtime_state.load_runtime_state(manifest_path, project_root=root, allow_legacy=False)

            with self.assertRaises(FrozenInstanceError):
                state_a.legacy = True  # type: ignore[misc]

            # Populate cache only on state_a
            _ = v2_gate_runtime._v2_dag_nodes(state_a)
            _ = state_a.sha256_cached(root / "paper.txt")

            self.assertNotIn("_cache", repr(state_a))
            self.assertEqual(state_a, state_b)

            # Mutate paper.txt on disk: state_a returns cached digest, fresh state_b reads new digest
            new_sha = _write_text(root / "paper.txt", "Updated paper text.\n")
            self.assertNotEqual(state_a.sha256_cached(root / "paper.txt"), new_sha)
            self.assertEqual(state_b.sha256_cached(root / "paper.txt"), new_sha)

            # clear_cache() on state_a invalidates its cache and picks up the disk update
            state_a.clear_cache()
            self.assertEqual(state_a.sha256_cached(root / "paper.txt"), new_sha)

    def test_callers_cannot_mutate_cached_structures(self) -> None:
        with tempfile.TemporaryDirectory(prefix="runtime-cache-mut-") as tmp:
            root = Path(tmp).resolve()
            manifest_path = _build_v2_fixture(root)
            state = runtime_state.load_runtime_state(manifest_path, project_root=root, allow_legacy=False)

            nodes = v2_gate_runtime._v2_dag_nodes(state)
            nodes[0]["role"] = "tampered"
            nodes.clear()
            self.assertEqual(len(v2_gate_runtime._v2_dag_nodes(state)), 7)
            self.assertEqual(v2_gate_runtime._v2_dag_nodes(state)[0]["role"], "model_contract")

            index, receipts, errors = v2_gate_runtime._v2_receipt_projection(state)
            assert index is not None
            index["schema_version"] = "tampered"
            receipts["REC-FULL-1"]["stage"] = "tampered"
            receipts.clear()
            errors.append("tampered")
            index2, receipts2, errors2 = v2_gate_runtime._v2_receipt_projection(state)
            assert index2 is not None
            self.assertEqual(index2["schema_version"], "2.0")
            self.assertEqual(receipts2["REC-FULL-1"]["stage"], "full")
            self.assertEqual(errors2, [])

            dag = state.load_structured_cached(root / "artifact_dag.json")
            proj, perrs, pevents = state.project_dag_cached(dag)
            proj["nodes"][0]["freshness"] = "tampered"
            perrs.append("tampered")
            pevents.append({"artifact_id": "tampered"})
            proj2, perrs2, pevents2 = state.project_dag_cached(dag)
            self.assertEqual(proj2["nodes"][0]["freshness"], "current")
            self.assertEqual(perrs2, [])
            self.assertEqual(pevents2, [])

    def test_cached_read_errors_are_reused_across_views(self) -> None:
        with tempfile.TemporaryDirectory(prefix="runtime-cache-err-") as tmp:
            root = Path(tmp).resolve()
            manifest_path = _build_v2_fixture(root)
            (root / "receipts" / "smoke.json").write_text("{invalid json", encoding="utf-8")
            (root / "artifact_dag.json").write_text("{invalid json", encoding="utf-8")
            state = runtime_state.load_runtime_state(manifest_path, project_root=root, allow_legacy=False)

            load_counts, _, patches = self._instrument()
            for p in patches:
                p.start()
            try:
                rv = harness_status._receipt_view(state)
                _, _, proj_errors = v2_gate_runtime._v2_receipt_projection(state)
                dv = harness_status._dag_view(state)
                dag_nodes = v2_gate_runtime._v2_dag_nodes(state)
            finally:
                for p in patches:
                    p.stop()

            self.assertEqual(load_counts[(root / "receipts" / "smoke.json").resolve()], 1)
            self.assertEqual(load_counts[(root / "artifact_dag.json").resolve()], 1)
            self.assertTrue(any("cannot read receipt REC-SMOKE-1" in e for e in rv["errors"]))
            self.assertTrue(any("cannot read receipt REC-SMOKE-1" in e for e in proj_errors))
            self.assertTrue(any("cannot read artifact DAG" in e for e in dv["errors"]))
            self.assertEqual(dag_nodes, [])

    def test_require_dag_digests_resolves_20_hop_freeze_chain_with_parity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="runtime-freeze-chain-") as tmp:
            root = Path(tmp).resolve()
            manifest_path = _build_v2_fixture(root)

            # Build 50 receipts: 21-node (20-hop) successful freeze chain + 29 auxiliary/failed receipts
            frozen_path = root / "frozen_results.json"
            final_sha = _write_json(frozen_path, {"status": "frozen", "generation": 21})
            stale_sha = _sha256_bytes(b"older-generation")

            receipt_rows: list[dict[str, Any]] = []
            successful_freezes: list[dict[str, Any]] = []

            # 20-hop freeze chain: REC-FREEZE-00 -> REC-FREEZE-01 -> ... -> REC-FREEZE-20
            for gen in range(21):
                rid = f"REC-FREEZE-{gen:02d}"
                rpath = f"receipts/{rid}.json"
                rec: dict[str, Any] = {
                    "schema_version": "2.0",
                    "receipt_id": rid,
                    "run_id": "run-cache",
                    "stage": "freeze",
                    "exit_code": 0,
                    "generation": gen + 1,
                    "input_refs": [],
                    "output_refs": [
                        {
                            "artifact_id": "ART-FROZEN",
                            "path": "frozen_results.json",
                            "sha256": final_sha if gen == 20 else stale_sha,
                            "digest_owner": "command_receipt",
                        }
                    ],
                }
                if gen > 0:
                    prev_id = f"REC-FREEZE-{gen - 1:02d}"
                    # Alternate between top-level and metadata-nested supersedes_receipt_id
                    if gen % 2 == 1:
                        rec["supersedes_receipt_id"] = prev_id
                    else:
                        rec["metadata"] = {"supersedes_receipt_id": prev_id}
                _write_json(root / rpath, rec)
                successful_freezes.append(rec)
                receipt_rows.append(
                    {"receipt_id": rid, "receipt_path": rpath, "run_id": "run-cache", "stage": "freeze", "selected": False}
                )

            # Add a failed freeze receipt that attempts to supersede REC-FREEZE-20 (must be ignored)
            failed_rec = {
                "schema_version": "2.0",
                "receipt_id": "REC-FREEZE-FAILED",
                "run_id": "run-cache",
                "stage": "freeze",
                "exit_code": 1,
                "generation": 22,
                "supersedes_receipt_id": "REC-FREEZE-20",
                "input_refs": [],
                "output_refs": [],
            }
            _write_json(root / "receipts" / "REC-FREEZE-FAILED.json", failed_rec)
            receipt_rows.append(
                {
                    "receipt_id": "REC-FREEZE-FAILED",
                    "receipt_path": "receipts/REC-FREEZE-FAILED.json",
                    "run_id": "run-cache",
                    "stage": "freeze",
                    "selected": False,
                }
            )

            # Add 28 more non-freeze receipts to reach 50 receipts total
            for idx in range(28):
                rid = f"REC-AUX-{idx:02d}"
                rpath = f"receipts/{rid}.json"
                rec = {
                    "schema_version": "2.0",
                    "receipt_id": rid,
                    "run_id": "run-cache",
                    "stage": "smoke",
                    "exit_code": 0,
                    "input_refs": [],
                    "output_refs": [],
                }
                _write_json(root / rpath, rec)
                receipt_rows.append(
                    {"receipt_id": rid, "receipt_path": rpath, "run_id": "run-cache", "stage": "smoke", "selected": False}
                )

            self.assertEqual(len(receipt_rows), 50)
            _write_json(
                root / "run_index.json",
                {
                    "schema_version": "2.0",
                    "projection": "receipt_selection",
                    "selection": {"selected_receipt_ids": []},
                    "receipts": receipt_rows,
                },
            )
            _write_json(
                root / "artifact_dag.json",
                {
                    "schema_version": "2.0",
                    "nodes": [
                        {
                            "artifact_id": "ART-FROZEN",
                            "role": "frozen_results",
                            "path": "frozen_results.json",
                            "lifecycle": "frozen",
                            "dependencies": [],
                            "producer_receipt_id": "REC-FREEZE-00",
                            "digest_owner": "command_receipt:REC-FREEZE-00",
                        }
                    ],
                },
            )

            # Verify parity with _v2_resolve_active_freeze_lineage
            lineage_errors: list[str] = []
            active = v2_gate_runtime._v2_resolve_active_freeze_lineage(successful_freezes, "run-cache", lineage_errors)
            self.assertEqual(lineage_errors, [])
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["receipt_id"], "REC-FREEZE-20")

            # Verify _v2_require_dag_digests resolves REC-FREEZE-00 -> REC-FREEZE-20 and accepts final_sha
            state = runtime_state.load_runtime_state(manifest_path, project_root=root, allow_legacy=False)
            digest_errors: list[str] = []
            v2_gate_runtime._v2_require_dag_digests(state, ("frozen_results",), digest_errors)
            self.assertEqual(digest_errors, [])

            # If frozen_results.json has the older generation's bytes, drift must be caught against REC-FREEZE-20
            frozen_path.write_bytes(b"older-generation")
            state.clear_cache()
            drift_errors: list[str] = []
            v2_gate_runtime._v2_require_dag_digests(state, ("frozen_results",), drift_errors)
            self.assertTrue(any("SHA-256 drift" in e for e in drift_errors), drift_errors)


if __name__ == "__main__":
    unittest.main()
