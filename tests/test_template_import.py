#!/usr/bin/env python3
"""Regression tests for importing a complete user-provided LaTeX template."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from latex.import_user_template import (
    IGNORED_DIRECTORY_NAMES,
    _adapt_preamble,
    _body_tex,
    _copy_template_tree,
    _find_entrypoint,
    _is_usable_source,
    _replace_document_body,
    tree_hash,
)
from latex.safe_build import copy_project
from latex.template_usage import validate_template_usage


class TemplateImportTest(unittest.TestCase):
    def test_mcm_adapter_replaces_metadata_and_enters_ai_matter(self) -> None:
        template = (
            "\\documentclass[12pt]{mcmthesis}\n"
            "\\mcmsetup{problem = A, tcn = 1234567, sheet = true}\n"
            "\\title{Template title}\n"
            "\\begin{document}\nDemo body.\n\\end{document}\n"
        )
        adapted, warnings = _adapt_preamble(template, "mcm_icm")
        self.assertEqual(warnings, [])
        self.assertIn("problem = \\HarnessProblem", adapted)
        self.assertIn("tcn = \\HarnessControlNumber", adapted)
        self.assertIn("\\title{\\HarnessTitle}", adapted)
        entrypoint = _replace_document_body(adapted)
        self.assertIn("\\input{harness/metadata.tex}", entrypoint)
        self.assertIn("\\input{harness/body.tex}", entrypoint)
        self.assertNotIn("Demo body", entrypoint)
        self.assertIn("\\AImatter", _body_tex("mcm_icm"))

    def test_complete_template_tree_is_retained_and_demo_body_is_replaced(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-template-import-") as temp:
            root = Path(temp)
            template = root / "user_template"
            project = root / "project"
            template.mkdir()
            (template / "contest.cls").write_text("\\NeedsTeXFormat{LaTeX2e}\n", encoding="utf-8")
            (template / "main.tex").write_text(
                "\\documentclass{contest}\n\\title{Sample title}\n\\begin{document}\n"
                "\\maketitle\nThis is the demonstration body.\n\\end{document}\n",
                encoding="utf-8",
            )
            (template / "ref.bib").write_text("@article{demo,title={Demo}}\n", encoding="utf-8")
            (template / "fonts").mkdir()
            (template / "fonts" / "TemplateFont.otf").write_bytes(b"font")
            (template / "figures").mkdir()
            (template / "figures" / "placeholder.png").write_bytes(b"image")

            result = subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts" / "latex" / "import_user_template.py"),
                    "--project-root", str(project),
                    "--template-root", str(template),
                    "--destination", "paper",
                    "--template-id", "fixture-template",
                    "--competition-profile", "fixture",
                    "--family", "generic",
                    "--title", "Harness title",
                    "--problem", "A",
                    "--keywords", "modeling, validation",
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            payload = json.loads(result.stdout)
            self.assertTrue(payload["ok"], payload)

            imported = project / "paper"
            self.assertTrue((imported / "contest.cls").is_file())
            self.assertTrue((imported / "ref.bib").is_file())
            self.assertTrue((imported / "fonts" / "TemplateFont.otf").is_file())
            self.assertTrue((imported / "figures" / "placeholder.png").is_file())
            entrypoint = (imported / "main.tex").read_text(encoding="utf-8")
            self.assertIn("\\input{harness/metadata.tex}", entrypoint)
            self.assertIn("\\input{harness/body.tex}", entrypoint)
            self.assertNotIn("demonstration body", entrypoint)

            contract_path = imported / "template_contract.json"
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
            self.assertEqual(contract["status"], "draft")
            self.assertIn("fonts/TemplateFont.otf", contract["template_snapshot"]["asset_hashes"])
            _, errors, warnings = validate_template_usage(
                contract_path, imported, Path("main.tex"), "xelatex", require_verified=False
            )
            self.assertEqual(errors, [], errors)
            self.assertEqual(warnings, [], warnings)

            isolated = root / "isolated"
            copy_project(imported, isolated)
            self.assertTrue((isolated / "fonts" / "TemplateFont.otf").is_file())

    def test_import_rejects_symlinks_without_copying_canary(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-template-symlink-") as temp:
            base = Path(temp)
            canary = base / "outside_template_canary.txt"
            canary.write_text("CANARY_OUTSIDE_TEMPLATE_ROOT\n", encoding="utf-8")
            outside_dir = base / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "external.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nExternal\n\\end{document}\n",
                encoding="utf-8",
            )

            def run_import(template_dir: Path, project_dir: Path, *extra: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        sys.executable, str(ROOT / "scripts" / "latex" / "import_user_template.py"),
                        "--project-root", str(project_dir),
                        "--template-root", str(template_dir),
                        "--destination", "paper",
                        "--template-id", "canary-tpl",
                        "--competition-profile", "fixture",
                        "--family", "generic",
                        "--title", "Canary Test",
                        "--problem", "A",
                        "--keywords", "test",
                        *extra,
                    ],
                    cwd=ROOT,
                    text=True,
                    capture_output=True,
                    encoding="utf-8",
                    check=False,
                )

            # 1. File symlink pointing outside template root
            tpl_file = base / "user_template_file"
            tpl_file.mkdir()
            (tpl_file / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nDemo\n\\end{document}\n",
                encoding="utf-8",
            )
            (tpl_file / "leak.txt").symlink_to(Path("..") / "outside_template_canary.txt")

            proj_file = base / "project_file"
            result = run_import(tpl_file, proj_file)
            self.assertNotEqual(result.returncode, 0)
            payload = json.loads(result.stdout)
            self.assertFalse(payload["ok"])
            self.assertTrue(any("symlink" in err for err in payload["errors"]), payload)
            self.assertFalse((proj_file / "paper" / "leak.txt").exists())

            with self.assertRaises(ValueError):
                _find_entrypoint(tpl_file, None)
            with self.assertRaises(ValueError):
                _copy_template_tree(tpl_file, base / "dest_file", Path("main.tex"), force=True)
            with self.assertRaises(ValueError):
                tree_hash(tpl_file, include=_is_usable_source, ignored_dirs=IGNORED_DIRECTORY_NAMES, label="template root")

            # 2. Directory symlink pointing outside template root
            tpl_dir = base / "user_template_dir"
            tpl_dir.mkdir()
            (tpl_dir / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nDemo\n\\end{document}\n",
                encoding="utf-8",
            )
            (tpl_dir / "linked_dir").symlink_to(outside_dir)

            proj_dir = base / "project_dir"
            result_dir = run_import(tpl_dir, proj_dir, "--entrypoint", "main.tex")
            self.assertNotEqual(result_dir.returncode, 0)
            self.assertIn("symlink", result_dir.stdout)
            self.assertFalse((proj_dir / "paper").exists())

            # 3. Symlinked explicit --entrypoint (direct file symlink and via symlinked subdirectory)
            tpl_entry = base / "user_template_entry"
            tpl_entry.mkdir()
            (tpl_entry / "main.tex").symlink_to(outside_dir / "external.tex")
            proj_entry = base / "project_entry"
            result_entry = run_import(tpl_entry, proj_entry, "--entrypoint", "main.tex")
            self.assertNotEqual(result_entry.returncode, 0)
            self.assertIn("symlink", result_entry.stdout)
            with self.assertRaises(ValueError):
                _find_entrypoint(tpl_entry, "main.tex")

            tpl_subentry = base / "user_template_subentry"
            tpl_subentry.mkdir()
            (tpl_subentry / "sub").symlink_to(outside_dir)
            with self.assertRaises(ValueError):
                _find_entrypoint(tpl_subentry, "sub/external.tex")

            # 4. Broken symlink and internal relative symlink
            tpl_broken = base / "user_template_broken"
            tpl_broken.mkdir()
            (tpl_broken / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nDemo\n\\end{document}\n",
                encoding="utf-8",
            )
            (tpl_broken / "dangling.txt").symlink_to("missing.txt")
            with self.assertRaises(ValueError):
                _copy_template_tree(tpl_broken, base / "dest_broken", Path("main.tex"), force=True)

            (tpl_broken / "dangling.txt").unlink()
            (tpl_broken / "alias.tex").symlink_to("main.tex")
            with self.assertRaises(ValueError):
                tree_hash(tpl_broken, include=_is_usable_source, ignored_dirs=IGNORED_DIRECTORY_NAMES, label="template root")

            # 5. Legitimate .git directory internals are skipped without false failure
            tpl_git = base / "user_template_git"
            (tpl_git / ".git").mkdir(parents=True)
            (tpl_git / ".git" / "internal_link").symlink_to(canary)
            (tpl_git / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nDemo\n\\end{document}\n",
                encoding="utf-8",
            )
            proj_git = base / "project_git"
            result_git = run_import(tpl_git, proj_git)
            self.assertEqual(result_git.returncode, 0, result_git.stdout + result_git.stderr)
            self.assertTrue((proj_git / "paper" / "main.tex").is_file())
            self.assertFalse((proj_git / "paper" / ".git").exists())


if __name__ == "__main__":
    unittest.main()
