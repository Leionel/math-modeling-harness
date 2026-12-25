from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "harness.py"
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import _common


def _lock_key(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).casefold().encode("utf-8")).hexdigest()


class ExclusivePathLockTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="harness-lock-test-")
        self.base = Path(self.temp.name)
        self.target = self.base / "run_manifest.json"
        self.target.write_text("{}\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    @unittest.skipIf(os.name == "nt", "POSIX permission and symlink semantics")
    def test_lock_uses_private_0700_dir_under_tmpdir_when_xdg_unset(self) -> None:
        tmpdir = self.base / "tmp"
        tmpdir.mkdir(mode=0o755)
        env = dict(os.environ)
        env.pop("XDG_RUNTIME_DIR", None)
        env["TMPDIR"] = str(tmpdir)

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tempfile, "tempdir", None),
            _common.exclusive_path_lock(self.target),
        ):
            pass

        uid = os.getuid()
        lock_dir = tmpdir / f"math-harness-locks-{uid}"
        dir_stat = os.lstat(lock_dir)
        self.assertTrue(stat.S_ISDIR(dir_stat.st_mode))
        self.assertEqual(dir_stat.st_uid, uid)
        self.assertEqual(stat.S_IMODE(dir_stat.st_mode), 0o700)

        lock_file = lock_dir / f"math-harness-{_lock_key(self.target)}.lock"
        file_stat = os.lstat(lock_file)
        self.assertTrue(stat.S_ISREG(file_stat.st_mode))
        self.assertEqual(file_stat.st_uid, uid)
        self.assertEqual(stat.S_IMODE(file_stat.st_mode), 0o600)
        self.assertFalse((tmpdir / f"math-harness-{_lock_key(self.target)}.lock").exists())

    @unittest.skipIf(os.name == "nt", "POSIX permission and symlink semantics")
    def test_lock_prefers_valid_xdg_runtime_dir(self) -> None:
        tmpdir = self.base / "tmp"
        tmpdir.mkdir(mode=0o755)
        xdg_dir = self.base / "xdg"
        xdg_dir.mkdir(mode=0o700)
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = str(xdg_dir)
        env["TMPDIR"] = str(tmpdir)

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tempfile, "tempdir", None),
            _common.exclusive_path_lock(self.target),
        ):
            pass

        lock_dir = xdg_dir / "math-harness-locks"
        self.assertEqual(stat.S_IMODE(os.lstat(lock_dir).st_mode), 0o700)
        self.assertTrue((lock_dir / f"math-harness-{_lock_key(self.target)}.lock").is_file())
        self.assertFalse((tmpdir / f"math-harness-locks-{os.getuid()}").exists())

    @unittest.skipIf(os.name == "nt", "POSIX permission and symlink semantics")
    def test_lock_ignores_insecure_xdg_runtime_dir_and_falls_back_to_tmpdir_subdir(self) -> None:
        tmpdir = self.base / "tmp"
        tmpdir.mkdir(mode=0o755)
        insecure_xdg = self.base / "xdg-insecure"
        insecure_xdg.mkdir(mode=0o755)
        os.chmod(insecure_xdg, 0o755)
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = str(insecure_xdg)
        env["TMPDIR"] = str(tmpdir)

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tempfile, "tempdir", None),
            _common.exclusive_path_lock(self.target),
        ):
            pass

        self.assertFalse((insecure_xdg / "math-harness-locks").exists())
        fallback_dir = tmpdir / f"math-harness-locks-{os.getuid()}"
        self.assertEqual(stat.S_IMODE(os.lstat(fallback_dir).st_mode), 0o700)
        self.assertTrue((fallback_dir / f"math-harness-{_lock_key(self.target)}.lock").is_file())

    @unittest.skipIf(os.name == "nt", "POSIX permission and symlink semantics")
    def test_lock_rejects_symlink_or_insecure_lock_dir(self) -> None:
        uid = os.getuid()

        tmpdir_symlink = self.base / "tmp-symlink"
        tmpdir_symlink.mkdir(mode=0o755)
        real_dir = self.base / "real-dir"
        real_dir.mkdir(mode=0o700)
        os.symlink(real_dir, tmpdir_symlink / f"math-harness-locks-{uid}")

        env = dict(os.environ)
        env.pop("XDG_RUNTIME_DIR", None)
        env["TMPDIR"] = str(tmpdir_symlink)
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tempfile, "tempdir", None),
            self.assertRaises(PermissionError),
            _common.exclusive_path_lock(self.target),
        ):
            pass

        tmpdir_mode = self.base / "tmp-mode"
        tmpdir_mode.mkdir(mode=0o755)
        bad_dir = tmpdir_mode / f"math-harness-locks-{uid}"
        bad_dir.mkdir(mode=0o755)
        os.chmod(bad_dir, 0o755)

        env["TMPDIR"] = str(tmpdir_mode)
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tempfile, "tempdir", None),
            self.assertRaises(PermissionError),
            _common.exclusive_path_lock(self.target),
        ):
            pass

    @unittest.skipIf(os.name == "nt", "POSIX O_NOFOLLOW symlink refusal")
    def test_lock_refuses_symlink_at_lock_file_path(self) -> None:
        tmpdir = self.base / "tmp"
        tmpdir.mkdir(mode=0o755)
        lock_dir = tmpdir / f"math-harness-locks-{os.getuid()}"
        lock_dir.mkdir(mode=0o700)

        canary = self.base / "canary.txt"
        canary.write_bytes(b"")
        lock_file = lock_dir / f"math-harness-{_lock_key(self.target)}.lock"
        os.symlink(canary, lock_file)

        env = dict(os.environ)
        env.pop("XDG_RUNTIME_DIR", None)
        env["TMPDIR"] = str(tmpdir)

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tempfile, "tempdir", None),
            self.assertRaises(OSError),
            _common.exclusive_path_lock(self.target),
        ):
            pass

        self.assertEqual(canary.stat().st_size, 0)

    @unittest.skipIf(os.name == "nt", "POSIX FIFO rejection")
    def test_lock_rejects_non_regular_file_at_lock_path(self) -> None:
        tmpdir = self.base / "tmp"
        tmpdir.mkdir(mode=0o755)
        lock_dir = tmpdir / f"math-harness-locks-{os.getuid()}"
        lock_dir.mkdir(mode=0o700)

        fifo_path = lock_dir / f"math-harness-{_lock_key(self.target)}.lock"
        os.mkfifo(fifo_path, 0o600)

        env = dict(os.environ)
        env.pop("XDG_RUNTIME_DIR", None)
        env["TMPDIR"] = str(tmpdir)

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(tempfile, "tempdir", None),
            self.assertRaises(PermissionError),
            _common.exclusive_path_lock(self.target),
        ):
            pass

    @unittest.skipIf(os.name == "nt", "POSIX flock and symlink isolation")
    def test_cli_confirm_none_ignores_tmpdir_symlink_and_external_flock(self) -> None:
        import fcntl

        project = self.base / "project"
        tmpdir = self.base / "tmp"
        tmpdir.mkdir(mode=0o755)
        env = dict(os.environ)
        env.pop("XDG_RUNTIME_DIR", None)
        env["TMPDIR"] = str(tmpdir)

        init = subprocess.run(
            [sys.executable, str(CLI), "init", "--project", str(project), "--competition", "cumcm", "--preset", "research", "--json"],
            cwd=str(ROOT), env=env, text=True, capture_output=True, encoding="utf-8", check=False,
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

        manifest_path = project / "run_manifest.json"
        shared_lock = tmpdir / f"math-harness-{_lock_key(manifest_path)}.lock"
        canary = self.base / "canary.txt"
        canary.write_bytes(b"")
        os.symlink(canary, shared_lock)

        first = subprocess.run(
            [
                sys.executable, str(CLI), "ai", "confirm-none",
                "--project", str(project), "--confirmed-by", "verifier", "--reason", "symlink-isolation-test",
            ],
            cwd=str(ROOT), env=env, text=True, capture_output=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(canary.stat().st_size, 0)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["ai_usage_state"], "none")

        shared_lock.unlink()
        with shared_lock.open("a+b") as attacker_handle:
            fcntl.flock(attacker_handle.fileno(), fcntl.LOCK_EX)
            try:
                second = subprocess.run(
                    [
                        sys.executable, str(CLI), "ai", "confirm-none",
                        "--project", str(project), "--confirmed-by", "verifier", "--reason", "flock-isolation-test",
                    ],
                    cwd=str(ROOT), env=env, text=True, capture_output=True, encoding="utf-8", timeout=10, check=False,
                )
            finally:
                fcntl.flock(attacker_handle.fileno(), fcntl.LOCK_UN)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)

    def test_cross_process_lock_serialization(self) -> None:
        tmpdir = self.base / "tmp"
        tmpdir.mkdir()
        env = dict(os.environ)
        env.pop("XDG_RUNTIME_DIR", None)
        env["TMPDIR"] = str(tmpdir)
        env["TEMP"] = str(tmpdir)
        env["TMP"] = str(tmpdir)

        marker = self.base / "acquired.txt"
        child_code = "\n".join(
            [
                "import sys, time",
                "from pathlib import Path",
                f"sys.path.insert(0, {str(ROOT / 'scripts')!r})",
                "import _common",
                f"with _common.exclusive_path_lock(Path({str(self.target)!r})):",
                f"    Path({str(marker)!r}).write_text(str(time.monotonic()), encoding='utf-8')",
            ]
        )

        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(tempfile, "tempdir", None):
            with _common.exclusive_path_lock(self.target):
                proc = subprocess.Popen(
                    [sys.executable, "-c", child_code],
                    cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                time.sleep(0.25)
                self.assertIsNone(proc.poll(), "child exited prematurely while parent still held lock")
                self.assertFalse(marker.exists())
            stdout, stderr = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, stdout + stderr)
            self.assertTrue(marker.is_file())


if __name__ == "__main__":
    unittest.main()
