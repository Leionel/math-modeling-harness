#!/usr/bin/env python3
"""Unit and CLI tests for shared LaTeX helpers and vendor project initializers."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from latex import _common as latex_common  # noqa: E402
from latex import init_cumcm_project, init_mcm_project  # noqa: E402
from latex.import_user_template import (  # noqa: E402
    _adapt_preamble,
    _body_tex,
    _is_usable_source,
    _replace_document_body,
)
from latex.safe_build import SOURCE_EXTENSIONS as SAFE_BUILD_EXTENSIONS  # noqa: E402
from latex.safe_build import copy_project, tree_hash as safe_build_tree_hash  # noqa: E402


def _git_init_and_commit(repo_dir: Path, filename: str, content: str) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True, text=True)
    subprocess.run(["git", "add", filename], cwd=repo_dir, check=True, capture_output=True, text=True)
    subprocess.run(["git", "commit", "-m", "fixture"], cwd=repo_dir, check=True, capture_output=True, text=True)
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_dir, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


class LatexCommonHelpersTest(unittest.TestCase):
    def test_reexports_and_public_symbols(self) -> None:
        self.assertEqual(len(latex_common.SOURCE_EXTENSIONS), 45)
        self.assertIs(SAFE_BUILD_EXTENSIONS, latex_common.SOURCE_EXTENSIONS)
        self.assertIs(safe_build_tree_hash, latex_common.tree_hash)
        self.assertTrue(callable(copy_project))
        self.assertTrue(callable(_adapt_preamble))
        self.assertTrue(callable(_body_tex))
        self.assertTrue(callable(_replace_document_body))

    def test_latex_escape_escapes_all_ten_special_characters(self) -> None:
        raw = r"\&%$#_{}~^ plain 中文"
        expected = (
            r"\textbackslash{}\&\%\$\#\_\{\}\textasciitilde{}\textasciicircum{} plain 中文"
        )
        self.assertEqual(latex_common.latex_escape(raw), expected)

    def test_write_new_and_copy_new_enforce_overwrite_guard(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latex-common-io-") as temp:
            root = Path(temp)
            target = root / "nested" / "file.tex"
            latex_common.write_new(target, "first\n", force=False)
            self.assertEqual(target.read_text(encoding="utf-8"), "first\n")

            with self.assertRaisesRegex(FileExistsError, r"refusing to overwrite existing file: .+; pass --force"):
                latex_common.write_new(target, "second\n", force=False)

            latex_common.write_new(target, "second\n", force=True)
            self.assertEqual(target.read_text(encoding="utf-8"), "second\n")

            src = root / "src.cls"
            src.write_text("class-v1\n", encoding="utf-8")
            copied = root / "out" / "sub" / "dest.cls"
            latex_common.copy_new(src, copied, force=False)
            self.assertEqual(copied.read_text(encoding="utf-8"), "class-v1\n")

            src.write_text("class-v2\n", encoding="utf-8")
            with self.assertRaisesRegex(FileExistsError, r"refusing to overwrite existing file: .+; pass --force"):
                latex_common.copy_new(src, copied, force=False)

            latex_common.copy_new(src, copied, force=True)
            self.assertEqual(copied.read_text(encoding="utf-8"), "class-v2\n")

    def test_tree_hash_encoding_default_git_exclusion_and_custom_filter(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latex-common-hash-") as temp:
            root = Path(temp)
            (root / "a.tex").write_bytes(b"alpha")
            (root / "sub").mkdir()
            (root / "sub" / "b.bib").write_bytes(b"beta")
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main\n")
            (root / "ignored.aux").write_bytes(b"aux-data")

            # Verify exact length-prefixed SHA-256 byte format for default filter (excludes .git only)
            expected_default = hashlib.sha256()
            for rel_str, payload in (
                ("a.tex", b"alpha"),
                ("ignored.aux", b"aux-data"),
                ("sub/b.bib", b"beta"),
            ):
                encoded = rel_str.encode("utf-8")
                expected_default.update(len(encoded).to_bytes(4, "big"))
                expected_default.update(encoded)
                expected_default.update(hashlib.sha256(payload).digest())
            self.assertEqual(latex_common.tree_hash(root), expected_default.hexdigest())

            # Verify custom predicate filter (_is_usable_source excludes .aux as well as .git)
            expected_usable = hashlib.sha256()
            for rel_str, payload in (("a.tex", b"alpha"), ("sub/b.bib", b"beta")):
                encoded = rel_str.encode("utf-8")
                expected_usable.update(len(encoded).to_bytes(4, "big"))
                expected_usable.update(encoded)
                expected_usable.update(hashlib.sha256(payload).digest())
            self.assertEqual(
                latex_common.tree_hash(root, include=_is_usable_source),
                expected_usable.hexdigest(),
            )


class VendorProjectInitTest(unittest.TestCase):
    def _make_skeleton(self, skeleton_dir: Path) -> None:
        skeleton_dir.mkdir(parents=True, exist_ok=True)
        (skeleton_dir / "main.tex").write_text("\\documentclass{demo}\n\\begin{document}\n\\end{document}\n", encoding="utf-8")
        (skeleton_dir / "template_contract.json").write_text('{"schema_version": "1.0"}\n', encoding="utf-8")

    def test_init_vendor_project_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latex-vendor-err-") as temp:
            root = Path(temp) / "project"
            root.mkdir()
            skeleton = Path(temp) / "skeleton"
            self._make_skeleton(skeleton)
            vendor = Path(temp) / "vendor"
            vendor.mkdir()

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = latex_common.init_vendor_project(
                    project_root=root,
                    destination="../outside",
                    vendor_root=vendor,
                    skeleton_root=skeleton,
                    vendor_name="DemoClass",
                    class_filename="demo.cls",
                    pinned_commit="deadbeef",
                    problem="Z",
                    files={"metadata.tex": "% meta\n"},
                )
            self.assertEqual(rc, 1)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])
            self.assertIn("destination must stay inside project_root", payload["errors"])
            self.assertIn(
                "vendor DemoClass class is unavailable; run vendor/clone_templates.ps1 first",
                payload["errors"],
            )
            self.assertIn("problem must be one letter A-F", payload["errors"])

    def test_init_vendor_project_commit_mismatch_and_dtx_hook(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latex-vendor-dtx-") as temp:
            root = Path(temp) / "project"
            root.mkdir()
            skeleton = Path(temp) / "skeleton"
            self._make_skeleton(skeleton)
            vendor = Path(temp) / "vendor"
            actual_commit = _git_init_and_commit(vendor, "mcmthesis.dtx", "% dtx source\n")

            real_run = subprocess.run

            def fake_run(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
                if cmd and cmd[0] == "xetex":
                    (vendor / "mcmthesis.cls").write_text("% generated from dtx\n", encoding="utf-8")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return real_run(cmd, *args, **kwargs)  # type: ignore[arg-type]

            # Wrong pinned commit after dtx generates the .cls file
            buf = io.StringIO()
            with patch("latex._common.subprocess.run", side_effect=fake_run), redirect_stdout(buf):
                rc = latex_common.init_vendor_project(
                    project_root=root,
                    destination="paper",
                    vendor_root=vendor,
                    skeleton_root=skeleton,
                    vendor_name="mcmthesis",
                    class_filename="mcmthesis.cls",
                    dtx_filename="mcmthesis.dtx",
                    pinned_commit="0" * 40,
                    problem="A",
                    files={"metadata.tex": "% meta\n"},
                )
            self.assertEqual(rc, 1)
            payload = json.loads(buf.getvalue())
            self.assertTrue((vendor / "mcmthesis.cls").is_file())
            self.assertEqual(
                payload["errors"],
                [f"vendor mcmthesis must be pinned to {'0' * 40}; got {actual_commit}"],
            )

            # Matching commit succeeds and respects overwrite guard
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = latex_common.init_vendor_project(
                    project_root=root,
                    destination="paper",
                    vendor_root=vendor,
                    skeleton_root=skeleton,
                    vendor_name="mcmthesis",
                    class_filename="mcmthesis.cls",
                    dtx_filename="mcmthesis.dtx",
                    pinned_commit=actual_commit,
                    problem="b",
                    files={"metadata.tex": "% meta\n", "sections/body.tex": "% body\n"},
                    force=False,
                )
            self.assertEqual(rc, 0)
            ok_payload = json.loads(buf.getvalue())
            self.assertEqual(
                ok_payload,
                {
                    "ok": True,
                    "destination": "paper",
                    "entrypoint": "paper/main.tex",
                    "template_contract": "paper/template_contract.json",
                    "source_commit": actual_commit,
                },
            )

            # Second run without --force fails cleanly
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = latex_common.init_vendor_project(
                    project_root=root,
                    destination="paper",
                    vendor_root=vendor,
                    skeleton_root=skeleton,
                    vendor_name="mcmthesis",
                    class_filename="mcmthesis.cls",
                    pinned_commit=actual_commit,
                    problem="B",
                    files={"metadata.tex": "% updated\n"},
                    force=False,
                )
            self.assertEqual(rc, 1)
            err_payload = json.loads(buf.getvalue())
            self.assertFalse(err_payload["ok"])
            self.assertIn("refusing to overwrite existing file", err_payload["errors"][0])

            # Second run with --force succeeds
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = latex_common.init_vendor_project(
                    project_root=root,
                    destination="paper",
                    vendor_root=vendor,
                    skeleton_root=skeleton,
                    vendor_name="mcmthesis",
                    class_filename="mcmthesis.cls",
                    pinned_commit=actual_commit,
                    problem="B",
                    files={"metadata.tex": "% updated\n"},
                    force=True,
                )
            self.assertEqual(rc, 0)
            self.assertEqual((root / "paper" / "metadata.tex").read_text(encoding="utf-8"), "% updated\n")

    def test_cumcm_and_mcm_cli_wrappers_scaffold_escaped_projects(self) -> None:
        with tempfile.TemporaryDirectory(prefix="latex-cli-wrappers-") as temp:
            root = Path(temp) / "project"
            root.mkdir()
            cumcm_vendor = Path(temp) / "cumcm_vendor"
            cumcm_commit = _git_init_and_commit(cumcm_vendor, "cumcmthesis.cls", "% cumcm cls\n")
            mcm_vendor = Path(temp) / "mcm_vendor"
            mcm_commit = _git_init_and_commit(mcm_vendor, "mcmthesis.cls", "% mcm cls\n")

            # Exercise init_cumcm_project.main() with patched PINNED_COMMIT
            buf = io.StringIO()
            with (
                patch.object(init_cumcm_project, "PINNED_COMMIT", cumcm_commit),
                patch.object(
                    sys,
                    "argv",
                    [
                        "init_cumcm_project.py",
                        "--project-root", str(root),
                        "--vendor-root", str(cumcm_vendor),
                        "--destination", "cumcm_paper",
                        "--title", "A & B 100%",
                        "--problem", "c",
                        "--keywords", "opt_1; model#2",
                        "--year", "2026",
                        "--month", "9",
                        "--day", "4",
                    ],
                ),
                redirect_stdout(buf),
            ):
                rc = init_cumcm_project.main()
            self.assertEqual(rc, 0, buf.getvalue())
            cumcm_out = json.loads(buf.getvalue())
            self.assertTrue(cumcm_out["ok"])
            self.assertEqual(cumcm_out["source_commit"], cumcm_commit)
            cumcm_meta = (root / "cumcm_paper" / "metadata.tex").read_text(encoding="utf-8")
            self.assertIn(r"\title{A \& B 100\%}", cumcm_meta)
            self.assertIn(r"\tihao{C}", cumcm_meta)
            self.assertIn(r"\newcommand{\PaperKeywords}{opt\_1\quad model\#2}", cumcm_meta)
            self.assertTrue((root / "cumcm_paper" / "sections" / "abstract.tex").is_file())
            self.assertTrue((root / "cumcm_paper" / "sections" / "body.tex").is_file())
            self.assertFalse((root / "cumcm_paper" / "sections" / "ai_report.tex").exists())

            # Exercise init_mcm_project.main() with patched PINNED_COMMIT
            buf = io.StringIO()
            with (
                patch.object(init_mcm_project, "PINNED_COMMIT", mcm_commit),
                patch.object(
                    sys,
                    "argv",
                    [
                        "init_mcm_project.py",
                        "--project-root", str(root),
                        "--vendor-root", str(mcm_vendor),
                        "--destination", "mcm_paper",
                        "--title", "Cost $50_a",
                        "--problem", "d",
                        "--control-number", "2601234",
                        "--keywords", "graph; flow, opt_2",
                    ],
                ),
                redirect_stdout(buf),
            ):
                rc = init_mcm_project.main()
            self.assertEqual(rc, 0, buf.getvalue())
            mcm_out = json.loads(buf.getvalue())
            self.assertTrue(mcm_out["ok"])
            self.assertEqual(mcm_out["source_commit"], mcm_commit)
            mcm_meta = (root / "mcm_paper" / "metadata.tex").read_text(encoding="utf-8")
            self.assertIn(r"\title{Cost \$50\_a}", mcm_meta)
            self.assertIn(r"\newcommand{\ProblemLetter}{D}", mcm_meta)
            self.assertIn(r"\newcommand{\ControlNumber}{2601234}", mcm_meta)
            self.assertIn(r"\newcommand{\PaperKeywords}{graph, flow, opt\_2}", mcm_meta)
            self.assertTrue((root / "mcm_paper" / "sections" / "abstract.tex").is_file())
            self.assertTrue((root / "mcm_paper" / "sections" / "body.tex").is_file())
            self.assertTrue((root / "mcm_paper" / "sections" / "ai_report.tex").is_file())


if __name__ == "__main__":
    unittest.main()
