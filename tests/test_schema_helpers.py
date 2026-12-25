"""Unit tests for lazy JSON Schema helpers in scripts/_common.py."""

from __future__ import annotations

import builtins
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import human_surface  # noqa: E402
import state_layout_migration  # noqa: E402
from _common import format_schema_errors, iter_schema_errors  # noqa: E402


def _block_jsonschema_import():
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "jsonschema" or name.startswith("jsonschema."):
            raise ImportError("simulated missing jsonschema")
        return real_import(name, globals, locals, fromlist, level)

    return guarded_import


class SchemaHelpersTest(unittest.TestCase):
    def test_missing_dependency_propagates_import_error_by_default(self) -> None:
        schema = {"type": "object", "required": ["id"]}
        with (
            mock.patch.dict(sys.modules, {"jsonschema": None}),
            mock.patch("builtins.__import__", side_effect=_block_jsonschema_import()),
            self.assertRaises(ImportError),
        ):
            iter_schema_errors({}, schema)

    def test_missing_dependency_converts_to_runtime_error_when_message_given(self) -> None:
        schema = {"type": "object", "required": ["id"]}
        message = "custom missing jsonschema error"
        with (
            mock.patch.dict(sys.modules, {"jsonschema": None}),
            mock.patch("builtins.__import__", side_effect=_block_jsonschema_import()),
            self.assertRaises(RuntimeError) as ctx,
        ):
            iter_schema_errors({}, schema, missing_dependency_message=message)
        self.assertEqual(str(ctx.exception), message)

    def test_callers_preserve_missing_dependency_runtime_error_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schema_path = Path(tmp) / "sample.schema.json"
            schema_path.write_text(json.dumps({"type": "object", "required": ["x"]}), encoding="utf-8")
            with (
                mock.patch.dict(sys.modules, {"jsonschema": None}),
                mock.patch("builtins.__import__", side_effect=_block_jsonschema_import()),
            ):
                with self.assertRaises(RuntimeError) as mig_ctx:
                    state_layout_migration._schema_errors("run_manifest.json", {})
                self.assertEqual(
                    str(mig_ctx.exception),
                    "state-layout migration requires jsonschema; install requirements-dev.txt",
                )
                with self.assertRaises(RuntimeError) as surface_ctx:
                    human_surface._validate_contract({}, schema_path, label="sample")
                self.assertEqual(
                    str(surface_ctx.exception),
                    "authoring compilation requires jsonschema; install requirements-dev.txt",
                )

    def test_draft_selection_2020_12_draft7_and_auto(self) -> None:
        # prefixItems is enforced in Draft 2020-12 and ignored in Draft 7.
        draft2020_schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "array",
            "prefixItems": [{"type": "integer"}],
        }
        draft7_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "array",
            "prefixItems": [{"type": "integer"}],
            "items": [{"type": "integer"}],
            "additionalItems": False,
        }
        self.assertEqual(len(iter_schema_errors(["bad"], draft2020_schema)), 1)
        self.assertEqual(len(iter_schema_errors(["bad"], draft2020_schema, draft="2020-12")), 1)
        self.assertEqual(len(iter_schema_errors(["bad"], draft2020_schema, draft="7")), 0)
        self.assertEqual(len(iter_schema_errors(["bad"], draft2020_schema, draft="auto")), 1)

        # In Draft 7, items=[...] + additionalItems=False rejects a second element.
        self.assertEqual(len(iter_schema_errors([1, 2], draft7_schema, draft="7")), 1)
        self.assertEqual(len(iter_schema_errors([1, 2], draft7_schema, draft="auto")), 1)

        with self.assertRaises(ValueError):
            iter_schema_errors({}, {}, draft="draft-99")

    def test_sorting_modes_and_unsorted_iteration(self) -> None:
        schema = {
            "type": "object",
            "properties": {
                "z_field": {"type": "integer"},
                "a_field": {"type": "integer"},
                "m_nested": {
                    "type": "object",
                    "properties": {"inner": {"type": "string"}},
                },
            },
        }
        instance = {"z_field": "bad", "m_nested": {"inner": 123}, "a_field": "bad"}

        by_abs = iter_schema_errors(instance, schema, sort_by="absolute_path")
        self.assertEqual(
            [list(err.absolute_path) for err in by_abs],
            [["a_field"], ["m_nested", "inner"], ["z_field"]],
        )

        by_json_path = iter_schema_errors(instance, schema, sort_by="json_path")
        self.assertEqual(
            [str(err.json_path) for err in by_json_path],
            ["$.a_field", "$.m_nested.inner", "$.z_field"],
        )

        by_path = iter_schema_errors(instance, schema, sort_by="path")
        self.assertEqual(
            [list(err.path) for err in by_path],
            [["a_field"], ["m_nested", "inner"], ["z_field"]],
        )

        unsorted = iter_schema_errors(instance, schema, sort_by=None)
        self.assertEqual(len(unsorted), 3)
        self.assertEqual(
            {tuple(err.absolute_path) for err in unsorted},
            {("a_field",), ("m_nested", "inner"), ("z_field",)},
        )

        with self.assertRaises(ValueError):
            iter_schema_errors(instance, schema, sort_by="unknown")

    def test_format_schema_errors_slash_paths_and_root_fallback(self) -> None:
        schema = {
            "type": "object",
            "required": ["top"],
            "properties": {
                "top": {"type": "string"},
                "nested": {
                    "type": "object",
                    "properties": {"count": {"type": "integer"}},
                },
            },
        }
        formatted = format_schema_errors({"nested": {"count": "not-int"}}, schema)
        self.assertEqual(len(formatted), 2)
        self.assertTrue(formatted[0].startswith("$: "))
        self.assertTrue(formatted[1].startswith("nested/count: "))

    def test_profile_engine_direct_sys_path_import_compatibility(self) -> None:
        code = (
            "import sys; "
            f"sys.path.insert(0, {str(SCRIPTS_DIR / 'profiles')!r}); "
            "from profile_engine import validate_profile; "
            "errors = validate_profile({}); "
            "assert isinstance(errors, list) and len(errors) > 0, errors"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
