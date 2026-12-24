# Math Modeling Evidence Harness

[![harness-ci](https://github.com/Leionel/math-model-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/Leionel/math-model-skill/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![python: 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)
[![schemas: 37](https://img.shields.io/badge/JSON%20schemas-37-lightgrey)](schemas)

[中文使用说明](references/usage/harness_walkthrough.md) · [中文操作手册与排障](references/usage/operating_reference_zh.md) · [分阶段 Agent Prompt](references/usage/staged_agent_prompts.md) · [Unified CLI / MCP / Dashboard Workflow](docs/UNIFIED_WORKFLOW.md)

**An MCP-compatible multi-agent execution framework with fail-closed gate recomputation, digest-bound artifact lineage, and human checkpoints.**

![How the Harness bounds an AI-assisted modeling run: analysis, modeling, experiment, writing and review, with every result traceable to a receipt](assets/poster_v1.png)

Agents reason, plan, draft, and review; the Harness decides what counts as a fact. Any agent — Codex, Claude Code, Cursor, or a custom loop — reaches the same verified runtime over MCP, while humans inspect the identical read-only state in the dashboard.

```text
   Agent layer            Problem Analyst · Modeling · Experiment · Paper
   (reasoning)            Reviewer · Compliance        + Orchestrator
                             │                       │
   MCP interface      scripts/mcp_server.py    (JSON-RPC/stdio)
   (one door)         13 read-only tools · 1 opt-in mutating tool
                             │                       │
   Harness runtime    harness CLI — 32 commands, one project root
                             │                       │
   Evidence layer     Gate Engine · Artifact DAG · Execution Receipts
   (deterministic)    Hash/Freshness · Evidence Registry · Validation
                      · Review Plane · Freeze / Submission Guard
                             │
   Human console      dashboard/ — read-only trace: gates, timeline,
                      lineage, receipts, reviews. No write path.
```

## Install

```bash
python -m pip install -r requirements-dev.txt
python -m pip install --no-deps -e .
harness --help          # Core Workflow + Human Oversight (fits on one screen)
harness --help-all      # All 32 commands grouped by workflow tier
```

## Choose your onboarding path

Pick one entry path based on what you want to do in the next 5 minutes:

| Path | Best for | Command | What you get |
| --- | --- | --- | --- |
| **1. 60-second synthetic demo** | Seeing the full `S0 → W2` chain and 6 concrete bypass probes in action | `python examples/end_to_end/run_demo.py --out tmp/demo-run` then `python dashboard/server.py --project tmp/demo-run --port 8765` | A complete synthetic run with `6/6` probe checks and a live read-only dashboard ([details](examples/end_to_end/README.md)) |
| **2. Guided walkthrough script** | Learning exact CLI commands on a retained project without faking approvals | `bash examples/user_walkthrough/run.sh` (Linux/macOS) or `./examples/user_walkthrough/run.ps1` (PowerShell) | Step-by-step printed commands covering `init`, `model --compile`, `figure`, `execute`, validation, and `freeze` with real M1 blockers kept intact ([details](examples/user_walkthrough/README.md)) |
| **3. Manual six-action CLI workflow** | Starting your own real competition project in a separate `PROJECT_ROOT` | `harness init` → `status` → `prepare` → `execute` → `check` → `submit` (plus `checkpoint approve` and `mode`) | Full control over your own project root; see the quick sequence below or [中文使用说明](references/usage/harness_walkthrough.md) |

### Manual six-action CLI workflow + human oversight

Every competition run advances through `S0 → M1 → P1 → P2 → W1 → W2 → S1 → F1` using six core commands and two human oversight commands (run `harness <cmd> --help` for inline stage code explanations):

```bash
# Core Workflow (recomputable facts; add --json for machine consumers)
harness init --project /path/to/project --competition cumcm --preset research
harness status --project /path/to/project --json
harness prepare M1 --project /path/to/project --json
harness execute --project /path/to/project --stage smoke \
  --covers-model M-Q1 --covers-question q1 --covers-contract-item EQ-Q1-OBJ \
  -- python model.py
harness check P1 --project /path/to/project --json
harness submit check --project /path/to/project --json

# Human Oversight (recorded explicitly; never relaxes a Gate)
harness checkpoint approve w1 --project /path/to/project --role "team-lead" --decision approve
harness mode auto --project /path/to/project --set-by "your-name"
```

Connect an external agent over MCP or monitor the same run in the read-only dashboard using the [Unified CLI / MCP / Dashboard Workflow](docs/UNIFIED_WORKFLOW.md).

## Core capabilities

- **Fail-closed gate recomputation**: `S0 → M1 → P1 → P2 → W1 → W2 → S1 → F1` verdicts are recomputed from files on disk; v2 control state forbids hand-written Gate PASS fields.
- **Execution receipts**: `harness execute` runs a real subprocess and records `argv`, `cwd`, exit code, timestamps, and optional input/output digests.
- **Digest-bound artifact lineage & freshness**: Editing a reviewed or upstream artifact marks downstream reviews stale and blocks `W2`.
- **Fresh review & auditable AI usage**: `harness review` binds an allow-listed bundle and rejects self-declared independence; AI usage starts `unknown` and must be explicitly confirmed or recorded.
- **Agent-agnostic MCP & read-only dashboard**: 13 read-only MCP tools (plus 1 opt-in mutating tool) with fail-closed root allowlisting, mirrored in `dashboard/` with no write path.

## Evaluation and known boundaries

```bash
python evaluation/redteam.py          # 12 reliability probes, no API key needed
python evaluation/ablation.py plan    # A/B/C ablation plan (pre-registered, NOT RUN)
```

Honest limits of the current implementation (see [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) for the full threat model and wording rules):

- **Receipts prove bytes, not provenance**: There is no external signature or witness; a byte-consistent rewrite of receipt `argv` is accepted.
- **Human checkpoint identity is self-declared**: The Harness verifies that a recorded human checkpoint decision exists (`--actor human`), not the cryptographic identity of the person who typed it.
- **`--fresh` is not an OS sandbox**: It binds bundle, working directory, receipt, and report; submission-grade review still requires a genuinely separate context or model.
- **Regression tests are not capability evidence**: Passing unit tests and demos verifies code paths and negative guards, not real-contest generalization.

## Documentation map

| Document | Purpose |
| --- | --- |
| [`docs/UNIFIED_WORKFLOW.md`](docs/UNIFIED_WORKFLOW.md) | End-to-end guide connecting CLI commands, MCP tools, and the read-only dashboard across one run |
| [`references/usage/harness_walkthrough.md`](references/usage/harness_walkthrough.md) | 给人看的中文使用说明：每一步该敲哪条命令、按什么顺序、留下什么产物 |
| [`references/usage/operating_reference_zh.md`](references/usage/operating_reference_zh.md) | 中文操作手册：进阶/兼容命令、Machine Views、三层模型、preset、v1 迁移、排障与开发检查 |
| [`references/usage/staged_agent_prompts.md`](references/usage/staged_agent_prompts.md) | 给指挥 Agent 的分阶段 Prompt（公共执行约束 + S0→M1 / M1→P2 / P2→W2） |
| [`SKILL.md`](SKILL.md) | Agent-facing workflow, Gate order, and progressive-disclosure entry file |
| [`docs/MCP_ARCHITECTURE.md`](docs/MCP_ARCHITECTURE.md) | MCP server transport, tool surface, and authority model |
| [`docs/DASHBOARD_DESIGN.md`](docs/DASHBOARD_DESIGN.md) | Read-only modeling workspace design and HTTP API |
| [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) | Threat actors, CI-replayed red-team probes, attestation gaps, and wording boundaries |
| [`docs/AGENT_CONTRACT.md`](docs/AGENT_CONTRACT.md) | Machine-checked `agents/*/agent.yaml` role contract rules |
| [`references/router.md`](references/router.md) | Progressively disclosed modeling, validation, figure, and writing references |
| [`evaluation/PREREGISTRATION.md`](evaluation/PREREGISTRATION.md) | Pre-registered A/B/C ablation design (not yet run) |
