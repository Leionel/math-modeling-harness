#!/usr/bin/env python3
"""Create a sanitized CUMCM LaTeX project that really uses cumcmthesis."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))

from latex._common import init_vendor_project, latex_escape  # noqa: E402


PINNED_COMMIT = "90d3e854534ae7dc605dfe9296785f8c17e56e22"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--problem", required=True, help="Problem letter, for example C")
    parser.add_argument("--keywords", required=True, help="Semicolon-separated paper keywords")
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--month", type=int, required=True)
    parser.add_argument("--day", type=int, required=True)
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--vendor-root", default="vendor/upstream/CUMCMThesis")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    skeleton_root = Path(__file__).resolve().parents[2] / "assets" / "templates" / "cumcm-2026-electronic"
    keyword_text = r"\quad ".join(
        latex_escape(item.strip()) for item in args.keywords.split(";") if item.strip()
    )
    metadata = (
        f"\\title{{{latex_escape(args.title)}}}\n"
        f"\\tihao{{{args.problem.strip().upper()}}}\n"
        "\\baominghao{}\n\\schoolname{}\n\\membera{}\n\\memberb{}\n\\memberc{}\n\\supervisor{}\n"
        f"\\yearinput{{{args.year}}}\n\\monthinput{{{args.month}}}\n\\dayinput{{{args.day}}}\n"
        f"\\newcommand{{\\PaperKeywords}}{{{keyword_text}}}\n"
    )
    return init_vendor_project(
        project_root=args.project_root,
        destination=args.destination,
        vendor_root=args.vendor_root,
        skeleton_root=skeleton_root,
        vendor_name="CUMCMThesis",
        class_filename="cumcmthesis.cls",
        pinned_commit=PINNED_COMMIT,
        problem=args.problem,
        files={
            "metadata.tex": metadata,
            "sections/abstract.tex": "% Generated only after paper_plan reaches technical_draft readiness.\n",
            "sections/body.tex": "% Writer package content is inserted here; do not bypass the evidence package.\n",
        },
        force=args.force,
    )


if __name__ == "__main__":
    raise SystemExit(main())
