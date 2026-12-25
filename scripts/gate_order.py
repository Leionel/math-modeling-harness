"""Single source of the v2 gate order.

This tuple used to be mirrored in ``harness.py``, ``harness_status.py``,
``qa/check_gates.py`` and ``mcp_tools/state.py``; any new gate or reorder had
to be applied four times or the surfaces drifted.  Import it from here — the
other modules re-export the same tuple so existing references keep working.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

GATE_ORDER = ("m1", "p1", "p2", "w1", "w2", "s1")

STAGE_DESCRIPTIONS: Mapping[str, str] = {
    "S0": "Safety snapshot and project initialization boundary",
    "M1": "Modeling contract, validation plan, and human gate check",
    "P1": "Minimal runnable smoke execution with captured receipt",
    "P2": "Full execution, independent validation, and results freeze",
    "W1": "Paper argument plan, claim-evidence map, and figure contracts",
    "W2": "Deterministic QA, math/visual checks, and fresh review plane",
    "S1": "Official competition rules check and submission staging package",
    "F1": "Final immutable submission package freeze",
}


def format_stage_help(stages: Iterable[str], *, title: str = "Stage codes:") -> str:
    """Format plain-language descriptions for a sequence of workflow stage codes."""

    lines = [title]
    for raw in stages:
        code = raw.upper()
        description = STAGE_DESCRIPTIONS.get(code, "")
        lines.append(f"  {code:<4}{description}")
    return "\n".join(lines)

