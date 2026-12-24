"""Regression tests for unified zh-CN and en-US localization across runtime, dashboard, and docs."""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "dashboard"))

import doctor_core
import harness
import locale_utils
import server as console
from workflow_sources import action_details

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _dep(name: str, status: str = "available") -> dict:
    return {
        "name": name,
        "kind": "python_dependency",
        "status": status,
        "source": "python import",
        "version": "test",
        "path": "test",
        "required_for_stages": [],
        "guidance": "install it",
    }


def _cmd(name: str, status: str = "available") -> dict:
    return {
        "name": name,
        "kind": "command",
        "status": status,
        "source": "PATH",
        "version": "test",
        "path": "test",
        "required_for_stages": [],
        "guidance": "configure it",
    }


class LocaleResolverTest(unittest.TestCase):
    def test_precedence_flag_over_env_over_profile_over_default(self) -> None:
        with tempfile.TemporaryDirectory(prefix="locale-") as temp:
            root = Path(temp)
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("HARNESS_LANG", None)
                self.assertEqual(locale_utils.resolve_locale(project_root=root), "zh-CN")

                (root / "competition_profile.json").write_text(
                    json.dumps({"language": "en-US"}), encoding="utf-8"
                )
                self.assertEqual(locale_utils.resolve_locale(project_root=root), "en-US")

                os.environ["HARNESS_LANG"] = "zh-CN"
                self.assertEqual(locale_utils.resolve_locale(project_root=root), "zh-CN")
                self.assertEqual(
                    locale_utils.resolve_locale(lang="en", project_root=root), "en-US"
                )

    def test_reads_hidden_state_competition_profile(self) -> None:
        with tempfile.TemporaryDirectory(prefix="locale-hidden-") as temp:
            root = Path(temp)
            hidden = root / ".harness" / "state"
            hidden.mkdir(parents=True)
            (hidden / "competition_profile.json").write_text(
                json.dumps({"language": "en-US"}), encoding="utf-8"
            )
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("HARNESS_LANG", None)
                self.assertEqual(locale_utils.resolve_locale(project_root=root), "en-US")


class ActionDetailsLocalizationTest(unittest.TestCase):
    def test_emits_bilingual_fields_with_preserved_zh_and_raw_message(self) -> None:
        with tempfile.TemporaryDirectory(prefix="action-") as temp:
            root = Path(temp)
            targeted = action_details(
                root, "m1", "model_contract canonical artifact is not declared"
            )
            self.assertEqual(
                targeted["raw_message"],
                "model_contract canonical artifact is not declared",
            )
            self.assertIn("模型契约", targeted["summary_zh"])
            self.assertIn("model contract", targeted["summary_en"])
            self.assertTrue(targeted["corrective_action_zh"])
            self.assertTrue(targeted["corrective_action_en"])
            self.assertFalse(CJK_RE.search(targeted["summary_en"]))
            self.assertFalse(CJK_RE.search(targeted["corrective_action_en"]))

            generic = action_details(root, "w2", "deterministic QA failed")
            self.assertIn("W2", generic["summary_zh"])
            self.assertIn("W2", generic["summary_en"])
            self.assertFalse(CJK_RE.search(generic["summary_en"]))
            self.assertFalse(CJK_RE.search(generic["corrective_action_en"]))


class CliLocalizationTest(unittest.TestCase):
    def test_doctor_respects_lang_env_and_profile_while_keeping_json_identical(self) -> None:
        with (
            tempfile.TemporaryDirectory(prefix="doc-loc-") as temp,
            patch.object(
                doctor_core,
                "probe_dependency",
                side_effect=lambda name: _dep(name, "missing" if name == "yaml" else "available"),
            ),
            patch.object(doctor_core, "probe_command", side_effect=lambda name: _cmd(name)),
        ):
            root = Path(temp)
            (root / "competition_profile.json").write_text(
                json.dumps({"language": "en-US"}), encoding="utf-8"
            )
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("HARNESS_LANG", None)
                en_out = io.StringIO()
                with redirect_stdout(en_out):
                    code = harness.main(["doctor", "--project", temp, "--stage", "M1", "--offline"])
                self.assertEqual(code, 1)
                self.assertIn("Missing for stage: yaml", en_out.getvalue())
                self.assertIn("Recheck:", en_out.getvalue())
                self.assertFalse(CJK_RE.search(en_out.getvalue()))

                zh_out = io.StringIO()
                with redirect_stdout(zh_out):
                    code = harness.main(
                        ["doctor", "--project", temp, "--stage", "M1", "--offline", "--lang", "zh-CN"]
                    )
                self.assertEqual(code, 1)
                self.assertIn("当前阶段缺项: yaml", zh_out.getvalue())

                json_en = io.StringIO()
                with redirect_stdout(json_en):
                    harness.main(["doctor", "--project", temp, "--stage", "M1", "--lang", "en-US", "--json"])
                json_zh = io.StringIO()
                with redirect_stdout(json_zh):
                    harness.main(["doctor", "--project", temp, "--stage", "M1", "--lang", "zh-CN", "--json"])
                self.assertEqual(json.loads(json_en.getvalue()), json.loads(json_zh.getvalue()))

    def test_questions_respects_locale_and_keeps_json_identical(self) -> None:
        with tempfile.TemporaryDirectory(prefix="q-loc-") as temp:
            harness.main(
                ["init", "--project", temp, "--competition", "mcm_icm", "--preset", "sprint", "--json"]
            )
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("HARNESS_LANG", None)
                en_out = io.StringIO()
                with redirect_stdout(en_out):
                    code = harness.main(["questions", "--project", temp])
                self.assertEqual(code, 0)
                self.assertIn("No declared questions yet", en_out.getvalue())
                self.assertFalse(CJK_RE.search(en_out.getvalue()))

                os.environ["HARNESS_LANG"] = "zh-CN"
                zh_out = io.StringIO()
                with redirect_stdout(zh_out):
                    code = harness.main(["questions", "--project", temp])
                self.assertEqual(code, 0)
                self.assertIn("尚无已声明的小问", zh_out.getvalue())

                json_en = io.StringIO()
                with redirect_stdout(json_en):
                    harness.main(["questions", "--project", temp, "--lang", "en-US", "--json"])
                json_zh = io.StringIO()
                with redirect_stdout(json_zh):
                    harness.main(["questions", "--project", temp, "--lang", "zh-CN", "--json"])
                self.assertEqual(json.loads(json_en.getvalue()), json.loads(json_zh.getvalue()))


