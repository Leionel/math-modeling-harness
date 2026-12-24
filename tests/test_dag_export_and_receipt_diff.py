"""Tests for CLI artifact DAG export, single-project receipt diff, and dashboard snapshot enrichment."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "harness.py"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "dashboard"))

import artifact_dag_export
import run_diff
import server as console


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _write_dag_project(project: Path) -> None:
    (project / "contracts").mkdir(parents=True, exist_ok=True)
    (project / "data").mkdir(parents=True, exist_ok=True)
    (project / "outputs").mkdir(parents=True, exist_ok=True)
    (project / "paper").mkdir(parents=True, exist_ok=True)

    comp = project / "competition_profile.json"
    comp.write_text('{"competition":"cumcm"}\n', encoding="utf-8")
    raw = project / "data" / "raw_dataset.csv"
    raw.write_text("x,y\n1,2\n", encoding="utf-8")
    mc = project / "contracts" / "model_contract.yaml"
    mc.write_text("model: baseline\n", encoding="utf-8")
    metrics = project / "outputs" / "solve_metrics.json"
    metrics.write_text('{"rmse": 0.42}\n', encoding="utf-8")
    # paper_draft intentionally absent -> not_run

    dag = {
        "schema_version": "2.0",
        "run_id": "run-dag-test",
        "nodes": [
            {
                "artifact_id": "competition_profile",
                "role": "competition_profile",
                "path": "competition_profile.json",
                "producer_id": "harness.init",
                "dependencies": [],
                "lifecycle": "mutable",
                "freshness": "current",
                "digest_owner": "artifact_dag",
                "sha256": _sha256_bytes(comp.read_bytes()),
            },
            {
                "artifact_id": "raw_dataset",
                "role": "input_data",
                "path": "data/raw_dataset.csv",
                "producer_id": "manual",
                "dependencies": [],
                "lifecycle": "mutable",
                "freshness": "current",
                "digest_owner": "artifact_dag",
                "sha256": _sha256_bytes(raw.read_bytes()),
            },
            {
                "artifact_id": "model_contract",
                "role": "model_contract",
                "path": "contracts/model_contract.yaml",
                "producer_id": "harness.compile",
                "producer_receipt_id": "rec-001",
                "dependencies": [
                    {"artifact_id": "competition_profile", "relation": "consumes"},
                    {"artifact_id": "raw_dataset", "relation": "consumes"},
                ],
                "lifecycle": "mutable",
                "freshness": "current",
                "digest_owner": "artifact_dag",
                # Intentionally mismatched digest -> stale!
                "sha256": "0" * 64,
            },
            {
                "artifact_id": "solve_metrics",
                "role": "results",
                "path": "outputs/solve_metrics.json",
                "producer_id": "harness.execute",
                "producer_receipt_id": "rec-002",
                "dependencies": [{"artifact_id": "model_contract", "relation": "consumes"}],
                "lifecycle": "mutable",
                "freshness": "current",
                "digest_owner": "artifact_dag",
                "sha256": _sha256_bytes(metrics.read_bytes()),
            },
            {
                "artifact_id": "paper_draft",
                "role": "paper",
                "path": "paper/paper_draft.tex",
                "producer_id": "writer",
                "dependencies": [{"artifact_id": "model_contract", "relation": "consumes"}],
                "lifecycle": "mutable",
                "freshness": "not_run",
                "digest_owner": "artifact_dag",
            },
            {
                "artifact_id": "unrelated_note",
                "role": "notes",
                "path": "competition_profile.json",
                "producer_id": "manual",
                "dependencies": [],
                "lifecycle": "mutable",
                "freshness": "current",
                "digest_owner": "artifact_dag",
            },
        ],
    }
    (project / "artifact_dag.json").write_text(json.dumps(dag, indent=2), encoding="utf-8")


def _write_receipts_project(project: Path) -> None:
    (project / "receipts").mkdir(parents=True, exist_ok=True)
    digest_in = "a" * 64
    digest_out_a = "1" * 64
    digest_out_b = "2" * 64
    digest_extra_b = "3" * 64
    rec_a = {
        "schema_version": "2.0",
        "receipt_id": "rec-alpha",
        "command_id": "cmd-1",
        "run_id": "run-1",
        "stage": "smoke",
        "argv": ["python", "solve.py", "--lr", "0.01"],
        "cwd": str(project),
        "exit_code": 0,
        "started_at": "2026-12-24T10:00:00Z",
        "finished_at": "2026-12-24T10:00:05Z",
        "duration_s": 5.0,
        "seed": 42,
        "stdout_path": "receipts/rec-alpha.stdout.txt",
        "stderr_path": "receipts/rec-alpha.stderr.txt",
        "stdout_sha256": "4" * 64,
        "stderr_sha256": "5" * 64,
        "input_refs": [
            {"artifact_id": "raw_dataset", "path": "data/raw.csv", "sha256": digest_in},
        ],
        "output_refs": [
            {"artifact_id": "solve_metrics", "path": "outputs/metrics.json", "sha256": digest_out_a},
        ],
    }
    rec_b = {
        "schema_version": "2.0",
        "receipt_id": "rec-beta",
        "command_id": "cmd-2",
        "run_id": "run-1",
        "stage": "full",
        "argv": ["python", "solve.py", "--lr", "0.005", "--epochs", "50"],
        "cwd": str(project),
        "exit_code": 1,
        "started_at": "2026-12-24T10:10:00Z",
        "finished_at": "2026-12-24T10:10:12Z",
        "duration_s": 12.0,
        "seed": 99,
        "stdout_path": "receipts/rec-beta.stdout.txt",
        "stderr_path": "receipts/rec-beta.stderr.txt",
        "stdout_sha256": "6" * 64,
        "stderr_sha256": "7" * 64,
        "input_refs": [
            {"artifact_id": "raw_dataset", "path": "data/raw.csv", "sha256": digest_in},
        ],
        "output_refs": [
            {"artifact_id": "solve_metrics", "path": "outputs/metrics.json", "sha256": digest_out_b},
            {"artifact_id": "diagnostics", "path": "outputs/diag.json", "sha256": digest_extra_b},
        ],
    }
    (project / "receipts" / "rec-alpha.json").write_text(json.dumps(rec_a, indent=2), encoding="utf-8")
    (project / "receipts" / "rec-beta.json").write_text(json.dumps(rec_b, indent=2), encoding="utf-8")
    run_index = {
        "schema_version": "2.0",
        "run_id": "run-1",
        "receipts": [
            {"receipt_id": "rec-alpha", "stage": "smoke", "receipt_path": "receipts/rec-alpha.json"},
            {"receipt_id": "rec-beta", "stage": "full", "receipt_path": "receipts/rec-beta.json"},
        ],
        "selection": {"selected_receipt_ids": ["rec-alpha"]},
    }
    (project / "run_index.json").write_text(json.dumps(run_index, indent=2), encoding="utf-8")


class DagExportCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="dag-export-")
        self.project = Path(self.temp.name) / "proj"
        self.project.mkdir()
        _write_dag_project(self.project)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def test_ascii_mermaid_md_dot_json_exports(self) -> None:
        ascii_res = self._run("dag", "--project", str(self.project))
        self.assertEqual(ascii_res.returncode, 0, ascii_res.stdout + ascii_res.stderr)
        self.assertIn("competition_profile", ascii_res.stdout)
        self.assertIn("model_contract", ascii_res.stdout)
        self.assertIn("solve_metrics", ascii_res.stdout)
        self.assertIn("paper_draft", ascii_res.stdout)

        mermaid_res = self._run("dag", "--project", str(self.project), "--mermaid")
        self.assertEqual(mermaid_res.returncode, 0, mermaid_res.stdout + mermaid_res.stderr)
        self.assertTrue(mermaid_res.stdout.startswith("flowchart LR"))
        self.assertIn("model_contract --> solve_metrics", mermaid_res.stdout)
        self.assertIn("model_contract --> paper_draft", mermaid_res.stdout)

        md_res = self._run("dag", "--project", str(self.project), "--md")
        self.assertEqual(md_res.returncode, 0, md_res.stdout + md_res.stderr)
        self.assertIn("# Artifact DAG", md_res.stdout)
        self.assertIn("```mermaid", md_res.stdout)

        dot_res = self._run("dag", "--project", str(self.project), "--dot")
        self.assertEqual(dot_res.returncode, 0, dot_res.stdout + dot_res.stderr)
        self.assertIn("digraph artifact_dag {", dot_res.stdout)
        self.assertIn('"model_contract" -> "solve_metrics"', dot_res.stdout)

        json_res = self._run("dag", "--project", str(self.project), "--json")
        self.assertEqual(json_res.returncode, 0, json_res.stdout + json_res.stderr)
        payload = json.loads(json_res.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["nodes"]), 6)
        mc = next(n for n in payload["nodes"] if n["artifact_id"] == "model_contract")
        self.assertEqual(mc["freshness"], "stale")
        self.assertEqual(mc["dependents"], ["paper_draft", "solve_metrics"])

    def test_target_flag_focuses_lineage_and_computes_downstream(self) -> None:
        res = self._run("dag", "--project", str(self.project), "--target", "model_contract", "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["target"], "model_contract")
        self.assertEqual(payload["upstream_ids"], ["competition_profile", "raw_dataset"])
        self.assertEqual(payload["downstream_ids"], ["paper_draft", "solve_metrics"])
        ids = {n["artifact_id"] for n in payload["nodes"]}
        self.assertNotIn("unrelated_note", ids)
        self.assertEqual(ids, {"competition_profile", "raw_dataset", "model_contract", "solve_metrics", "paper_draft"})

    def test_unknown_target_returns_nonzero(self) -> None:
        res = self._run("dag", "--project", str(self.project), "--target", "does_not_exist", "--json")
        self.assertNotEqual(res.returncode, 0)
        payload = json.loads(res.stdout)
        self.assertFalse(payload["ok"])
        self.assertTrue(any("does_not_exist" in err for err in payload["errors"]))

    def test_empty_dag_renders_diagnostic_without_crashing(self) -> None:
        empty_proj = Path(self.temp.name) / "empty"
        empty_proj.mkdir()
        (empty_proj / "artifact_dag.json").write_text(
            json.dumps({"schema_version": "2.0", "run_id": "run-empty", "nodes": []}),
            encoding="utf-8",
        )
        res = self._run("dag", "--project", str(empty_proj))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("empty", res.stdout.lower())

        mermaid_res = self._run("dag", "--project", str(empty_proj), "--mermaid")
        self.assertEqual(mermaid_res.returncode, 0)
        self.assertIn("flowchart LR", mermaid_res.stdout)

    def test_cyclic_dag_reports_cycle_nodes_without_hanging(self) -> None:
        cyc_proj = Path(self.temp.name) / "cyclic"
        cyc_proj.mkdir()
        (cyc_proj / "a.txt").write_text("a\n", encoding="utf-8")
        (cyc_proj / "b.txt").write_text("b\n", encoding="utf-8")
        dag = {
            "schema_version": "2.0",
            "run_id": "run-cyc",
            "nodes": [
                {
                    "artifact_id": "node_a",
                    "role": "results",
                    "path": "a.txt",
                    "dependencies": [{"artifact_id": "node_b", "relation": "consumes"}],
                    "lifecycle": "mutable",
                },
                {
                    "artifact_id": "node_b",
                    "role": "results",
                    "path": "b.txt",
                    "dependencies": [{"artifact_id": "node_a", "relation": "consumes"}],
                    "lifecycle": "mutable",
                },
            ],
        }
        (cyc_proj / "artifact_dag.json").write_text(json.dumps(dag), encoding="utf-8")
        res = self._run("dag", "--project", str(cyc_proj), "--json")
        self.assertNotEqual(res.returncode, 0)
        payload = json.loads(res.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["cycle_nodes"], ["node_a", "node_b"])
        ascii_res = self._run("dag", "--project", str(cyc_proj))
        self.assertIn("Cycle detected", ascii_res.stdout)
        self.assertIn("node_a", ascii_res.stdout)


class ReceiptDiffCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="receipt-diff-")
        self.project = Path(self.temp.name) / "proj"
        self.project.mkdir()
        _write_receipts_project(self.project)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def test_receipt_diff_text_markdown_and_json(self) -> None:
        json_res = self._run("diff", "--receipts", "rec-alpha", "rec-beta", "--project", str(self.project), "--json")
        self.assertEqual(json_res.returncode, 0, json_res.stdout + json_res.stderr)
        payload = json.loads(json_res.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["kind"], "receipt_diff")
        self.assertTrue(payload["fields"]["stage"]["changed"])
        self.assertEqual(payload["fields"]["exit_code"], {"a": 0, "b": 1, "changed": True})
        self.assertEqual(payload["fields"]["seed"], {"a": 42, "b": 99, "changed": True})
        self.assertTrue(payload["fields"]["argv"]["changed"])
        self.assertEqual(len(payload["inputs"]["unchanged"]), 1)
        self.assertEqual(len(payload["outputs"]["changed"]), 1)
        self.assertEqual(payload["outputs"]["changed"][0]["key"], "solve_metrics")
        self.assertEqual(len(payload["outputs"]["added"]), 1)
        self.assertEqual(payload["outputs"]["added"][0]["key"], "diagnostics")
        self.assertTrue(payload["leaf_diff"]["changed"])

        text_res = self._run("diff", "--receipts", "rec-alpha", "rec-beta", "--project", str(self.project))
        self.assertEqual(text_res.returncode, 0, text_res.stdout + text_res.stderr)
        self.assertIn("Receipt diff: rec-alpha vs rec-beta", text_res.stdout)
        self.assertIn("solve_metrics", text_res.stdout)

        md_res = self._run("diff", "--receipts", "rec-alpha", "rec-beta", "--project", str(self.project), "--md")
        self.assertEqual(md_res.returncode, 0, md_res.stdout + md_res.stderr)
        self.assertIn("# Receipt Diff: `rec-alpha` vs `rec-beta`", md_res.stdout)
        self.assertIn("## Output Artifact Digests", md_res.stdout)
        self.assertIn("| `solve_metrics` |", md_res.stdout)

    def test_missing_receipt_returns_nonzero(self) -> None:
        res = self._run("diff", "--receipts", "rec-alpha", "rec-missing", "--project", str(self.project), "--json")
        self.assertNotEqual(res.returncode, 0)
        payload = json.loads(res.stdout)
        self.assertFalse(payload["ok"])
        self.assertTrue(any("rec-missing" in err for err in payload["errors"]))

    def test_direct_module_helpers(self) -> None:
        doc = run_diff.diff_receipts(self.project, "rec-alpha", "rec-beta")
        self.assertTrue(doc["ok"])
        self.assertIn("rec-alpha", run_diff.format_receipt_diff_text(doc))
        self.assertIn("## Execution Metadata", run_diff.format_receipt_diff_markdown(doc))
        self.assertIn("flowchart LR", artifact_dag_export.render_mermaid({"nodes": [], "edges": []}))


class DashboardSnapshotEnrichmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="dash-enrich-")
        self.project = Path(self.temp.name) / "proj"
        subprocess.run(
            [sys.executable, str(CLI), "init", "--project", str(self.project), "--competition", "cumcm", "--preset", "sprint", "--json"],
            text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        _write_dag_project(self.project)
        _write_receipts_project(self.project)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_snapshot_includes_dependents_and_full_receipt_fields(self) -> None:
        with patch.dict(os.environ, {"MATH_HARNESS_ALLOWED_ROOTS": str(self.project.resolve())}):
            snap = console.snapshot(self.project)
        self.assertTrue(snap["read_only"])
        by_id = {row["artifact_id"]: row for row in snap["artifacts"]}
        self.assertEqual(by_id["model_contract"]["dependents"], ["paper_draft", "solve_metrics"])
        self.assertEqual(by_id["competition_profile"]["dependents"], ["model_contract"])
        self.assertEqual(by_id["solve_metrics"]["dependents"], [])

        receipts_by_id = {row["receipt_id"]: row for row in snap["receipts"]}
        alpha = receipts_by_id["rec-alpha"]
        self.assertEqual(alpha["seed"], 42)
        self.assertEqual(alpha["duration_s"], 5.0)
        self.assertEqual(alpha["stdout_sha256"], "4" * 64)
        self.assertEqual(len(alpha["input_refs"]), 1)
        self.assertEqual(len(alpha["output_refs"]), 1)
        self.assertEqual(alpha["output_refs"][0]["artifact_id"], "solve_metrics")


if __name__ == "__main__":
    unittest.main()
