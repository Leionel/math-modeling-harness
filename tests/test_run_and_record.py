from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from qa.validate_contracts import _validate_document  # noqa: E402


class RunAndRecordTest(unittest.TestCase):
    def _run(self, *args: str, cwd: Path):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "run_and_record.py"), *args],
            cwd=str(cwd), text=True, capture_output=True, encoding="utf-8", check=False,
        )

    def test_success_and_failure_receipts_with_index(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-") as temp:
            project = Path(temp)
            (project / "input.txt").write_text("demand\n", encoding="utf-8")

            ok = self._run(
                "--run-id", "run-001", "--stage", "full",
                "--receipt", "reports/receipt_ok.json", "--index", "reports/run_index.json",
                "--selected", "--selection-policy", "first successful full run is selected",
                "--input", "input.txt", "--output-artifact", "results/out.txt", "--note", "baseline full run",
                "--", sys.executable, "-c",
                "from pathlib import Path; Path('results').mkdir(exist_ok=True); Path('results/out.txt').write_text('42\\n', encoding='utf-8')",
                cwd=project,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr[-800:])
            receipt = json.loads((project / "reports" / "receipt_ok.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["exit_code"], 0)
            self.assertEqual(receipt["argv"][0], sys.executable)
            self.assertEqual(receipt["output_refs"][0]["existed_before"], False)
            _, schema_errors, _ = _validate_document(
                project / "reports" / "receipt_ok.json", ROOT / "schemas" / "command_receipt.schema.json"
            )
            self.assertEqual(schema_errors, [])

            fail = self._run(
                "--run-id", "run-001", "--stage", "full",
                "--receipt", "reports/receipt_fail.json", "--index", "reports/run_index.json",
                "--selection-policy", "first successful full run is selected",
                "--note", "failed tuning run, kept for audit",
                "--", sys.executable, "-c", "import sys; sys.exit(3)",
                cwd=project,
            )
            self.assertEqual(fail.returncode, 3)
            failed_receipt = json.loads((project / "reports" / "receipt_fail.json").read_text(encoding="utf-8"))
            self.assertEqual(failed_receipt["exit_code"], 3)

            index = json.loads((project / "reports" / "run_index.json").read_text(encoding="utf-8"))
            self.assertEqual(len(index["runs"]), 2)
            self.assertEqual([r["exit_code"] for r in index["runs"]], [0, 3])
            self.assertEqual([r["selected"] for r in index["runs"]], [True, False])
            _, index_errors, _ = _validate_document(
                project / "reports" / "run_index.json", ROOT / "schemas" / "run_index.schema.json"
            )
            self.assertEqual(index_errors, [])

    def test_missing_declared_output_is_reported_not_swallowed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-missing-") as temp:
            project = Path(temp)
            result = self._run(
                "--run-id", "run-002", "--stage", "smoke",
                "--receipt", "reports/receipt.json",
                "--output-artifact", "results/never_created.txt",
                "--", sys.executable, "-c", "print('ran fine')",
                cwd=project,
            )
            self.assertEqual(result.returncode, 3)
            self.assertIn("was not produced", result.stdout)

    def test_mutable_outputs_and_control_files_cannot_escape_project_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-boundary-") as temp:
            base = Path(temp)
            project = base / "project"
            project.mkdir()
            outside = base / "outside.json"
            cases = (
                ("--receipt", str(outside)),
                ("--index", str(outside)),
                ("--output-artifact", str(outside)),
            )
            for option, target in cases:
                with self.subTest(option=option):
                    marker = project / f"ran-{option[2:]}.txt"
                    args = [
                        "--run-id", "run-boundary", "--stage", "full", "--v2",
                        "--receipt", f"reports/{option[2:]}.json",
                    ]
                    args.extend([option, target])
                    args.extend([
                        "--", sys.executable, "-c",
                        f"from pathlib import Path; Path(r'{marker}').write_text('ran', encoding='utf-8')",
                    ])
                    result = self._run(*args, cwd=project)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("inside the project root", result.stdout)
                    self.assertFalse(marker.exists(), result.stdout + result.stderr)
            self.assertFalse(outside.exists())

    def test_existing_v1_receipt_is_rejected_before_child_runs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-immutable-") as temp:
            project = Path(temp)
            receipt = project / "reports" / "receipt.json"
            receipt.parent.mkdir()
            receipt.write_text("{}\n", encoding="utf-8")
            marker = project / "ran.txt"
            result = self._run(
                "--run-id", "run-immutable", "--stage", "full",
                "--receipt", "reports/receipt.json",
                "--", sys.executable, "-c",
                "from pathlib import Path; Path('ran.txt').write_text('ran', encoding='utf-8')",
                cwd=project,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("refusing to overwrite immutable receipt", result.stdout)
            self.assertFalse(marker.exists())

    def test_invalid_supersession_is_rejected_before_child_runs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-supersession-") as temp:
            project = Path(temp)
            marker = project / "ran.txt"
            result = self._run(
                "--run-id", "run-1", "--stage", "freeze", "--v2",
                "--receipt", "receipts/new.json", "--supersedes-receipt", "REC-missing",
                "--", sys.executable, "-c",
                "from pathlib import Path; Path('ran.txt').write_text('ran', encoding='utf-8')",
                cwd=project,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("does not exist", result.stdout)
            self.assertFalse(marker.exists())
            self.assertFalse((project / "receipts" / "new.json").exists())

    def test_v2_timeout_records_failure_without_child_exit_code(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-timeout-") as temp:
            project = Path(temp)
            result = self._run(
                "--run-id", "run-timeout", "--stage", "full", "--v2",
                "--receipt", "receipts/timed.json", "--index", "run_index.json",
                "--timeout", "1", "--", sys.executable, "-c",
                "import time; print('started', flush=True); time.sleep(5)",
                cwd=project,
            )
            self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
            receipt_path = project / "receipts" / "timed.json"
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertIsNone(receipt["exit_code"])
            self.assertEqual(receipt["metadata"]["failure_reason"], "timeout")
            self.assertEqual(receipt["metadata"]["timeout_seconds"], 1)
            self.assertIn("started", (project / receipt["stdout_path"]).read_text(encoding="utf-8"))
            self.assertTrue((project / "run_index.json").is_file())
            _, schema_errors, _ = _validate_document(receipt_path, ROOT / "schemas" / "command_receipt.schema.json")
            self.assertEqual(schema_errors, [])
            receipt["metadata"].pop("timeout_seconds")
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
            _, invalid_errors, _ = _validate_document(receipt_path, ROOT / "schemas" / "command_receipt.schema.json")
            self.assertTrue(invalid_errors)

    def test_v2_default_time_limit_is_recorded(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-default-timeout-") as temp:
            project = Path(temp)
            result = self._run(
                "--run-id", "run-bounded", "--stage", "smoke", "--v2",
                "--receipt", "receipts/bounded.json", "--", sys.executable, "-c", "print('ok')",
                cwd=project,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            receipt = json.loads((project / "receipts" / "bounded.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["metadata"]["timeout_seconds"], 900)

    @unittest.skipIf(os.name == "nt", "PTY live-streaming test requires POSIX pty")
    def test_v2_streams_output_live_in_interactive_terminal_and_preserves_exact_bytes(self) -> None:
        import pty

        with tempfile.TemporaryDirectory(prefix="math-run-record-stream-") as temp:
            project = Path(temp)
            master_fd, slave_fd = pty.openpty()
            script = (
                "import sys, time; "
                "sys.stdout.write('tick-1\\n'); sys.stdout.flush(); "
                "time.sleep(0.5); "
                "sys.stderr.write('err-1\\n'); sys.stderr.flush(); "
                "sys.stdout.write('tick-2\\n'); sys.stdout.flush()"
            )
            proc = subprocess.Popen(
                [
                    sys.executable, str(ROOT / "scripts" / "run_and_record.py"),
                    "--run-id", "run-stream", "--stage", "smoke", "--v2",
                    "--receipt", "receipts/stream.json",
                    "--", sys.executable, "-c", script,
                ],
                cwd=str(project),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
            )
            os.close(slave_fd)
            saw_tick_before_exit = False
            chunks: list[bytes] = []
            deadline = time.monotonic() + 10.0
            try:
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([master_fd], [], [], 0.1)
                    if ready:
                        try:
                            data = os.read(master_fd, 4096)
                        except OSError:
                            break
                        if not data:
                            break
                        chunks.append(data)
                        if b"tick-1" in b"".join(chunks) and proc.poll() is None:
                            saw_tick_before_exit = True
                    elif proc.poll() is not None:
                        break
            finally:
                os.close(master_fd)
            exit_code = proc.wait(timeout=5)
            self.assertEqual(exit_code, 0)
            self.assertTrue(saw_tick_before_exit, "expected tick-1 to stream before child exited")
            receipt = json.loads((project / "receipts" / "stream.json").read_text(encoding="utf-8"))
            self.assertEqual((project / receipt["stdout_path"]).read_bytes(), b"tick-1\ntick-2\n")
            self.assertEqual((project / receipt["stderr_path"]).read_bytes(), b"err-1\n")

    def test_v2_json_failure_and_timeout_include_paths_and_bounded_stderr_tail(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-json-fail-") as temp:
            project = Path(temp)
            fail_script = (
                "import sys; "
                "print('noisy stdout line'); "
                "[sys.stderr.write(f'err-line-{i}\\n') for i in range(30)]; "
                "sys.exit(4)"
            )
            failed = self._run(
                "--run-id", "run-fail", "--stage", "full", "--v2", "--json",
                "--receipt", "receipts/fail.json",
                "--", sys.executable, "-c", fail_script,
                cwd=project,
            )
            self.assertEqual(failed.returncode, 4)
            payload = json.loads(failed.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["exit_code"], 4)
            self.assertTrue(payload["stdout_path"].endswith(".stdout"))
            self.assertTrue(payload["stderr_path"].endswith(".stderr"))
            tail_lines = payload["stderr_tail"].splitlines()
            self.assertEqual(len(tail_lines), 20)
            self.assertEqual(tail_lines[0], "err-line-10")
            self.assertEqual(tail_lines[-1], "err-line-29")
            self.assertLessEqual(len(payload["stderr_tail"].encode("utf-8")), 4096)

            huge_err = self._run(
                "--run-id", "run-huge", "--stage", "full", "--v2", "--json",
                "--receipt", "receipts/huge.json",
                "--", sys.executable, "-c", "import sys; sys.stderr.write('x' * 10000 + 'TAIL'); sys.exit(2)",
                cwd=project,
            )
            self.assertEqual(huge_err.returncode, 2)
            huge_payload = json.loads(huge_err.stdout)
            self.assertLessEqual(len(huge_payload["stderr_tail"].encode("utf-8")), 4096)
            self.assertTrue(huge_payload["stderr_tail"].endswith("TAIL"))

            timed = self._run(
                "--run-id", "run-timeout-json", "--stage", "full", "--v2", "--json",
                "--receipt", "receipts/timed.json", "--timeout", "1",
                "--", sys.executable, "-c",
                "import sys, time; sys.stderr.write('about-to-hang\\n'); sys.stderr.flush(); time.sleep(5)",
                cwd=project,
            )
            self.assertEqual(timed.returncode, 124)
            timed_payload = json.loads(timed.stdout)
            self.assertFalse(timed_payload["ok"])
            self.assertIsNone(timed_payload["exit_code"])
            self.assertTrue(timed_payload["stdout_path"].endswith(".stdout"))
            self.assertTrue(timed_payload["stderr_path"].endswith(".stderr"))
            self.assertIn("about-to-hang", timed_payload["stderr_tail"])

    @unittest.skipIf(os.name == "nt", "SIGINT cancellation test requires POSIX signals")
    def test_v2_sigint_writes_cancelled_receipt_and_exits_130(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-sigint-") as temp:
            project = Path(temp)
            marker = project / "ready.flag"
            script = (
                "from pathlib import Path; import sys, time; "
                "print('before-cancel', flush=True); "
                "sys.stderr.write('partial-err\\n'); sys.stderr.flush(); "
                f"Path({str(marker)!r}).write_text('ready', encoding='utf-8'); "
                "time.sleep(30)"
            )
            proc = subprocess.Popen(
                [
                    sys.executable, str(ROOT / "scripts" / "run_and_record.py"),
                    "--run-id", "run-cancel", "--stage", "full", "--v2", "--json",
                    "--receipt", "receipts/cancelled.json", "--index", "run_index.json",
                    "--", sys.executable, "-c", script,
                ],
                cwd=str(project),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            deadline = time.monotonic() + 10.0
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker.exists(), "child did not reach ready state")
            proc.send_signal(signal.SIGINT)
            stdout, stderr = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 130, stdout + stderr)
            summary = json.loads(stdout)
            self.assertFalse(summary["ok"])
            self.assertIsNone(summary["exit_code"])
            self.assertIn("partial-err", summary["stderr_tail"])
            receipt_path = project / "receipts" / "cancelled.json"
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertIsNone(receipt["exit_code"])
            self.assertEqual(receipt["metadata"]["outcome"], "cancelled")
            self.assertEqual(receipt["metadata"]["failure_reason"], "interrupted")
            self.assertIn("before-cancel", (project / receipt["stdout_path"]).read_text(encoding="utf-8"))
            _, schema_errors, _ = _validate_document(receipt_path, ROOT / "schemas" / "command_receipt.schema.json")
            self.assertEqual(schema_errors, [])
            index = json.loads((project / "run_index.json").read_text(encoding="utf-8"))
            self.assertEqual([row["receipt_id"] for row in index["receipts"]], [receipt["receipt_id"]])

    def test_v2_retry_hydrates_fields_supports_overrides_and_rejects_conflicts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="math-run-record-retry-") as temp:
            project = Path(temp)
            workdir = project / "work"
            workdir.mkdir()
            (project / "in.txt").write_text("input-data\n", encoding="utf-8")
            script = (
                "from pathlib import Path; import os; "
                "Path('../out.txt').write_text(os.getcwd(), encoding='utf-8')"
            )
            first = self._run(
                "--run-id", "run-retry", "--stage", "smoke", "--v2", "--json",
                "--receipt", "receipts/first.json", "--index", "run_index.json",
                "--command-cwd", "work", "--input", "in.txt", "--output-artifact", "out.txt",
                "--seed", "42", "--timeout", "120", "--note", "initial note",
                "--covers-model", "M1", "--covers-question", "Q1", "--covers-contract-item", "C1",
                "--", sys.executable, "-c", script,
                cwd=project,
            )
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            first_summary = json.loads(first.stdout)
            first_id = first_summary["receipt_id"]
            first_bytes = (project / "receipts" / "first.json").read_bytes()

            retried = self._run(
                "--v2", "--json", "--index", "run_index.json", "--retry", first_id,
                cwd=project,
            )
            self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
            retried_summary = json.loads(retried.stdout)
            retried_path = Path(retried_summary["receipt"])
            self.assertNotEqual(retried_path, project / "receipts" / "first.json")
            self.assertEqual((project / "receipts" / "first.json").read_bytes(), first_bytes)
            retried_receipt = json.loads(retried_path.read_text(encoding="utf-8"))
            self.assertEqual(retried_receipt["supersedes_receipt_id"], first_id)
            self.assertEqual(retried_receipt["generation"], 2)
            self.assertEqual(retried_receipt["stage"], "smoke")
            self.assertEqual(retried_receipt["run_id"], "run-retry")
            self.assertEqual(Path(retried_receipt["cwd"]).resolve(), workdir.resolve())
            self.assertEqual(retried_receipt["seed"], 42)
            self.assertEqual(retried_receipt["metadata"]["timeout_seconds"], 120)
            self.assertEqual(retried_receipt["metadata"]["note"], "initial note")
            self.assertEqual(
                retried_receipt["metadata"]["smoke_coverage"],
                {"model_ids": ["M1"], "question_ids": ["Q1"], "covered_contract_item_ids": ["C1"]},
            )
            self.assertEqual([r["path"] for r in retried_receipt["input_refs"]], ["in.txt"])
            self.assertEqual([r["path"] for r in retried_receipt["output_refs"]], ["out.txt"])
            _, schema_errors, _ = _validate_document(retried_path, ROOT / "schemas" / "command_receipt.schema.json")
            self.assertEqual(schema_errors, [])

            overridden = self._run(
                "--v2", "--json", "--index", "run_index.json",
                "--retry", retried_summary["receipt_id"],
                "--seed", "99", "--timeout", "60", "--note", "updated note", "--selected",
                cwd=project,
            )
            self.assertEqual(overridden.returncode, 0, overridden.stdout + overridden.stderr)
            overridden_receipt = json.loads(Path(json.loads(overridden.stdout)["receipt"]).read_text(encoding="utf-8"))
            self.assertEqual(overridden_receipt["generation"], 3)
            self.assertEqual(overridden_receipt["seed"], 99)
            self.assertEqual(overridden_receipt["metadata"]["timeout_seconds"], 60)
            self.assertEqual(overridden_receipt["metadata"]["note"], "updated note")
            self.assertTrue(overridden_receipt["selection"]["selected"])

            bad_stage = self._run(
                "--v2", "--json", "--index", "run_index.json",
                "--retry", first_id, "--stage", "full",
                cwd=project,
            )
            self.assertEqual(bad_stage.returncode, 2)
            self.assertIn("conflicts with --retry", bad_stage.stdout)

            bad_run = self._run(
                "--v2", "--json", "--index", "run_index.json",
                "--retry", first_id, "--run-id", "run-other",
                cwd=project,
            )
            self.assertEqual(bad_run.returncode, 2)
            self.assertIn("conflicts with --retry", bad_run.stdout)


if __name__ == "__main__":
    unittest.main()
