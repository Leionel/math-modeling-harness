from __future__ import annotations

import re
import sys
import unittest
from argparse import _SubParsersAction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import harness  # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")


def _int(pattern: str) -> int:
    match = re.search(pattern, README)
    assert match, f"README no longer states: {pattern}"
    return int(match.group(1))


def _top_level_commands() -> list[str]:
    for action in harness.build_parser()._actions:
        if isinstance(action, _SubParsersAction):
            return sorted(action.choices)
    raise AssertionError("harness parser has no subcommands")


def _prepare_stage_choices() -> set[str]:
    for action in harness.build_parser()._actions:
        if isinstance(action, _SubParsersAction):
            prepare_parser = action.choices["prepare"]
            for sub_action in prepare_parser._actions:
                if sub_action.dest == "stage" and sub_action.choices is not None:
                    return set(sub_action.choices)
    raise AssertionError("harness prepare parser has no stage choices")


class ReadmeClaimTest(unittest.TestCase):
    """The front-page counts are claims, so they are checked like claims."""

    def test_schema_count(self) -> None:
        self.assertEqual(
            _int(r"\[!\[schemas: (\d+)\]"),
            len(list((ROOT / "schemas").glob("*.schema.json"))),
        )

    def test_cli_command_count(self) -> None:
        self.assertEqual(_int(r"harness CLI — (\d+) commands"), len(_top_level_commands()))

    def test_mcp_tool_surface_counts(self) -> None:
        from mcp_server import MUTATING_TOOL_NAMES, tool_surface

        self.assertEqual(_int(r"(\d+) read-only tools"), len(tool_surface(False)))
        self.assertEqual(_int(r"(\d+) opt-in mutating tool"), len(MUTATING_TOOL_NAMES))
        self.assertEqual(tool_surface(True), sorted(set(tool_surface(False)) | set(MUTATING_TOOL_NAMES)))

    def test_poster_image_exists(self) -> None:
        match = re.search(r"!\[[^\]]*\]\((assets/[^)]+)\)", README)
        self.assertIsNotNone(match, "README must embed the poster from assets/")
        self.assertTrue((ROOT / match.group(1)).is_file(), match.group(1))

    def test_documented_prepare_stages_are_valid(self) -> None:
        valid_stages = _prepare_stage_choices()
        pattern = re.compile(r"\bprepare\s+([A-Za-z0-9_-]+)\b")
        for rel_path in ("README.md", "SKILL.md"):
            text = (ROOT / rel_path).read_text(encoding="utf-8")
            stages = pattern.findall(text)
            self.assertTrue(stages, f"{rel_path} should document at least one prepare stage")
            for stage in stages:
                with self.subTest(file=rel_path, stage=stage):
                    self.assertIn(stage, valid_stages)

    def test_repo_metadata_and_docs_have_no_stale_names_or_personal_paths(self) -> None:
        self.assertIn(
            "https://github.com/Leionel/math-modeling-harness/actions/workflows/ci.yml",
            README,
        )
        forbidden = (
            "Leionel/math-model-skill",
            "math-modeling-skill-sion",
            "随便做做",
        )
        for rel_path in (
            "README.md",
            "SKILL.md",
            "pyproject.toml",
            "agents/openai.yaml",
            "integration/dsh/README.md",
        ):
            text = (ROOT / rel_path).read_text(encoding="utf-8")
            for token in forbidden:
                with self.subTest(file=rel_path, forbidden=token):
                    self.assertNotIn(token, text)


if __name__ == "__main__":
    unittest.main()
