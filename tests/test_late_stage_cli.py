from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "harness.py"
SAFE_BUILD = ROOT / "scripts" / "latex" / "safe_build.py"
EVALUATE_OBLIGATIONS = ROOT / "scripts" / "validation" / "evaluate_obligations.py"
BUILD_RECEIPT_SCHEMA = json.loads((ROOT / "schemas" / "build_receipt.schema.json").read_text(encoding="utf-8"))


class LateStageCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="late-stage-cli-")
        self.project = Path(self.temp.name) / "project"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def init(self, competition: str = "mcm_icm", preset: str = "research") -> None:
        result = self.run_cli(
            "init", "--project", str(self.project),
            "--competition", competition, "--preset", preset, "--json",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def read(self, rel: str) -> dict:
        return json.loads((self.project / rel).read_text(encoding="utf-8"))

    def _make_fake_latexmk(self, script_body: str) -> dict[str, str]:
        bin_dir = Path(self.temp.name) / "fake-bin"
        bin_dir.mkdir(exist_ok=True)
        latexmk = bin_dir / "latexmk"
        latexmk.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
        latexmk.chmod(latexmk.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        return env

    def _setup_freezable_results(self) -> str:
        self.init(competition="cumcm", preset="research")
        manifest = self.read("run_manifest.json")
        run_id = manifest["run_id"]
        contract_path = self.project / ".harness" / "contracts" / "model_contract.json"
        contract_path.parent.mkdir(parents=True, exist_ok=True)
        contract_path.write_text(json.dumps({
            "schema_version": "1.0",
            "run_id": run_id,
            "status": "ready",
            "models": [{
                "model_id": "M-Q1",
                "validation_obligations": [{
                    "obligation_id": "VAL-FEASIBILITY",
                    "name": "feasibility",
                    "kind": "feasibility",
                    "acceptance": {
                        "left_metric_id": "max_violation",
                        "operator": "<=",
                        "right": {"kind": "literal", "value": 0},
                        "unit": "item",
                    },
                    "required_stage": "full",
                }],
            }],
        }), encoding="utf-8")
        manifest["roots"]["model_contract"] = {"path": ".harness/contracts/model_contract.json"}
        (self.project / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        (self.project / "model.py").write_text("print('ok')\n", encoding="utf-8")
        (self.project / "raw_results.json").write_text(json.dumps({
            "results": [{
                "result_id": "R-Q1-01",
                "question_id": "q1",
                "name": "optimal_cost",
                "value": 12.5,
                "unit": "CNY",
                "precision": 2,
                "statistical_definition": "objective at optimum",
                "boundary": "fixed demand",
                "validation_status": "passed",
            }],
        }), encoding="utf-8")
        (self.project / "measurements.json").write_text(json.dumps({
            "schema_version": "1.0",
            "run_id": run_id,
            "observations": [{
                "obligation_id": "VAL-FEASIBILITY",
                "metrics": [{"metric_id": "max_violation", "value": 0, "unit": "item", "locator": "checks.max_violation"}],
            }],
        }), encoding="utf-8")
        evaluated = subprocess.run(
            [
                sys.executable, str(EVALUATE_OBLIGATIONS),
                "--project-root", str(self.project),
                "--model-contract", ".harness/contracts/model_contract.json",
                "--measurements", "measurements.json",
                "--output", "validation.json",
            ],
            cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertEqual(evaluated.returncode, 0, evaluated.stdout + evaluated.stderr)

        executed = self.run_cli(
            "execute", "--project", str(self.project),
            "--stage", "full", "--selected",
            "--output-artifact", "raw_results.json",
            "--", sys.executable, "model.py",
        )
        self.assertEqual(executed.returncode, 0, executed.stdout + executed.stderr)
        return run_id

    def test_freeze_results_infers_manifest_run_id_model_contract_and_output(self) -> None:
        run_id = self._setup_freezable_results()
        frozen = self.run_cli(
            "freeze", "results", "--project", str(self.project),
            "--source", "raw_results.json",
            "--code", "model.py",
            "--validation", "validation.json",
        )
        self.assertEqual(frozen.returncode, 0, frozen.stdout + frozen.stderr)
        payload = json.loads(frozen.stdout)
        self.assertEqual(payload["status"], "frozen")
        self.assertEqual(payload["output"], ".harness/results/frozen_results.json")
        doc = self.read(".harness/results/frozen_results.json")
        self.assertEqual(doc["run_id"], run_id)
        self.assertEqual(doc["model_contract_snapshot"]["path"], ".harness/contracts/model_contract.json")

        legacy = self.run_cli(
            "freeze", "--project", str(self.project), "--kind", "results",
            "--source", "raw_results.json",
            "--output", "legacy_frozen.json",
            "--code", "model.py",
            "--validation", "validation.json",
        )
        self.assertEqual(legacy.returncode, 0, legacy.stdout + legacy.stderr)
        self.assertEqual(self.read("legacy_frozen.json")["run_id"], run_id)

    def test_freeze_submission_accepts_manifest_alias_and_rejects_conflicts(self) -> None:
        self.init(competition="mcm_icm", preset="submission")
        (self.project / "s1_report.json").write_text(json.dumps({"ok": False}), encoding="utf-8")
        (self.project / "paper.pdf").write_bytes(b"%PDF-1.4\n")

        # Subcommand with --manifest (no --run-manifest, no --output) reaches freeze_submission.py
        # instead of failing CLI argument validation with exit code 2.
        sub_res = self.run_cli(
            "freeze", "submission", "--project", str(self.project),
            "--manifest", "run_manifest.json",
            "--s1-report", "s1_report.json",
            "--paper", "paper.pdf",
            "--deadline", "2026-02-02T20:00:00Z",
            "--timezone", "UTC",
        )
        self.assertEqual(sub_res.returncode, 1, sub_res.stdout + sub_res.stderr)
        self.assertIn("F1 requires a factually passing S1 gate", sub_res.stderr)
        self.assertNotIn("requires --run-manifest", sub_res.stdout + sub_res.stderr)

        # Legacy --kind submission with --manifest also dispatches cleanly.
        legacy_res = self.run_cli(
            "freeze", "--project", str(self.project),
            "--kind", "submission",
            "--manifest", "run_manifest.json",
            "--s1-report", "s1_report.json",
            "--paper", "paper.pdf",
            "--deadline", "2026-02-02T20:00:00Z",
            "--timezone", "UTC",
        )
        self.assertEqual(legacy_res.returncode, 1, legacy_res.stdout + legacy_res.stderr)
        self.assertIn("F1 requires a factually passing S1 gate", legacy_res.stderr)

        # Conflicting --manifest and --run-manifest is rejected.
        (self.project / "other_manifest.json").write_text("{}", encoding="utf-8")
        conflict_manifest = self.run_cli(
            "freeze", "submission", "--project", str(self.project),
            "--manifest", "run_manifest.json",
            "--run-manifest", "other_manifest.json",
            "--s1-report", "s1_report.json",
            "--paper", "paper.pdf",
            "--deadline", "2026-02-02T20:00:00Z",
            "--timezone", "UTC",
            "--json",
        )
        self.assertEqual(conflict_manifest.returncode, 2)
        self.assertIn("different files", conflict_manifest.stdout)

        # Conflicting --kind and subcommand is rejected.
        conflict_kind = self.run_cli(
            "freeze", "--project", str(self.project), "--kind", "results", "submission", "--json",
        )
        self.assertEqual(conflict_kind.returncode, 2)
        self.assertIn("conflicting freeze modes", conflict_kind.stdout)

    def test_ai_status_exposes_usage_ids_in_human_and_json_output(self) -> None:
        self.init()
        recorded = self.run_cli(
            "ai", "record", "--project", str(self.project),
            "--usage-id", "AI-VERIFIED-1",
            "--tool-name", "Codex", "--model", "gpt-5", "--provider", "OpenAI",
            "--stage", "modeling", "--purpose", "check equations",
            "--prompt-summary", "verify conservation equation",
            "--output-use", "kept derivation after review",
            "--human-changes", "rewrote boundary conditions",
            "--interaction-text", "User: check eq\nAssistant: verified",
            "--checked-by-role", "team-lead", "--verification-method", "manual derivation",
            "--json",
        )
        self.assertEqual(recorded.returncode, 0, recorded.stdout + recorded.stderr)

        # Append a pending automated record directly to manifest to verify pending status display.
        manifest = self.read("run_manifest.json")
        pending_record = dict(manifest["ai_usage"][0])
        pending_record["usage_id"] = "AI-PENDING-2"
        pending_record["stage"] = "review"
        pending_record["model"] = "claude-sonnet"
        pending_record["tool_name"] = "Claude"
        pending_record["verification"] = {
            "status": "pending",
            "checked_by_role": "unassigned",
            "method": "awaiting human review",
            "checked_at": "pending",
        }
        manifest["ai_usage"].append(pending_record)
        (self.project / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        json_status = self.run_cli("ai", "status", "--project", str(self.project), "--json")
        self.assertEqual(json_status.returncode, 0, json_status.stdout + json_status.stderr)
        payload = json.loads(json_status.stdout)
        self.assertEqual(payload["record_count"], 2)
        self.assertEqual(len(payload["records"]), 2)
        self.assertEqual(payload["records"][0]["usage_id"], "AI-VERIFIED-1")
        self.assertEqual(payload["records"][0]["tool_name"], "Codex")
        self.assertEqual(payload["records"][0]["model"], "gpt-5")
        self.assertEqual(payload["records"][0]["stage"], "modeling")
        self.assertEqual(payload["records"][0]["verification"]["status"], "verified")
        self.assertEqual(payload["records"][1]["usage_id"], "AI-PENDING-2")
        self.assertEqual(payload["records"][1]["verification"]["status"], "pending")

        human_status = self.run_cli("ai", "status", "--project", str(self.project))
        self.assertEqual(human_status.returncode, 0, human_status.stdout + human_status.stderr)
        self.assertIn("AI-VERIFIED-1", human_status.stdout)
        self.assertIn("gpt-5", human_status.stdout)
        self.assertIn("modeling", human_status.stdout)
        self.assertIn("verified", human_status.stdout)
        self.assertIn("AI-PENDING-2", human_status.stdout)
        self.assertIn("pending", human_status.stdout)

    def test_ai_record_from_file_and_interaction_text(self) -> None:
        self.init()
        json_payload = Path(self.temp.name) / "ai_entry.json"
        json_payload.write_text(json.dumps({
            "usage_id": "AI-JSON-1",
            "tool_name": "Codex",
            "model": "gpt-5",
            "provider": "OpenAI",
            "stage": "coding",
            "purpose": "draft sensitivity script",
            "prompt_summary": "generate parameter sweep template",
            "output_use": "adapted sweep loop",
            "human_changes": "added seed control and assertions",
            "interaction_text": "Prompt: sweep script\nResponse: loop code",
            "checked_by_role": "programmer",
            "verification_method": "unit tests and manual inspection",
        }), encoding="utf-8")

        from_json = self.run_cli(
            "ai", "record", "--project", str(self.project),
            "--from-file", str(json_payload), "--json",
        )
        self.assertEqual(from_json.returncode, 0, from_json.stdout + from_json.stderr)
        saved_interaction = self.project / ".harness" / "ai_interactions" / "AI-JSON-1.md"
        self.assertTrue(saved_interaction.is_file())
        manifest = self.read("run_manifest.json")
        rec0 = manifest["ai_usage"][0]
        self.assertEqual(rec0["interaction_record"]["path"], ".harness/ai_interactions/AI-JSON-1.md")
        self.assertEqual(rec0["interaction_record"]["sha256"], hashlib.sha256(saved_interaction.read_bytes()).hexdigest())

        yaml_payload = Path(self.temp.name) / "ai_entry.yaml"
        yaml_payload.write_text(
            "usage-id: AI-YAML-2\n"
            "tool-name: Claude\n"
            "model: base-model\n"
            "provider: Anthropic\n"
            "stage: writing\n"
            "purpose: polish abstract wording\n"
            "prompt-summary: tighten summary prose\n"
            "output-use: kept two wording edits\n"
            "human-changes: checked all numbers against frozen results\n"
            "interaction-text: Prompt and response notes\n"
            "checked-by-role: writer\n"
            "verification-method: claim-evidence comparison\n",
            encoding="utf-8",
        )
        from_yaml = self.run_cli(
            "ai", "record", "--project", str(self.project),
            "--from-file", str(yaml_payload),
            "--model", "override-model", "--json",
        )
        self.assertEqual(from_yaml.returncode, 0, from_yaml.stdout + from_yaml.stderr)
        rec1 = self.read("run_manifest.json")["ai_usage"][1]
        self.assertEqual(rec1["usage_id"], "AI-YAML-2")
        self.assertEqual(rec1["model"], "override-model")

        # Reject specifying both --interaction-record and --interaction-text.
        both = self.run_cli(
            "ai", "record", "--project", str(self.project),
            "--from-file", str(json_payload),
            "--usage-id", "AI-BOTH",
            "--interaction-record", ".harness/ai_interactions/AI-JSON-1.md",
            "--json",
        )
        self.assertEqual(both.returncode, 2)
        self.assertIn("not both", both.stdout)

        # Reject external interaction_record even via --from-file.
        outside = Path(self.temp.name) / "external.md"
        outside.write_text("outside project\n", encoding="utf-8")
        ext_payload = Path(self.temp.name) / "ai_ext.json"
        ext_data = json.loads(json_payload.read_text(encoding="utf-8"))
        ext_data.pop("interaction_text")
        ext_data["usage_id"] = "AI-EXT"
        ext_data["interaction_record"] = str(outside)
        ext_payload.write_text(json.dumps(ext_data), encoding="utf-8")
        ext_res = self.run_cli(
            "ai", "record", "--project", str(self.project),
            "--from-file", str(ext_payload), "--json",
        )
        self.assertEqual(ext_res.returncode, 2)
        self.assertIn("inside the project root", ext_res.stdout)

    def test_paper_build_infers_defaults_and_enforces_template_contract(self) -> None:
        self.init(competition="mcm_icm", preset="research")
        paper_dir = self.project / "paper"
        paper_dir.mkdir(exist_ok=True)
        (paper_dir / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n\\section{Intro}\nHello\n\\end{document}\n",
            encoding="utf-8",
        )

        # Without template_contract.json in research mode, paper build must fail (no check relaxation).
        missing_contract = self.run_cli("paper", "build", "--project", str(self.project))
        self.assertNotEqual(missing_contract.returncode, 0)
        self.assertIn("requires --template-contract", missing_contract.stdout)

        # Add verified template_contract.json and run with fake latexmk.
        (paper_dir / "template_contract.json").write_text(json.dumps({
            "schema_version": "1.0",
            "template_id": "mcm-test-template",
            "competition_profile_id": "mcm_icm",
            "source_kind": "local",
            "source_locator": "paper/template_contract.json",
            "status": "verified",
            "document_class": "article",
            "entrypoint": "main.tex",
            "allowed_engines": ["pdflatex"],
            "required_files": ["main.tex"],
            "required_commands": ["\\section"],
            "forbidden_document_classes": [],
        }), encoding="utf-8")
        env = self._make_fake_latexmk(
            "from pathlib import Path\n"
            "Path('main.pdf').write_bytes(b'%PDF-1.4\\n')\n"
            "Path('main.log').write_text('fake log\\n', encoding='utf-8')\n"
        )
        built = self.run_cli("paper", "build", "--project", str(self.project), env=env)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        receipt = self.read(".harness/receipts/paper_build_receipt.json")
        jsonschema.Draft202012Validator(BUILD_RECEIPT_SCHEMA).validate(receipt)
        self.assertTrue(receipt["ok"])
        self.assertEqual(receipt["engine"], "pdflatex")
        self.assertEqual(receipt["source_root"], "paper")
        self.assertEqual(receipt["entrypoint"], "main.tex")
        self.assertEqual(receipt["template"]["contract"], "paper/template_contract.json")
        self.assertTrue((self.project / "paper" / "main.pdf").is_file())

    def test_safe_build_timeout_writes_valid_receipt_without_traceback(self) -> None:
        self.project.mkdir(parents=True, exist_ok=True)
        paper_dir = self.project / "paper"
        paper_dir.mkdir()
        (paper_dir / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
            encoding="utf-8",
        )
        env = self._make_fake_latexmk("import time\ntime.sleep(5)\n")
        result = subprocess.run(
            [
                sys.executable, str(SAFE_BUILD),
                "--project-root", str(self.project),
                "--source-root", "paper",
                "--entrypoint", "main.tex",
                "--output", "paper/main.pdf",
                "--receipt", "receipts/timeout_build.json",
                "--integrity-mode", "dev",
                "--timeout-seconds", "1",
            ],
            cwd=str(ROOT), env=env, text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        self.assertNotIn("UnboundLocalError", result.stdout + result.stderr)
        receipt = self.read("receipts/timeout_build.json")
        jsonschema.Draft202012Validator(BUILD_RECEIPT_SCHEMA).validate(receipt)
        self.assertFalse(receipt["ok"])
        self.assertTrue(receipt["timed_out"])
        self.assertFalse(receipt["missing_tool"])
        self.assertEqual(receipt["exit_code"], 124)

    def test_safe_build_missing_latexmk_writes_valid_receipt_without_traceback(self) -> None:
        self.project.mkdir(parents=True, exist_ok=True)
        paper_dir = self.project / "paper"
        paper_dir.mkdir()
        (paper_dir / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["PATH"] = ""
        result = subprocess.run(
            [
                sys.executable, str(SAFE_BUILD),
                "--project-root", str(self.project),
                "--source-root", "paper",
                "--entrypoint", "main.tex",
                "--output", "paper/main.pdf",
                "--receipt", "receipts/missing_tool_build.json",
                "--integrity-mode", "dev",
            ],
            cwd=str(ROOT), env=env, text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        self.assertNotIn("FileNotFoundError", result.stdout + result.stderr)
        receipt = self.read("receipts/missing_tool_build.json")
        jsonschema.Draft202012Validator(BUILD_RECEIPT_SCHEMA).validate(receipt)
        self.assertFalse(receipt["ok"])
        self.assertFalse(receipt["timed_out"])
        self.assertTrue(receipt["missing_tool"])
        self.assertEqual(receipt["exit_code"], 127)


if __name__ == "__main__":
    unittest.main()
