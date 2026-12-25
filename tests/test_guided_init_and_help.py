from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from argparse import _SubParsersAction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "harness.py"
sys.path.insert(0, str(ROOT / "scripts"))

import harness
from harness_status import _next_action


class GuidedInitAndHelpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="harness-guided-")
        self.project = Path(self.temp.name) / "project"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def test_init_human_output_lists_json_markdown_and_next_commands(self) -> None:
        result = self.run_cli(
            "init", "--project", str(self.project), "--competition", "cumcm", "--preset", "research"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = result.stdout
        for json_file in ("artifact_dag.json", "competition_profile.json", "run_index.json", "run_manifest.json"):
            self.assertIn(json_file, out)
        for md_file in (
            "00_PROJECT_BRIEF.md",
            "01_RESEARCH_NOTES.md",
            "02_MODEL_DECISION.md",
            "03_SOLUTION_REPORT.md",
            "paper/00_PAPER_PLAN.md",
        ):
            self.assertIn(md_file, out)
        self.assertIn("harness status", out)
        self.assertIn("harness prepare M1", out)

    def test_init_json_schema_keys_unchanged(self) -> None:
        result = self.run_cli(
            "init", "--project", str(self.project), "--competition", "cumcm", "--preset", "research", "--json"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(
            set(payload.keys()),
            {
                "ok",
                "schema_version",
                "project_root",
                "preset",
                "competition",
                "profile_status",
                "profile_source",
                "files",
                "human_surface",
            },
        )
        self.assertTrue(payload["ok"])

    def test_init_starter_minimal_scaffolds_runnable_project_without_bypassing_gates(self) -> None:
        init = self.run_cli(
            "init", "--project", str(self.project), "--competition", "cumcm", "--starter", "minimal"
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        self.assertIn("starter (minimal):", init.stdout)
        self.assertIn("model.py", init.stdout)
        self.assertIn("data/input.json", init.stdout)
        self.assertIn("harness status", init.stdout)
        self.assertIn("harness prepare M1", init.stdout)

        self.assertTrue((self.project / "model.py").is_file())
        self.assertTrue((self.project / "data" / "input.json").is_file())
        self.assertIn("Minimal Starter Demo", (self.project / "00_PROJECT_BRIEF.md").read_text(encoding="utf-8"))

        # Gate M1 must remain truthfully blocked (no fabricated evidence or checkpoints).
        status_json = self.run_cli("status", "--project", str(self.project), "--json")
        self.assertEqual(status_json.returncode, 0, status_json.stdout + status_json.stderr)
        report = json.loads(status_json.stdout)
        self.assertEqual(report["first_blocked_gate"], "m1")

        # Core starter workflow commands succeed offline.
        prepare = self.run_cli("prepare", "M1", "--project", str(self.project), "--json")
        self.assertEqual(prepare.returncode, 0, prepare.stdout + prepare.stderr)

        compiled = self.run_cli("model", "--compile", "--project", str(self.project), "--json")
        self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
        self.assertTrue((self.project / ".harness" / "contracts" / "model_contract.json").is_file())

        smoke = self.run_cli(
            "execute", "--project", str(self.project), "--stage", "smoke",
            "--", sys.executable, "model.py", "--smoke",
        )
        self.assertEqual(smoke.returncode, 0, smoke.stdout + smoke.stderr)
        self.assertTrue((self.project / "raw_results.json").is_file())
        self.assertTrue((self.project / "validation_measurements.json").is_file())

        # Re-initializing with --starter without --force refuses to overwrite existing files.
        conflict = self.run_cli(
            "init", "--project", str(self.project), "--competition", "cumcm", "--starter", "minimal"
        )
        self.assertEqual(conflict.returncode, 2)

    def test_status_truncation_shows_exact_hidden_count_and_all_shows_every_item(self) -> None:
        init = self.run_cli(
            "init", "--project", str(self.project), "--competition", "cumcm", "--preset", "research", "--json"
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

        json_res = self.run_cli("status", "--project", str(self.project), "--json")
        self.assertEqual(json_res.returncode, 0, json_res.stdout + json_res.stderr)
        report = json.loads(json_res.stdout)
        total_items = len(report["failures_summary"]["items"])
        self.assertGreater(total_items, 8)
        expected_hidden = total_items - 8

        default_res = self.run_cli("status", "--project", str(self.project))
        self.assertEqual(default_res.returncode, 0, default_res.stdout + default_res.stderr)
        default_item_lines = [line for line in default_res.stdout.splitlines() if line.startswith("  - [")]
        self.assertEqual(len(default_item_lines), 8)
        self.assertIn(f"{expected_hidden} more item(s) hidden", default_res.stdout)
        self.assertIn("--all", default_res.stdout)
        self.assertIn("--json", default_res.stdout)

        all_res = self.run_cli("status", "--project", str(self.project), "--all")
        self.assertEqual(all_res.returncode, 0, all_res.stdout + all_res.stderr)
        all_item_lines = [line for line in all_res.stdout.splitlines() if line.startswith("  - [")]
        self.assertEqual(len(all_item_lines), total_items)
        self.assertNotIn("more item(s) hidden", all_res.stdout)

    def test_status_next_action_is_stage_specific_for_blocked_gates(self) -> None:
        init = self.run_cli(
            "init", "--project", str(self.project), "--competition", "cumcm", "--preset", "research", "--json"
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

        status = self.run_cli("status", "--project", str(self.project))
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertIn("00_PROJECT_BRIEF.md", status.stdout)
        self.assertIn("harness prepare M1", status.stdout)

        self.assertIn("00_PROJECT_BRIEF.md", _next_action("m1", [], []))
        self.assertIn("harness prepare M1", _next_action("m1", [], []))
        self.assertIn("harness execute --stage smoke", _next_action("p1", [], []))
        self.assertIn("harness freeze --kind results", _next_action("p2", [], []))
        self.assertIn("harness prepare W1", _next_action("w1", [], []))
        self.assertIn("harness prepare W2", _next_action("w2", [], []))
        self.assertIn("harness submit check", _next_action("s1", [], []))
        self.assertIn("harness freeze --kind submission", _next_action("f1", [], []))

    def test_help_groups_core_commands_first_and_keeps_all_32_invocable(self) -> None:
        help_res = self.run_cli("--help")
        self.assertEqual(help_res.returncode, 0, help_res.stdout + help_res.stderr)
        out = help_res.stdout

        core_header_pos = out.index("Core Workflow:")
        secondary_header_pos = out.index("Human Oversight:")
        self.assertLess(core_header_pos, secondary_header_pos)

        core_section = out[core_header_pos:secondary_header_pos]
        core_order = ("init", "status", "prepare", "execute", "check", "submit")
        positions = [core_section.index(f"  {cmd} ") for cmd in core_order]
        self.assertEqual(positions, sorted(positions))

        help_all_res = self.run_cli("--help-all")
        self.assertEqual(help_all_res.returncode, 0, help_all_res.stdout + help_all_res.stderr)
        out_all = help_all_res.stdout

        # Verify parser still registers all 32 subcommands in a single _SubParsersAction.
        parser = harness.build_parser()
        subparser_actions = [a for a in parser._actions if isinstance(a, _SubParsersAction)]
        self.assertEqual(len(subparser_actions), 1)
        all_commands = sorted(subparser_actions[0].choices)
        self.assertEqual(len(all_commands), 32)
        for cmd in all_commands:
            self.assertIn(f"  {cmd}", out_all)
            sub_help = self.run_cli(cmd, "--help")
            self.assertEqual(sub_help.returncode, 0, f"{cmd} --help failed: {sub_help.stderr}")


if __name__ == "__main__":
    unittest.main()
