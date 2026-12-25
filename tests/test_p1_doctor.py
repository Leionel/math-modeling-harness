"""Regression tests for the shared stage-aware capability evaluator."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import doctor_core  # noqa: E402
import harness  # noqa: E402
import mcp_server  # noqa: E402


def _dependency(name: str, status: str = "available") -> dict:
    return {
        "name": name, "kind": "python_dependency", "status": status,
        "source": "python import", "version": "test", "path": "test",
        "required_for_stages": [], "guidance": "install it",
    }


def _command(name: str, status: str = "available") -> dict:
    return {
        "name": name, "kind": "command", "status": status,
        "source": "PATH", "version": "test", "path": "test",
        "required_for_stages": [], "guidance": "configure it",
    }


class DoctorStageTest(unittest.TestCase):
    def test_cli_prints_interpreter_and_repair_for_current_dependency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="doctor cli ") as temp, patch.object(doctor_core, "probe_dependency", side_effect=lambda name: _dependency(name, "missing" if name == "yaml" else "available")), patch.object(doctor_core, "probe_command", side_effect=self._probe_command):
            output = io.StringIO()
            with redirect_stdout(output):
                code = harness.main(["doctor", "--project", temp, "--stage", "M1", "--offline"])
            self.assertEqual(code, 1)
            text = output.getvalue()
            self.assertIn(sys.executable, text)
            self.assertIn("PyYAML", text)
            self.assertIn("当前阶段缺项: yaml", text)
            self.assertNotIn("必需: latexmk", text)
            self.assertNotIn("configure it", text)
            self.assertIn(str(Path(temp).resolve()), text)
            output = io.StringIO()
            with redirect_stdout(output):
                code = harness.main(["doctor", "--project", temp, "--stage", "M1", "--json"])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(output.getvalue())["ok"])

    def test_cli_verbose_lists_later_tools_without_blocking_m1(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.object(doctor_core, "probe_dependency", side_effect=self._probe_dependency), patch.object(doctor_core, "probe_command", side_effect=self._probe_command):
            output = io.StringIO()
            with redirect_stdout(output):
                code = harness.main(["doctor", "--project", temp, "--stage", "M1", "--verbose"])
            self.assertEqual(code, 0)
            self.assertIn("后续/可选: latexmk", output.getvalue())

    def _probe_dependency(self, name: str) -> dict:
        return _dependency(name)

    def _probe_command(self, name: str) -> dict:
        return _command(name, "missing" if name in {"latexmk", "xelatex", "pdfinfo", "pdffonts", "pdftoppm"} else "available")

    def test_report_has_normalized_fields_and_does_not_block_m1_on_latex(self) -> None:
        with tempfile.TemporaryDirectory(prefix="doctor-stage-") as temp, patch.object(doctor_core, "probe_dependency", side_effect=self._probe_dependency), patch.object(doctor_core, "probe_command", side_effect=self._probe_command):
            report = doctor_core.evaluate_capabilities(Path(temp), stage="M1", repo_root=ROOT)
        self.assertTrue(report["ok"])
        self.assertEqual(report["stage"], "M1")
        self.assertEqual(report["stages"]["M1"]["status"], "ready")
        self.assertEqual(report["stages"]["W2"]["status"], "blocked")
        for capability in report["capabilities"]:
            self.assertTrue({"status", "source", "version", "path", "required_for_stages", "guidance"} <= capability.keys())

    def test_parser_and_mcp_preserve_legacy_doctor_and_add_optional_stage(self) -> None:
        parsed = harness.build_parser().parse_args(["doctor", "--stage", "W2", "--project", "."])
        self.assertEqual(parsed.stage, "W2")
        argv = mcp_server.build_argv("doctor", {"stage": "S1"}, Path("."))
        self.assertIn("--stage", argv)
        self.assertIn("S1", argv)
        legacy = mcp_server.build_argv("doctor", {}, Path("."))
        self.assertNotIn("--stage", legacy)

    def test_w2_accepts_any_supported_template_engine(self) -> None:
        def command(name: str) -> dict:
            return _command(name, "missing" if name == "xelatex" else "available")

        with tempfile.TemporaryDirectory(prefix="doctor-engine-") as temp, patch.object(doctor_core, "probe_dependency", side_effect=self._probe_dependency), patch.object(doctor_core, "probe_command", side_effect=command):
            report = doctor_core.evaluate_capabilities(Path(temp), stage="W2", repo_root=ROOT)
        self.assertTrue(report["ok"])
        self.assertEqual(report["stages"]["W2"]["status"], "ready")
        self.assertIn(["xelatex", "lualatex", "pdflatex"], report["stages"]["W2"]["alternative_capabilities"])

    def test_networkx_is_probed_as_optional_dependency(self) -> None:
        self.assertIn("networkx", doctor_core.PYTHON_DEPENDENCIES)
        with tempfile.TemporaryDirectory(prefix="doctor-nx-") as temp, patch.object(
            doctor_core,
            "probe_dependency",
            side_effect=lambda name: _dependency(name, "missing" if name == "networkx" else "available"),
        ), patch.object(doctor_core, "probe_command", side_effect=self._probe_command):
            report = doctor_core.evaluate_capabilities(Path(temp), stage="M1", repo_root=ROOT)
        self.assertTrue(report["ok"])
        self.assertIn("networkx", report["dependencies"])
        self.assertFalse(report["dependencies"]["networkx"]["available"])
        self.assertTrue(any("networkx" in warning for warning in report["warnings"]))

    def test_bilingual_lang_en_and_zh_output_with_os_hints(self) -> None:
        with tempfile.TemporaryDirectory(prefix="doctor-lang-") as temp, patch.object(
            doctor_core, "probe_dependency", side_effect=self._probe_dependency
        ), patch.object(doctor_core, "probe_command", side_effect=self._probe_command), patch.object(
            doctor_core.sys, "platform", "darwin"
        ):
            en_out = io.StringIO()
            with redirect_stdout(en_out):
                code_en = harness.main(["doctor", "--project", temp, "--stage", "M1", "--verbose", "--lang", "en"])
            self.assertEqual(code_en, 0)
            en_text = en_out.getvalue()
            self.assertIn("Stage: M1; not a Gate verdict", en_text)
            self.assertIn("Missing for stage: none", en_text)
            self.assertIn("Later/Optional: latexmk", en_text)
            self.assertIn("brew install --cask mactex", en_text)
            self.assertIn("Recheck:", en_text)
            self.assertIn("--lang en", en_text)

            zh_out = io.StringIO()
            with redirect_stdout(zh_out):
                code_zh = harness.main(["doctor", "--project", temp, "--stage", "M1", "--verbose", "--lang", "zh"])
            self.assertEqual(code_zh, 0)
            zh_text = zh_out.getvalue()
            self.assertIn("检查阶段: M1；不是 Gate 判定", zh_text)
            self.assertIn("当前阶段缺项: 无", zh_text)
            self.assertIn("后续/可选: latexmk", zh_text)
            self.assertIn("复查:", zh_text)

        self.assertEqual(doctor_core.os_install_hint("pdfinfo", platform="darwin"), "brew install poppler")
        self.assertEqual(doctor_core.os_install_hint("pdfinfo", platform="win32"), "winget install oschwartz10612.Poppler")
        self.assertEqual(doctor_core.os_install_hint("pdfinfo", platform="linux"), "sudo apt-get install poppler-utils")

    def test_recheck_command_falls_back_when_harness_not_on_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="doctor-recheck-") as temp, patch.object(
            doctor_core, "probe_dependency", side_effect=self._probe_dependency
        ), patch.object(doctor_core, "probe_command", side_effect=self._probe_command):
            report = doctor_core.evaluate_capabilities(Path(temp), stage="M1", repo_root=ROOT)

            with patch.object(doctor_core.shutil, "which", return_value=None):
                fallback_text = doctor_core.format_capability_report(report, lang="en", repo_root=ROOT)
            self.assertIn(sys.executable, fallback_text)
            self.assertIn(str(ROOT / "scripts" / "harness.py"), fallback_text)

            with patch.object(doctor_core.shutil, "which", return_value="/usr/local/bin/harness"):
                path_text = doctor_core.format_capability_report(report, lang="en", repo_root=ROOT)
            self.assertIn("Recheck: harness doctor", path_text)

    def test_fix_yes_installs_missing_packages_without_shell_and_rechecks(self) -> None:
        state = {"installed": False}

        def probe_dep(name: str) -> dict:
            if name in {"yaml", "networkx"} and not state["installed"]:
                return _dependency(name, "missing")
            return _dependency(name, "available")

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            self.assertNotIn("shell", kwargs)
            self.assertEqual(cmd, [sys.executable, "-m", "pip", "install", "PyYAML", "networkx"])
            state["installed"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory(prefix="doctor-fix-") as temp, patch.object(
            doctor_core, "probe_dependency", side_effect=probe_dep
        ), patch.object(doctor_core, "probe_command", side_effect=self._probe_command), patch.object(
            harness.subprocess, "run", side_effect=fake_run
        ) as mock_run:
            output = io.StringIO()
            with redirect_stdout(output):
                code = harness.main(["doctor", "--project", temp, "--stage", "M1", "--fix", "--yes", "--lang", "en"])
            self.assertEqual(code, 0)
            mock_run.assert_called_once()
            self.assertIn("doctor: OK", output.getvalue())

    def test_fix_prompts_and_aborts_on_decline_or_non_interactive_stdin(self) -> None:
        def probe_dep(name: str) -> dict:
            return _dependency(name, "missing" if name == "yaml" else "available")

        with tempfile.TemporaryDirectory(prefix="doctor-fix-abort-") as temp, patch.object(
            doctor_core, "probe_dependency", side_effect=probe_dep
        ), patch.object(doctor_core, "probe_command", side_effect=self._probe_command), patch.object(
            harness.subprocess, "run"
        ) as mock_run:
            non_tty = MagicMock()
            non_tty.isatty.return_value = False
            out_non_tty, err_non_tty = io.StringIO(), io.StringIO()
            with patch.object(harness.sys, "stdin", non_tty), redirect_stdout(out_non_tty), redirect_stderr(err_non_tty):
                code_non_tty = harness.main(["doctor", "--project", temp, "--stage", "M1", "--fix", "--lang", "en"])
            self.assertEqual(code_non_tty, 1)
            mock_run.assert_not_called()
            self.assertIn("not interactive", err_non_tty.getvalue())

            tty = MagicMock()
            tty.isatty.return_value = True
            out_decline = io.StringIO()
            with patch.object(harness.sys, "stdin", tty), patch("builtins.input", return_value="n"), redirect_stdout(out_decline):
                code_decline = harness.main(["doctor", "--project", temp, "--stage", "M1", "--fix", "--lang", "en"])
            self.assertEqual(code_decline, 1)
            mock_run.assert_not_called()

    def test_offline_fix_is_rejected_with_exit_code_2(self) -> None:
        with tempfile.TemporaryDirectory(prefix="doctor-offline-fix-") as temp, patch.object(
            harness.subprocess, "run"
        ) as mock_run:
            out_human = io.StringIO()
            with redirect_stdout(out_human):
                code_human = harness.main(["doctor", "--project", temp, "--offline", "--fix"])
            self.assertEqual(code_human, 2)
            mock_run.assert_not_called()
            self.assertIn("Error: --fix cannot be combined with --offline", out_human.getvalue())
            self.assertIn("Hint: ", out_human.getvalue())

            out_json = io.StringIO()
            with redirect_stdout(out_json):
                code_json = harness.main(["doctor", "--project", temp, "--offline", "--fix", "--json"])
            self.assertEqual(code_json, 2)
            payload = json.loads(out_json.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["status"], "error")


if __name__ == "__main__":
    unittest.main()
