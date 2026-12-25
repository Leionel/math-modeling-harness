from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_p0_harness as p0

from scripts.qa import check_consistency
from scripts.qa.presentation_semantics import evaluate_terminology_consistency


class CountingStr(str):
    """String subclass that counts how many times casefold() is invoked."""

    def __new__(cls, value: str) -> CountingStr:
        obj = super().__new__(cls, value)
        obj.casefold_calls = 0
        return obj

    def casefold(self) -> str:
        self.casefold_calls += 1
        return super().casefold()


class ConsistencyTextScanRegressionTest(unittest.TestCase):
    def test_evaluate_metric_semantics_splits_each_text_source_at_most_once(self) -> None:
        results = [
            {
                "result_id": f"R-{idx:02d}",
                "display_value": "1082" if idx == 0 else str(2000 + idx),
                "metric_semantics": {
                    "metric_type": "record_count",
                    "population": "raw_records",
                },
            }
            for idx in range(25)
        ]
        text_sources = {
            "paper": "The dataset contains 1082 valid records. Other counts remain consistent.",
            "abstract": "Summary reports 1082 valid records.",
        }

        with mock.patch.object(
            check_consistency,
            "_sentence_rows",
            wraps=check_consistency._sentence_rows,
        ) as spy_sentence_rows:
            errors, details = check_consistency.evaluate_metric_semantics(results, text_sources)

        self.assertEqual(spy_sentence_rows.call_count, len(text_sources))
        self.assertEqual(
            errors,
            [
                "METRIC_SEMANTIC_MISMATCH: paper assigns result R-00 population=valid_records "
                "although frozen metric_semantics.population=raw_records",
                "METRIC_SEMANTIC_MISMATCH: abstract assigns result R-00 population=valid_records "
                "although frozen metric_semantics.population=raw_records",
            ],
        )
        self.assertEqual(len(details["checked"]), 25)
        self.assertEqual(
            details["mismatches"],
            [
                {
                    "result_id": "R-00",
                    "label": "paper",
                    "sentence": "the dataset contains 1082 valid records.",
                },
                {
                    "result_id": "R-00",
                    "label": "abstract",
                    "sentence": "summary reports 1082 valid records.",
                },
            ],
        )

    def test_evaluate_terminology_consistency_casefolds_each_text_once(self) -> None:
        paper_text = CountingStr("We discuss LegacyModelAlias and LegacyPlanAlias in prose.")
        abstract_text = CountingStr("Abstract mentions LegacyPlanAlias only.")
        model_contract = {
            "terminology": [
                {
                    "canonical": "CanonicalModel",
                    "forbidden_variants": ["LegacyModelAlias", "UnusedModelAlias"],
                },
                {
                    "canonical": "OtherModel",
                    "forbidden_variants": ["OtherUnusedAlias"],
                },
            ]
        }
        paper_plan = {
            "terminology": [
                {
                    "canonical": "CanonicalPlan",
                    "forbidden_variants": ["LegacyPlanAlias", "UnusedPlanAlias"],
                },
            ]
        }

        errors, details = evaluate_terminology_consistency(
            model_contract,
            paper_plan,
            {"paper": paper_text, "abstract": abstract_text},
        )

        self.assertEqual(paper_text.casefold_calls, 1)
        self.assertEqual(abstract_text.casefold_calls, 1)
        self.assertEqual(
            errors,
            [
                "paper contains forbidden terminology variant 'LegacyModelAlias'; use 'CanonicalModel'",
                "paper contains forbidden terminology variant 'LegacyPlanAlias'; use 'CanonicalPlan'",
                "abstract contains forbidden terminology variant 'LegacyPlanAlias'; use 'CanonicalPlan'",
            ],
        )
        self.assertEqual(details, {"semantic_terms": 0, "symbols": 0})

    def test_cli_reports_paper_plan_forbidden_variant_once_per_text_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="consistency-term-dedup-") as temp:
            project = Path(temp)
            paths = p0.P0HarnessTest().build_fixture(project)
            plan = p0.read_json(paths["plan"])
            plan["terminology"] = [
                {
                    "canonical": "Canonical Metric",
                    "forbidden_variants": ["ForbiddenAlias"],
                }
            ]
            p0.write_json(paths["plan"], plan)
            abstract_text = paths["abstract"].read_text(encoding="utf-8")
            paths["abstract"].write_text(f"{abstract_text}\nWe refer to ForbiddenAlias here.\n", encoding="utf-8")
            paper_text = paths["paper"].read_text(encoding="utf-8")
            paths["paper"].write_text(f"{paper_text}\nBody also uses ForbiddenAlias.\n", encoding="utf-8")

            for extra_args in ((), ("--model-contract", paths["model"].name)):
                result = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts" / "qa" / "check_consistency.py"),
                        "--project-root",
                        str(project),
                        "--paper-plan",
                        paths["plan"].name,
                        "--frozen-results",
                        paths["frozen"].name,
                        "--evidence-registry",
                        paths["evidence"].name,
                        "--abstract",
                        paths["abstract"].name,
                        "--paper",
                        paths["paper"].name,
                        *extra_args,
                    ],
                    cwd=ROOT,
                    text=True,
                    capture_output=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0)
                payload = json.loads(result.stdout)
                term_errors = [
                    err for err in payload["errors"] if "forbidden terminology variant 'ForbiddenAlias'" in err
                ]
                self.assertEqual(
                    term_errors,
                    [
                        "abstract contains forbidden terminology variant 'ForbiddenAlias'; use 'Canonical Metric'",
                        "paper contains forbidden terminology variant 'ForbiddenAlias'; use 'Canonical Metric'",
                    ],
                )


if __name__ == "__main__":
    unittest.main()
