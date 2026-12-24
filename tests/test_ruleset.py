from __future__ import annotations

import concurrent.futures
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import scripts.ruleset as ruleset_module
from scripts.ruleset import ruleset_fingerprint

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "harness.py"


class RulesetFingerprintTest(unittest.TestCase):
    def _checkout(self, target: Path) -> None:
        shutil.copy2(ROOT / "SKILL.md", target / "SKILL.md")
        for name in ("schemas", "competition_profiles", "references"):
            shutil.copytree(ROOT / name, target / name, ignore=shutil.ignore_patterns("local-sources", "*.pdf", "*.png", "*.doc", "*.docx", "*.zip", "*.rar"))

    def test_scope_is_explicit_and_core_changes_invalidate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-core-") as temp:
            checkout = Path(temp) / "checkout"
            clean_checkout = Path(temp) / "clean-checkout"
            checkout.mkdir()
            clean_checkout.mkdir()
            self._checkout(checkout)
            self._checkout(clean_checkout)

            first = ruleset_fingerprint(checkout)
            self.assertEqual(first["ruleset_id"], ruleset_fingerprint(clean_checkout)["ruleset_id"])
            self.assertEqual(len(first["ruleset_id"]), 64)
            self.assertIn("SKILL.md", first["ruleset_files"])
            self.assertIn("schemas/run_manifest.schema.json", first["ruleset_files"])
            self.assertIn("references/contracts/artifact_contracts.md", first["ruleset_files"])
            self.assertNotIn("references/cards/methods/milp.md", first["ruleset_files"])
            self.assertNotIn("references/precedents/pattern-cards/example.md", first["ruleset_files"])

            core = checkout / "references" / "workflow" / "gate_policy.md"
            core.write_text(core.read_text(encoding="utf-8") + "\n\nCore ruleset regression fixture.\n", encoding="utf-8")
            second = ruleset_fingerprint(checkout)
            self.assertNotEqual(first["ruleset_id"], second["ruleset_id"])

    def test_quarantined_and_generated_material_does_not_invalidate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-excluded-") as temp:
            checkout = Path(temp) / "checkout"
            checkout.mkdir()
            self._checkout(checkout)
            first = ruleset_fingerprint(checkout)

            for relative in (
                "references/cards/methods/fixture.md",
                "references/precedents/pattern-cards/fixture.md",
                "references/precedents/local-sources/fixture.md",
                ".harness/views/fixture.md",
                "receipts/fixture.json",
            ):
                path = checkout / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("excluded v1\n", encoding="utf-8")
            second = ruleset_fingerprint(checkout)
            self.assertEqual(first["ruleset_id"], second["ruleset_id"])
            self.assertEqual(first["ruleset_scope"], second["ruleset_scope"])

            (checkout / "references" / "precedents" / "pattern-cards" / "fixture.md").write_text("excluded v2\n", encoding="utf-8")
            (checkout / ".harness" / "views" / "fixture.md").write_text("excluded v2\n", encoding="utf-8")
            self.assertEqual(first["ruleset_id"], ruleset_fingerprint(checkout)["ruleset_id"])

    def test_status_and_context_expose_same_ruleset_scope(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-cli-") as temp:
            project = Path(temp) / "project"
            init = subprocess.run(
                [sys.executable, str(CLI), "init", "--project", str(project), "--competition", "cumcm", "--preset", "research", "--json"],
                cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
            status = subprocess.run(
                [sys.executable, str(CLI), "status", "--project", str(project), "--json"],
                cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
            context = subprocess.run(
                [sys.executable, str(CLI), "context", "--stage", "research", "--project", str(project), "--json"],
                cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
            self.assertEqual(context.returncode, 0, context.stdout + context.stderr)
            status_value = json.loads(status.stdout)
            context_value = json.loads(context.stdout)
            self.assertEqual(status_value["ruleset_id"], context_value["ruleset_id"])
            self.assertEqual(status_value["ruleset_scope"], context_value["ruleset_scope"])

    def test_execute_is_the_public_receipt_capturing_alias(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-execute-") as temp:
            project = Path(temp) / "project"
            init = subprocess.run(
                [sys.executable, str(CLI), "init", "--project", str(project), "--competition", "cumcm", "--preset", "sprint", "--json"],
                cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
            execute = subprocess.run(
                [sys.executable, str(CLI), "execute", "--project", str(project), "--stage", "smoke", "--json", "--", sys.executable, "-c", "print('smoke')"],
                cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(execute.returncode, 0, execute.stdout + execute.stderr)
            self.assertTrue(list((project / "receipts").glob("smoke-*.json")))

    def test_unchanged_repeated_calls_use_cache_without_rereading_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-cache-") as temp:
            checkout = Path(temp) / "checkout"
            checkout.mkdir()
            self._checkout(checkout)

            with mock.patch.object(
                ruleset_module,
                "_normalise_file_bytes",
                wraps=ruleset_module._normalise_file_bytes,
            ) as spy:
                first = ruleset_fingerprint(checkout)
                initial_reads = spy.call_count
                self.assertEqual(initial_reads, first["ruleset_scope"]["file_count"])
                self.assertGreater(initial_reads, 0)

                second = ruleset_fingerprint(checkout)
                self.assertEqual(spy.call_count, initial_reads)
                self.assertEqual(first, second)

    def test_cache_returns_defensive_copies(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-copy-") as temp:
            checkout = Path(temp) / "checkout"
            checkout.mkdir()
            self._checkout(checkout)

            first = ruleset_fingerprint(checkout)
            expected_id = first["ruleset_id"]
            expected_count = first["ruleset_scope"]["file_count"]
            expected_roots = list(first["ruleset_scope"]["matched_roots"])
            expected_excluded = list(first["ruleset_scope"]["excluded"])
            expected_files = list(first["ruleset_files"])

            first["ruleset_id"] = "tampered"
            first["ruleset_files"].append("fake.md")
            first["ruleset_scope"]["file_count"] = -1
            first["ruleset_scope"]["matched_roots"].append("fake-root")
            first["ruleset_scope"]["excluded"].clear()

            second = ruleset_fingerprint(checkout)
            self.assertEqual(second["ruleset_id"], expected_id)
            self.assertEqual(second["ruleset_scope"]["file_count"], expected_count)
            self.assertEqual(second["ruleset_scope"]["matched_roots"], expected_roots)
            self.assertEqual(second["ruleset_scope"]["excluded"], expected_excluded)
            self.assertEqual(second["ruleset_files"], expected_files)

            # Mutate the cache-hit copy as well and verify a third call is unaffected.
            second["ruleset_files"].clear()
            second["ruleset_scope"]["matched_roots"].clear()
            third = ruleset_fingerprint(checkout)
            self.assertEqual(third["ruleset_files"], expected_files)
            self.assertEqual(third["ruleset_scope"]["matched_roots"], expected_roots)

    def test_cache_invalidates_on_modify_add_and_delete_across_ruleset_roots(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-invalidate-") as temp:
            checkout = Path(temp) / "checkout"
            checkout.mkdir()
            self._checkout(checkout)

            baseline = ruleset_fingerprint(checkout)

            # Modify SKILL.md
            skill = checkout / "SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8") + "\n<!-- edit -->\n", encoding="utf-8")
            after_skill = ruleset_fingerprint(checkout)
            self.assertNotEqual(after_skill["ruleset_id"], baseline["ruleset_id"])

            # Modify references/router.md
            router = checkout / "references" / "router.md"
            router.write_text(router.read_text(encoding="utf-8") + "\n<!-- edit -->\n", encoding="utf-8")
            after_router = ruleset_fingerprint(checkout)
            self.assertNotEqual(after_router["ruleset_id"], after_skill["ruleset_id"])

            # Add and delete files under schemas/, competition_profiles/, and CORE_REFERENCE_ROOTS
            for relative in (
                "schemas/temp_cache_test.schema.json",
                "competition_profiles/temp_cache_test.json",
                "references/workflow/temp_cache_test.md",
            ):
                before = ruleset_fingerprint(checkout)
                target = checkout / relative
                target.write_text("{}\n", encoding="utf-8")
                added = ruleset_fingerprint(checkout)
                self.assertNotEqual(added["ruleset_id"], before["ruleset_id"])
                self.assertIn(relative, added["ruleset_files"])

                target.unlink()
                deleted = ruleset_fingerprint(checkout)
                self.assertEqual(deleted["ruleset_id"], before["ruleset_id"])
                self.assertNotIn(relative, deleted["ruleset_files"])

    def test_concurrent_ruleset_fingerprint_calls_are_thread_safe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ruleset-threads-") as temp:
            checkout = Path(temp) / "checkout"
            checkout.mkdir()
            self._checkout(checkout)

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: ruleset_fingerprint(checkout), range(16)))
            first = results[0]
            for result in results[1:]:
                self.assertEqual(result, first)

    def test_status_result_computes_ruleset_fingerprint_at_most_once(self) -> None:
        if str(ROOT / "scripts") not in sys.path:
            sys.path.insert(0, str(ROOT / "scripts"))
        import harness_status

        with tempfile.TemporaryDirectory(prefix="ruleset-status-once-") as temp:
            project = Path(temp) / "project"
            init = subprocess.run(
                [sys.executable, str(CLI), "init", "--project", str(project), "--competition", "cumcm", "--preset", "research", "--json"],
                cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

            with mock.patch.object(
                harness_status,
                "ruleset_fingerprint",
                wraps=harness_status.ruleset_fingerprint,
            ) as spy:
                report, exit_code = harness_status.status_result(project)
                self.assertEqual(exit_code, 0)
                self.assertTrue(report["ok"])
                self.assertEqual(spy.call_count, 1)


if __name__ == "__main__":
    unittest.main()
