#!/usr/bin/env python3
"""Create a sanitized MCM/ICM LaTeX project that uses mcmthesis."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))

from latex._common import init_vendor_project, latex_escape  # noqa: E402

PINNED_COMMIT = "8ac05e2c3a9ef5880a15e3a3a18762a546c10b69"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--problem", required=True, help="Problem letter, for example C")
    parser.add_argument("--control-number", default="2600000", help="MCM/ICM Control Number")
    parser.add_argument("--keywords", required=True, help="Comma- or semicolon-separated keywords")
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--vendor-root", default="vendor/upstream/mcmthesis")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    skeleton_root = Path(__file__).resolve().parents[2] / "assets" / "templates" / "mcm-icm-2026"
    raw_kws = [item.strip() for item in args.keywords.replace(";", ",").split(",") if item.strip()]
    keyword_text = ", ".join(latex_escape(k) for k in raw_kws)
    metadata = (
        f"\\title{{{latex_escape(args.title)}}}\n"
        "\\author{}\n"
        f"\\newcommand{{\\ProblemLetter}}{{{args.problem.strip().upper()}}}\n"
        f"\\newcommand{{\\ControlNumber}}{{{latex_escape(args.control_number)}}}\n"
        f"\\newcommand{{\\PaperKeywords}}{{{keyword_text}}}\n"
    )
    return init_vendor_project(
        project_root=args.project_root,
        destination=args.destination,
        vendor_root=args.vendor_root,
        skeleton_root=skeleton_root,
        vendor_name="mcmthesis",
        class_filename="mcmthesis.cls",
        dtx_filename="mcmthesis.dtx",
        pinned_commit=PINNED_COMMIT,
        problem=args.problem,
        files={
            "metadata.tex": metadata,
            "sections/abstract.tex": (
                "% MCM/ICM Summary Sheet Abstract.\n"
                "% Generated only after paper_plan reaches technical_draft readiness.\n"
            ),
            "sections/body.tex": (
                "% Main Paper Body (Introduction, Assumptions, Models, Results, Sensitivity, Strengths & Weaknesses).\n"
            ),
            "sections/ai_report.tex": (
                "\\section*{Report on Use of AI}\n"
                "% Required for MCM/ICM when AI tools are used. Does not count toward the 25-page limit.\n"
            ),
        },
        force=args.force,
    )


if __name__ == "__main__":
    raise SystemExit(main())
