"""Direct unit tests for the shared verify_file_ref helper in scripts/_common.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from _common import EXTERNAL_URI_PREFIXES, sha256_file, verify_file_ref  # noqa: E402


class VerifyFileRefTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="verify-file-ref-")
        self.base = Path(self.temp.name)
        self.root = self.base / "project"
        self.root.mkdir()
        self.local_file = self.root / "data.txt"
        self.local_file.write_text("hello world\n", encoding="utf-8")
        self.local_sha = sha256_file(self.local_file)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_valid_local_file_returns_resolved_path(self) -> None:
        errors: list[str] = []
        warnings: list[str] = []
        ref = {"path": "data.txt", "sha256": self.local_sha}

        resolved = verify_file_ref(ref, self.root, "artifact", errors, warnings=warnings, within_root=True)

        self.assertEqual(resolved, self.local_file.resolve())
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_invalid_ref_and_empty_path_respect_report_invalid_ref(self) -> None:
        errors: list[str] = []
        self.assertIsNone(verify_file_ref("not-a-dict", self.root, "artifact", errors))
        self.assertIsNone(verify_file_ref({"path": ""}, self.root, "artifact", errors))
        self.assertEqual(len(errors), 2)
        self.assertIn("must be a file reference", errors[0])
        self.assertIn("artifact.path must be non-empty", errors[1])

        silent_errors: list[str] = []
        self.assertIsNone(
            verify_file_ref("not-a-dict", self.root, "artifact", silent_errors, report_invalid_ref=False)
        )
        self.assertIsNone(
            verify_file_ref({"path": ""}, self.root, "artifact", silent_errors, report_invalid_ref=False)
        )
        self.assertEqual(silent_errors, [])

    def test_missing_file_routes_to_errors_or_warnings(self) -> None:
        ref = {"path": "missing.txt", "sha256": "0" * 64}

        errors: list[str] = []
        warnings: list[str] = []
        self.assertIsNone(
            verify_file_ref(ref, self.root, "artifact", errors, warnings=warnings, missing_is_error=True)
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("artifact does not exist: missing.txt", errors[0])
        self.assertEqual(warnings, [])

        errors_warn: list[str] = []
        warnings_warn: list[str] = []
        self.assertIsNone(
            verify_file_ref(ref, self.root, "artifact", errors_warn, warnings=warnings_warn, missing_is_error=False)
        )
        self.assertEqual(errors_warn, [])
        self.assertEqual(len(warnings_warn), 1)
        self.assertIn("artifact does not exist: missing.txt", warnings_warn[0])

    def test_root_escape_blocked_when_within_root_enabled(self) -> None:
        outside = self.base / "outside.txt"
        outside.write_text("outside\n", encoding="utf-8")
        ref = {"path": "../outside.txt", "sha256": sha256_file(outside)}

        errors_strict: list[str] = []
        self.assertIsNone(verify_file_ref(ref, self.root, "artifact", errors_strict, within_root=True))
        self.assertEqual(len(errors_strict), 1)
        self.assertIn("must stay inside the project root", errors_strict[0])

        errors_relaxed: list[str] = []
        resolved = verify_file_ref(ref, self.root, "artifact", errors_relaxed, within_root=False)
        self.assertEqual(resolved, outside.resolve())
        self.assertEqual(errors_relaxed, [])

    def test_hash_drift_records_error_and_returns_resolved_path(self) -> None:
        ref = {"path": "data.txt", "sha256": "0" * 64}

        errors_default: list[str] = []
        resolved = verify_file_ref(ref, self.root, "paper", errors_default)
        self.assertEqual(resolved, self.local_file.resolve())
        self.assertEqual(len(errors_default), 1)
        self.assertIn("paper sha256 drift", errors_default[0])

        errors_custom: list[str] = []
        resolved_custom = verify_file_ref(ref, self.root, "node N1", errors_custom, drift_label="hash drift")
        self.assertEqual(resolved_custom, self.local_file.resolve())
        self.assertEqual(len(errors_custom), 1)
        self.assertIn("node N1 hash drift", errors_custom[0])

    def test_optional_and_required_missing_hash(self) -> None:
        ref = {"path": "data.txt"}

        errors_optional: list[str] = []
        resolved_opt = verify_file_ref(ref, self.root, "metrics", errors_optional, require_hash=False)
        self.assertEqual(resolved_opt, self.local_file.resolve())
        self.assertEqual(errors_optional, [])

        errors_required: list[str] = []
        resolved_req = verify_file_ref(ref, self.root, "metrics", errors_required, require_hash=True)
        self.assertEqual(resolved_req, self.local_file.resolve())
        self.assertEqual(len(errors_required), 1)
        self.assertIn("metrics.sha256 is required", errors_required[0])

    def test_external_uri_skips_local_verification_with_warning(self) -> None:
        for prefix in EXTERNAL_URI_PREFIXES:
            with self.subTest(prefix=prefix):
                errors: list[str] = []
                warnings: list[str] = []
                ref = {"path": f"{prefix}example.invalid/item.json"}
                resolved = verify_file_ref(
                    ref, self.root, "remote", errors, warnings=warnings, allow_external_uri=True
                )
                self.assertIsNone(resolved)
                self.assertEqual(errors, [])
                self.assertEqual(len(warnings), 1)
                self.assertIn("external path", warnings[0])

    def test_custom_path_key_and_hash_key(self) -> None:
        ref = {"report": "data.txt", "report_sha256": self.local_sha}
        errors: list[str] = []

        resolved = verify_file_ref(
            ref, self.root, "review", errors, path_key="report", hash_key="report_sha256"
        )
        self.assertEqual(resolved, self.local_file.resolve())
        self.assertEqual(errors, [])

        bad_ref = {"report": "data.txt", "report_sha256": "f" * 64}
        bad_errors: list[str] = []
        resolved_bad = verify_file_ref(
            bad_ref, self.root, "review", bad_errors, path_key="report", hash_key="report_sha256"
        )
        self.assertEqual(resolved_bad, self.local_file.resolve())
        self.assertEqual(len(bad_errors), 1)
        self.assertIn("review sha256 drift", bad_errors[0])


if __name__ == "__main__":
    unittest.main()
