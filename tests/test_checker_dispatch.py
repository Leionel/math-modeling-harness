from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
for _directory in (SCRIPTS_DIR, SCRIPTS_DIR / "qa"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

import checker_dispatch
import runtime
from qa import run_deterministic_qa
from v2_gate_runtime import _v2_run_checker

VOLATILE_KEYS = {"generated_at", "recorded_at"}
TEMP_REPORT_RE = re.compile(r"v2-(?:deterministic-qa|s1)-[A-Za-z0-9_-]+\.json")


def stable(value: Any) -> Any:
    """Drop volatile timestamps and random temp filenames for deterministic comparison."""

    if isinstance(value, dict):
        return {key: stable(item) for key, item in value.items() if key not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [stable(item) for item in value]
    if isinstance(value, str):
        return TEMP_REPORT_RE.sub("v2-temp-report.json", value)
    return value


class _DummyState:
    def __init__(self, root: Path) -> None:
        self.root = root


class CheckerDispatchDemoEquivalenceTest(unittest.TestCase):
    """Verify functional equivalence and zero child spawns on the end-to-end demo fixture."""

    _temp: tempfile.TemporaryDirectory[str]
    project: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls._temp = tempfile.TemporaryDirectory(prefix="checker-dispatch-demo-")
        cls.project = Path(cls._temp.name)
        demo = subprocess.run(
            [
                sys.executable,
                str(ROOT / "examples" / "end_to_end" / "run_demo.py"),
                "--out",
                str(cls.project),
                "--quiet",
                "--skip-probes",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if demo.returncode != 0:
            cls._temp.cleanup()
            raise RuntimeError(f"Failed to build demo fixture: {demo.stdout}\n{demo.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temp.cleanup()

    def test_get_state_matches_subprocess_fallback(self) -> None:
        in_proc = runtime.get_state(self.project)
        with mock.patch.dict(os.environ, {checker_dispatch.SUBPROCESS_MODE_ENV: "1"}):
            sub_proc = runtime.get_state(self.project)
        self.assertEqual(in_proc.exit_code, sub_proc.exit_code)
        self.assertEqual(stable(in_proc.payload), stable(sub_proc.payload))

    def test_all_gates_match_subprocess_fallback(self) -> None:
        for gate in ("M1", "P1", "P2", "W1", "W2", "S1"):
            with self.subTest(gate=gate):
                in_proc = runtime.check_gate(self.project, gate)
                with mock.patch.dict(os.environ, {checker_dispatch.SUBPROCESS_MODE_ENV: "1"}):
                    sub_proc = runtime.check_gate(self.project, gate)
                self.assertEqual(in_proc.exit_code, sub_proc.exit_code)
                self.assertEqual(in_proc.payload.get("ok"), sub_proc.payload.get("ok"))
                self.assertEqual(in_proc.payload.get("errors"), sub_proc.payload.get("errors"))
                self.assertEqual(in_proc.payload.get("warnings"), sub_proc.payload.get("warnings"))
                self.assertEqual(stable(in_proc.payload), stable(sub_proc.payload))

    def test_zero_subprocesses_spawned_for_get_state_and_w2(self) -> None:
        with mock.patch("subprocess.run", wraps=subprocess.run) as tracked:
            state_view = runtime.get_state(self.project)
            self.assertEqual(state_view.exit_code, 0)
            self.assertEqual(tracked.call_count, 0, f"Unexpected subprocesses in get_state: {tracked.call_args_list}")

            w2_view = runtime.check_gate(self.project, "W2")
            self.assertEqual(w2_view.exit_code, 0)
            self.assertEqual(tracked.call_count, 0, f"Unexpected subprocesses in check_gate(W2): {tracked.call_args_list}")

    def test_debug_env_flag_forces_subprocess_mode(self) -> None:
        with (
            mock.patch.dict(os.environ, {checker_dispatch.SUBPROCESS_MODE_ENV: "1"}),
            mock.patch("subprocess.run", wraps=subprocess.run) as tracked,
        ):
            w2_view = runtime.check_gate(self.project, "W2")
            self.assertEqual(w2_view.exit_code, 0)
            self.assertGreater(tracked.call_count, 0)


class CheckerDispatchUnitAndErrorPathTest(unittest.TestCase):
    """Verify error paths, SystemExit normalization, fallbacks, and thread isolation."""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="checker-dispatch-unit-")
        self.root = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_all_registered_checkers_exist_and_expose_main(self) -> None:
        self.assertEqual(len(checker_dispatch.REGISTERED_CHECKERS), 30)
        for path, module_name in checker_dispatch.REGISTERED_CHECKERS.items():
            self.assertTrue(path.is_file(), f"Missing registered checker script: {path}")
            module = checker_dispatch._load_checker_module(path, module_name)
            self.assertTrue(callable(getattr(module, "main", None)), f"Missing main() in {module_name}")

    def test_invalid_cli_flags_match_subprocess_in_v2_and_qa(self) -> None:
        script = str(SCRIPTS_DIR / "qa" / "check_units.py")
        bad_args = [script, "--definitely-invalid-flag"]

        in_ev: dict[str, Any] = {}
        in_err: list[str] = []
        in_ok = _v2_run_checker(_DummyState(self.root), "check_units", bad_args, in_ev, in_err)

        sub_ev: dict[str, Any] = {}
        sub_err: list[str] = []
        with mock.patch.dict(os.environ, {checker_dispatch.SUBPROCESS_MODE_ENV: "1"}):
            sub_ok = _v2_run_checker(_DummyState(self.root), "check_units", bad_args, sub_ev, sub_err)

        self.assertFalse(in_ok)
        self.assertEqual(in_ok, sub_ok)
        self.assertEqual(in_err, sub_err)
        self.assertEqual(set(in_ev["checkers"][0].keys()), {"label", "exit_code", "report", "stdout", "stderr"})
        self.assertEqual(in_ev["checkers"][0]["exit_code"], 2)
        self.assertEqual(in_ev, sub_ev)

        cmd = [sys.executable, *bad_args]
        in_qa = run_deterministic_qa.run_check("units", cmd)
        with mock.patch.dict(os.environ, {checker_dispatch.SUBPROCESS_MODE_ENV: "1"}):
            sub_qa = run_deterministic_qa.run_check("units", cmd)
        self.assertEqual(set(in_qa.keys()), {"label", "ok", "exit_code", "report", "stderr"})
        self.assertEqual(in_qa["exit_code"], 2)
        self.assertFalse(in_qa["ok"])
        self.assertEqual(in_qa, sub_qa)

    def test_nonzero_checker_exit_matches_subprocess_in_v2_and_qa(self) -> None:
        script = str(SCRIPTS_DIR / "qa" / "check_units.py")
        missing_args = [
            script,
            "--project-root",
            str(self.root),
            "--model-contract",
            str(self.root / "missing_contract.json"),
            "--strict",
        ]

        in_ev: dict[str, Any] = {}
        in_err: list[str] = []
        in_ok = _v2_run_checker(_DummyState(self.root), "check_units", missing_args, in_ev, in_err)

        sub_ev: dict[str, Any] = {}
        sub_err: list[str] = []
        with mock.patch.dict(os.environ, {checker_dispatch.SUBPROCESS_MODE_ENV: "1"}):
            sub_ok = _v2_run_checker(_DummyState(self.root), "check_units", missing_args, sub_ev, sub_err)

        self.assertFalse(in_ok)
        self.assertEqual(in_ok, sub_ok)
        self.assertEqual(in_err, sub_err)
        self.assertNotEqual(in_ev["checkers"][0]["exit_code"], 0)
        self.assertEqual(in_ev, sub_ev)

        cmd = [sys.executable, *missing_args]
        in_qa = run_deterministic_qa.run_check("units", cmd)
        with mock.patch.dict(os.environ, {checker_dispatch.SUBPROCESS_MODE_ENV: "1"}):
            sub_qa = run_deterministic_qa.run_check("units", cmd)
        self.assertFalse(in_qa["ok"])
        self.assertEqual(in_qa, sub_qa)

    def test_non_json_stdout_matches_subprocess_in_v2_and_qa(self) -> None:
        fake_script = self.root / "fake_non_json_checker.py"
        fake_script.write_text(
            "import sys\nprint('plain text failure output')\nprint('some warning', file=sys.stderr)\nraise SystemExit(1)\n",
            encoding="utf-8",
        )
        fake_module = types.ModuleType("fake_non_json_checker")

        def _fake_main(argv: list[str] | None = None) -> int:
            print("plain text failure output")
            print("some warning", file=sys.stderr)
            return 1

        fake_module.main = _fake_main  # type: ignore[attr-defined]
        resolved = fake_script.resolve()

        with (
            mock.patch.dict(checker_dispatch.REGISTERED_CHECKERS, {resolved: "fake_non_json_checker"}),
            mock.patch.dict(checker_dispatch._MODULE_CACHE, {resolved: fake_module}),
        ):
            in_ev: dict[str, Any] = {}
            in_err: list[str] = []
            in_ok = _v2_run_checker(_DummyState(self.root), "fake", [str(fake_script)], in_ev, in_err)
            in_qa = run_deterministic_qa.run_check("fake", [sys.executable, str(fake_script)])

        sub_ev: dict[str, Any] = {}
        sub_err: list[str] = []
        sub_ok = _v2_run_checker(_DummyState(self.root), "fake", [str(fake_script)], sub_ev, sub_err)
        sub_qa = run_deterministic_qa.run_check("fake", [sys.executable, str(fake_script)])

        self.assertFalse(in_ok)
        self.assertEqual(in_ok, sub_ok)
        self.assertEqual(in_err, sub_err)
        self.assertEqual(in_ev, sub_ev)
        self.assertEqual(in_qa, sub_qa)

    def test_system_exit_payload_normalization(self) -> None:
        fake_script = (self.root / "fake_exit_checker.py").resolve()
        cases = [
            (None, 0, ""),
            (0, 0, ""),
            (3, 3, ""),
            ("boom message", 1, "boom message\n"),
        ]
        for payload, expected_code, expected_stderr in cases:
            with self.subTest(payload=payload):
                mod = types.ModuleType("fake_exit_checker")

                def _main(argv: list[str] | None = None, *, _p: Any = payload) -> int:
                    raise SystemExit(_p)

                mod.main = _main  # type: ignore[attr-defined]
                with (
                    mock.patch.dict(checker_dispatch.REGISTERED_CHECKERS, {fake_script: "fake_exit_checker"}),
                    mock.patch.dict(checker_dispatch._MODULE_CACHE, {fake_script: mod}),
                ):
                    result = checker_dispatch.run_checker_command([sys.executable, str(fake_script)])
                self.assertTrue(result.in_process)
                self.assertEqual(result.returncode, expected_code)
                self.assertEqual(result.stderr, expected_stderr)

    def test_unregistered_script_falls_back_to_subprocess(self) -> None:
        script = self.root / "unregistered.py"
        script.write_text('import json; print(json.dumps({"ok": True}))\n', encoding="utf-8")
        result = checker_dispatch.run_checker_command([sys.executable, str(script)])
        self.assertFalse(result.in_process)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), '{"ok": true}')

    def test_concurrent_threads_do_not_mix_stdout_or_stderr(self) -> None:
        fake_script = (self.root / "fake_thread_checker.py").resolve()
        mod = types.ModuleType("fake_thread_checker")

        def _main(argv: list[str] | None = None) -> int:
            token = argv[0] if argv else "missing"
            for idx in range(10):
                print(f"OUT:{token}:{idx}")
                print(f"ERR:{token}:{idx}", file=sys.stderr)
            return 0

        mod.main = _main  # type: ignore[attr-defined]
        results: dict[str, checker_dispatch.DispatchResult] = {}
        errors: list[BaseException] = []

        def _worker(token: str) -> None:
            try:
                results[token] = checker_dispatch.run_checker_command([sys.executable, str(fake_script), token])
            except (RuntimeError, ValueError, OSError, AssertionError) as exc:  # pragma: no cover
                errors.append(exc)

        with (
            mock.patch.dict(checker_dispatch.REGISTERED_CHECKERS, {fake_script: "fake_thread_checker"}),
            mock.patch.dict(checker_dispatch._MODULE_CACHE, {fake_script: mod}),
        ):
            threads = [threading.Thread(target=_worker, args=(f"t{i}",)) for i in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        for token, result in results.items():
            self.assertTrue(result.in_process)
            self.assertEqual(result.stdout.splitlines(), [f"OUT:{token}:{idx}" for idx in range(10)])
            self.assertEqual(result.stderr.splitlines(), [f"ERR:{token}:{idx}" for idx in range(10)])

    def test_standalone_cli_execution_preserved(self) -> None:
        script = SCRIPTS_DIR / "qa" / "check_units.py"
        completed = subprocess.run(
            [sys.executable, str(script), "--help"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("--model-contract", completed.stdout)


if __name__ == "__main__":
    unittest.main()