class TemplateScaffoldingLocalizationTest(unittest.TestCase):
    def test_init_scaffolds_english_for_mcm_icm_and_chinese_for_cumcm(self) -> None:
        with tempfile.TemporaryDirectory(prefix="scaffold-loc-") as temp:
            en_root = Path(temp) / "en_proj"
            zh_root = Path(temp) / "zh_proj"
            self.assertEqual(
                harness.main(
                    ["init", "--project", str(en_root), "--competition", "mcm_icm", "--preset", "sprint", "--json"]
                ),
                0,
            )
            self.assertEqual(
                harness.main(
                    ["init", "--project", str(zh_root), "--competition", "cumcm", "--preset", "sprint", "--json"]
                ),
                0,
            )
            for rel in (
                "00_PROJECT_BRIEF.md",
                "01_RESEARCH_NOTES.md",
                "02_MODEL_DECISION.md",
                "03_SOLUTION_REPORT.md",
                "paper/00_PAPER_PLAN.md",
                ".harness/authoring/research_basis.yaml",
                ".harness/authoring/model_contract.yaml",
                ".harness/authoring/implementation_map.yaml",
                ".harness/authoring/paper_plan.yaml",
            ):
                en_text = (en_root / rel).read_text(encoding="utf-8")
                zh_text = (zh_root / rel).read_text(encoding="utf-8")
                self.assertFalse(CJK_RE.search(en_text), f"unexpected CJK in en-US {rel}")
                self.assertTrue(CJK_RE.search(zh_text), f"expected Chinese in zh-CN {rel}")


class DashboardTimelineMetadataTest(unittest.TestCase):
    def test_timeline_includes_structured_metadata_for_all_event_kinds(self) -> None:
        events = console._timeline(
            {},
            [{"started_at": "2026-01-01T00:00:01Z", "stage": "full", "argv": ["python", "solve.py"], "exit_code": 0}],
            [{"reviewed_at": "2026-01-01T00:00:02Z", "perspective": "referee", "independence_level": "L1", "verdict": "pass", "findings": 2}],
            [{"set_at": "2026-01-01T00:00:03Z", "mode": "auto", "set_by": "lead"}],
        )
        by_kind = {row["kind"]: row for row in events}
        self.assertEqual(by_kind["execution"]["stage"], "full")
        self.assertEqual(by_kind["execution"]["argv"], ["python", "solve.py"])
        self.assertEqual(by_kind["execution"]["exit_code"], 0)
        self.assertEqual(by_kind["review"]["perspective"], "referee")
        self.assertEqual(by_kind["review"]["verdict"], "pass")
        self.assertEqual(by_kind["review"]["findings"], 2)
        self.assertEqual(by_kind["mode"]["mode"], "auto")
        self.assertEqual(by_kind["mode"]["set_by"], "lead")


class DocumentationAlignmentTest(unittest.TestCase):
    def test_readme_split_and_walkthrough_counterparts_exist(self) -> None:
        readme_en = (ROOT / "README.md").read_text(encoding="utf-8")
        readme_zh = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        walkthrough_en = (ROOT / "references/usage/harness_walkthrough.en.md").read_text(encoding="utf-8")
        tutorial_en = (ROOT / "examples/user_walkthrough/README.en.md").read_text(encoding="utf-8")

        self.assertIn("README.zh-CN.md", readme_en)
        self.assertIn("references/usage/harness_walkthrough.en.md", readme_en)
        self.assertIn("README.md", readme_zh)
        self.assertIn("references/usage/harness_walkthrough.md", readme_zh)
        self.assertIn("harness_walkthrough.md", walkthrough_en)
        self.assertIn("README.md", tutorial_en)

        skill_text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---"))
        frontmatter = yaml.safe_load(skill_text.split("---", 2)[1])
        self.assertFalse(CJK_RE.search(str(frontmatter.get("description", ""))))
        lines = len(skill_text.splitlines())
        self.assertTrue(150 <= lines <= 360, f"SKILL.md has {lines} lines")


if __name__ == "__main__":
    unittest.main()
