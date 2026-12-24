# Math Modeling Evidence Harness

[![harness-ci](https://github.com/Leionel/math-model-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/Leionel/math-model-skill/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![python: 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)
[![schemas: 37](https://img.shields.io/badge/JSON%20schemas-37-lightgrey)](schemas)

[中文文档 (README.zh-CN.md)](README.zh-CN.md) · [Human Walkthrough](references/usage/harness_walkthrough.en.md) · [Executable Tutorial](examples/user_walkthrough/README.en.md)

**A MCP-compatible multi-agent execution framework with deterministic
verification, artifact provenance, and human oversight.**

![How the Harness bounds an AI-assisted modeling run: analysis, modeling,
experiment, writing and review, with every result traceable to a receipt](assets/poster_v1.png)

Mathematical modeling is the first domain-specific testbed. What the project
actually builds is infrastructure for long-running agents: any agent — Codex,
Claude Code, Cursor, or your own loop — reaches the same verified runtime through
MCP, and a human watches the identical read path in a console.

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

Agents reason, plan, generate and review. The Harness decides what is a fact.
No agent, and no agent conversation, can write a Gate PASS, a receipt, a hash,
a frozen result or a review verdict — and neither can the dashboard.

### Core capabilities

| | |
| --- | --- |
| **Deterministic Gates** | `S0 → M1 → P1 → P2 → W1 → W2 → S1 → F1`. Each verdict is recomputed from files on disk at read time; v2 control state has no field that could hold a hand-written PASS. |
| **Execution receipts** | `harness execute` runs a real subprocess and captures argv, cwd, exit code, timestamps and optional input/output digests. A number with no receipt behind it cannot reach a frozen result. |
| **Artifact DAG with hash-driven freshness** | Editing a reviewed artifact invalidates the review; `W2` refuses a stale review, and the selective-rerun plan names the downstream work. |
| **Fresh review with enforced independence** | `harness review` materializes an allow-listed bundle, runs a backend from that directory, and refuses a report that self-declares its independence level. |
| **Auditable AI usage** | Three-state declaration, per-use records that must point at a stored interaction transcript, and human verification before strict promotion. |
| **Agent-agnostic access** | 13 read-only MCP tools (`get_run_state`, `check_gate`, `verify_artifact`, …) with a fail-closed root allowlist, plus a read-only console that renders the *same* tool calls. Agent and human cannot see two different worlds. |

### Why this is not another multi-agent chat

LangGraph-style demos prove that agents can *talk*. They do not prove the
output is true, traceable, or recoverable after a failure. Here the value is
not the number of agents — it is that the deterministic layer bounds them:

- **Agents cannot bypass a Gate.** A hand-written `gates.m1.status = "pass"` is
  rejected as forbidden duplicated state, and the Gate still fails on its facts.
  Verified by `evaluation/redteam.py`, not by an `if` in a prompt.
- **Results come from execution.** Re-freezing the same numbers from a
  free-text command produces a result that `P2` refuses as unbound.
- **Claims need evidence.** An unevidenced figure in the abstract is refused by
  deterministic QA even after a fresh re-review.
- **Role scope is machine-checked.** `harness agents check` fails if any of the
  seven `agents/*/agent.yaml` contracts names a tool, artifact role, output
  schema, reference file or Gate that this repository does not actually have.
- **Limits are published, not hidden.** The evaluation records what is *not*
  enforced today (see [Known boundaries](#known-boundaries-read-this)).

### 60-second demo

```bash
python -m pip install -r requirements-dev.txt
python -m pip install --no-deps -e .
python examples/end_to_end/run_demo.py --out tmp/demo-run
python dashboard/server.py --project tmp/demo-run --port 8765   # http://127.0.0.1:8765/
```

The driver builds a real project, runs real processes, freezes a real result,
has a fresh-context reviewer review it, and then attempts five concrete
bypasses plus one positive traceability check. Each row is decided by the
Harness's own exit code:

```text
  [    HELD] an agent cannot pass a Gate by editing state
  [    HELD] a frozen result must come from a captured execution
  [    HELD] an upstream edit makes the downstream review stale
  [    HELD] review independence is bound by the Harness, not claimed
  [    HELD] a claim without evidence is blocked
  [    HELD] the final artifact traces to a real execution and the AI call is on record
  6/6 probe outcomes held
```

<!-- DEMO_GIF: tmp/demo-run plus the probe table above; record when hosting. -->

### Evaluation

```bash
python evaluation/redteam.py          # reliability probes, no API key needed
python evaluation/ablation.py plan    # A/B/C design: reports NOT_RUN until real runs exist
```

12 scenarios across 9 classes (gate bypass, fabricated evidence, stale
acceptance, unsupported claim, reviewer independence, AI disclosure, lineage,
human attention, traceability). Two outcomes are recorded as **documented gaps**
rather than wins. The A/B/C ablation that would compare single-prompt,
multi-agent-without-harness and multi-agent-with-harness is
[pre-registered](evaluation/PREREGISTRATION.md) and **NOT RUN**; nothing here
claims a capability benchmark.

### Known boundaries — read this

Honest limits of the current implementation:

- **Receipts prove bytes, not provenance.** There is no signature or external
  witness, so a rewrite that keeps every digest consistent is accepted:
  `argv` inside a bound receipt is not attested. Closing this needs an external
  trust anchor, not more prompts.
- **A human checkpoint is unattested.** `decided_by` is free text; the Harness
  requires that a decision exist, not that a specific person typed it.
- **`--fresh` is not an OS sandbox.** It binds bundle, working directory,
  receipt and report. A submission-grade reviewer still has to run in a
  genuinely separate context or model.
- **Regression tests are not capability evidence.** 738 tests prove the code
  paths and negative guards work. They prove nothing about real-contest
  generalization.
- **Full threat model.** `docs/THREAT_MODEL.md` lists the threat actors, every
  blocked attempt with the scenario that replays it in CI, the two attestation
  gaps above, and the wording this README may and may not use.

### Documentation map

| Start here | For |
| --- | --- |
| [`SKILL.md`](SKILL.md) | the agent-facing workflow, Gate order and principles |
| [`agents/*/agent.yaml`](agents) | the seven role contracts and their prohibitions |
| [`docs/AGENT_CONTRACT.md`](docs/AGENT_CONTRACT.md) | what the contract checker enforces, and what it does not |
| [`docs/MCP_ARCHITECTURE.md`](docs/MCP_ARCHITECTURE.md) | how an external agent reaches the Harness |
| [`docs/DASHBOARD_DESIGN.md`](docs/DASHBOARD_DESIGN.md) | the read-only console and why it has no approve button |
| [`examples/end_to_end/`](examples/end_to_end/README.md) | the runnable demo and its probe table |
| [`examples/user_walkthrough/README.en.md`](examples/user_walkthrough/README.en.md) | copy-and-run executable tutorial |
| [`evaluation/PREREGISTRATION.md`](evaluation/PREREGISTRATION.md) | the ablation design written before results |
| [`references/router.md`](references/router.md) | progressively disclosed method detail |
| [`references/usage/harness_walkthrough.en.md`](references/usage/harness_walkthrough.en.md) | human-facing command order, presets, and operator modes |
| [`README.zh-CN.md`](README.zh-CN.md) | full Chinese README and operating manual |

---

## Operating Manual

This section is the operational surface: commands, Gate semantics, presets,
migration, troubleshooting, and stage-scoped agent prompts.

Normal usage requires only one independent `PROJECT_ROOT`, one competition
seed (`cumcm`, `mcm_icm`, `apmcm`, or a custom YAML), and one preset (`sprint`,
`research`, or `submission`). Underlying scripts remain available in the debug
appendix. The Harness does not guess problem statements, fabricate results,
upload to contest portals, or treat regression tests as proof of award-winning
capability.

## 5–10 Minute Quickstart: Public Main Flow

The public surface converges on six actions: `init`, `status`, `prepare`,
`execute`, `check`, and `submit`. Gates still advance by competition stage
rather than running those six commands blindly once; every step operates on the
same independent `PROJECT_ROOT`. Pass `--json` for machine consumers; exit
codes always reflect factual status.

Run from the repository root:

```bash
python scripts/harness.py init \
  --project /work/math-q1 \
  --competition mcm_icm \
  --preset research

python scripts/harness.py status --project /work/math-q1 --json
python scripts/harness.py prepare M1 --project /work/math-q1 --json
python scripts/harness.py check M1 --project /work/math-q1 --json
python scripts/harness.py prepare P1 --project /work/math-q1 --json
python scripts/harness.py execute --project /work/math-q1 --stage smoke \
  --covers-model M-Q1 --covers-question q1 --covers-contract-item EQ-Q1-OBJ \
  -- python model.py
python scripts/harness.py check P1 --project /work/math-q1 --json
python scripts/harness.py submit check --project /work/math-q1 --json
```

`execute` captures a receipt from a real subprocess; `check` recomputes the
Gate from disk; `submit check` runs pre-submission factual verification without
uploading. W1/W2/S1 and F1 advance in Gate order by selecting the stage in
`prepare` and `check`. `status --json` and `context --json` also return
`ruleset_id` and matched file scope; matching IDs only indicate reusable rule
understanding — Gates and contract freshness are still recomputed normally.

CLI human-readable output (`doctor`, `questions`) automatically resolves
`en-US` or `zh-CN` from `--lang`, `HARNESS_LANG`, or `competition_profile.json`
while keeping `--json` payloads identical.

### Two Actions That Require a Human

Everything above is recomputable fact that a machine can run. Only two actions
require explicit human involvement and sit outside those six commands:

```bash
# Record a human decision. Gates requiring human confirmation only accept --actor human.
python scripts/harness.py checkpoint approve w1 --project /work/math-q1 \
  --role "team-lead" --decision approve

# Declare how far an agent is authorized to proceed on its own.
python scripts/harness.py mode auto --project /work/math-q1 --set-by "your-name"
```

`checkpoint approve` appends a hash-chained decision artifact and appends a
control-truth row to `run_manifest`; `--actor agent` marks an agent-recorded
row and **does not** clear any Gate that requires human confirmation. `mode`
supports `auto` (recomputable non-Gate actions proceed without per-step prompts)
and `accept-edits` (step-by-step approval). It writes only
`control.operator_mode` and its append-only history and **never relaxes any
Gate** — its purpose is ensuring an unsupervised run cannot later be
misrepresented as human-reviewed.

For the full human command sequence, preset boundaries, and troubleshooting
paths, see the [Human Walkthrough](references/usage/harness_walkthrough.en.md).
Once running, observe progress in the read-only `dashboard/` console.

## Advanced / Compatibility Commands

Additional entry points remain available for staged authoring, debugging,
review, freezing, and migration; `run` remains a compatibility alias for
`execute`.

For the short `harness` command, install locally in editable mode:

```bash
python -m pip install -r requirements-dev.txt
python -m pip install --no-deps -e .
harness --help
```

The `harness` console entry currently targets a local editable checkout;
standalone wheel packaging of schemas, references, assets, and templates is not
yet promised as a release distribution.

`init` writes four minimal **machine-state** files: `competition_profile.json`,
`run_manifest.json`, `artifact_dag.json`, and `run_index.json`. It does not
create dozens of empty JSON files or fabricate nonexistent models, results,
papers, or receipts. When missing, it scaffolds the human authoring surface
(`00_PROJECT_BRIEF.md`, `01_RESEARCH_NOTES.md`, `02_MODEL_DECISION.md`,
`03_SOLUTION_REPORT.md`, `paper/00_PAPER_PLAN.md`, `.harness/authoring/*.yaml`,
and empty `.harness/` directories) in English for `en-US` competitions (such as
`mcm_icm` and `apmcm`) or Chinese for `zh-CN` competitions (such as `cumcm`).
A newly initialized project stays blocked at M1 until real inputs, contracts,
validation plans, and human confirmation are supplied.

### Optional: Relocate v2 Control State to `.harness/state/`

To preserve legacy script compatibility, `init` currently places the four
control files at the project root. Existing v2 projects can generate a
read-only relocation plan first, then apply it explicitly:

```bash
python scripts/harness.py migrate --project /work/math-q1 --layout hidden --json
python scripts/harness.py migrate --project /work/math-q1 --layout hidden --apply --json
```

This moves and rewrites internal paths only for the four mutable control
documents; receipts, frozen results, evidence, and author documents are
untouched. No duplicate root control files may remain after migration;
`status`, `prepare`, `run`, `review`, and `model --compile` automatically
resolve `.harness/state/`.

`init` sets `ai_usage_state` to `unknown` rather than guessing `none` from an
empty array. When a human explicitly confirms no AI tools were used:

```bash
python scripts/harness.py ai confirm-none --project /work/math-q1 \
  --confirmed-by team-lead --reason "Verified team tool logs"
```

When external AI tools are used, log each use with `harness ai record`
(tool, model, stage, purpose, interaction transcript, adoption, human edits,
and verification method). Harness-triggered `--backend-cmd` reviews are logged
automatically as `pending` and require `harness ai verify --usage-id ...` after
human review. `record`, `verify`, and `confirm-none` refresh
`.harness/views/AI_USAGE_LEDGER.md`. Before `prepare S1`, `ai_usage_state` must
be resolved to `none` or `used`; `unknown` or unverified auto-records block
strict Gates.

### Human Working Surface: Author First, Project Machine State Second

`validate`, `review`, `freeze`, `doctor`, `setup`, `profile`, `migrate`, and
`research`/`model`/`solve`/`paper` remain available.

Authors and agents primarily work in `00_PROJECT_BRIEF.md`,
`01_RESEARCH_NOTES.md`, `02_MODEL_DECISION.md`, `03_SOLUTION_REPORT.md`,
`paper/`, and `figures/`. None of these are overwritten by `prepare`. When a
machine consumer needs IR, compile the explicit YAML source blocks:

```bash
python scripts/harness.py research --project /work/math-q1 --json
python scripts/harness.py model --project /work/math-q1 --json
python scripts/harness.py model --project /work/math-q1 --compile --json
python scripts/harness.py solve --project /work/math-q1 --stage smoke \
  --covers-model M-Q1 --covers-question q1 --covers-contract-item EQ-Q1-OBJ \
  -- python model.py
python scripts/harness.py paper plan --project /work/math-q1 --json
python scripts/harness.py paper plan --project /work/math-q1 --compile --json
python scripts/harness.py paper section create results.q1 --role results --project /work/math-q1 --json
python scripts/harness.py paper write results.q1 --project /work/math-q1 --json
python scripts/harness.py figure FIG-01 --semantic-type workflow --prepare-pptx --project /work/math-q1 --json
python scripts/harness.py context --stage paper:results.q1 --project /work/math-q1 --json
```

`model --compile` creates validated JSON IR only; it does not pass M1. `solve`
without a command reports that no computation ran. Section commands scaffold
only the named section. The figure router selects a locally inspected PPTX
source slide for conceptual diagrams and can stage a non-overwriting editable
copy; use `--diagram-backend drawio` only for an explicit native-XML fallback.
Data figures remain deterministic Python, and illustrations use image
generation. Each routed figure also returns `figure_reference_cards` aligned
with `semantic_type`; reference cards guide layout and visual encoding only and
never replace the current problem's data or Figure Contract.

`setup` writes only `.harness/views/SETUP_CARD.md` to verify project, profile,
and stage capabilities without executing commands, writing Gates, or adding new
approval points. `doctor --stage` blocks only on capabilities required by the
selected stage while keeping other missing tools visible as diagnostics.
`failures_summary` in `status --json` is derived on the fly from Gate, receipt,
DAG, and review state rather than acting as a new source of truth.

## Machine Views: Deterministic Projections for Human Review

```bash
python scripts/harness.py prepare M1 --project /work/math-q1 --json
python scripts/harness.py prepare W1 --project /work/math-q1 --json
python scripts/harness.py prepare W2 --project /work/math-q1 --json
python scripts/harness.py prepare S1 --project /work/math-q1 --json
```

These commands generate or refresh `M1_STATE.md`, `W1_STATE.md`, `W2_STATE.md`,
`PROJECT_BRIEF.md`, `APPENDIX_PLAN.md`, `AI_USAGE_LEDGER.md`, and
`SUBMISSION_STATE.md` under `.harness/views/`. Every view lists source SHA-256
digests and marks itself as a projection; hand-editing Markdown never passes a
Gate. `prepare S1` populates mutable `submission/staging/` and a disclosure
draft only — it never copies to `submission/final/`, never uploads, and never
claims `submission_ready`.

Continue execution in the same project root:

```bash
# Execute a real process and capture its receipt (stdout/stderr/exit code preserved)
python scripts/harness.py run --project /work/math-q1 --stage smoke \
  --covers-model M-Q1 --covers-question q1 --covers-contract-item EQ-Q1-OBJ \
  -- python model.py

# Without a backend, emit the bundle and manual routing instructions; import later via --recheck
python scripts/harness.py review --project /work/math-q1 --json
python scripts/harness.py review --project /work/math-q1 --recheck --json

# Optional local prose review: emits findings only; does not count toward W2 independence
python scripts/harness.py review --project /work/math-q1 \
  --human-prose --section results.q1 --json

# Fresh reviewer: launches subprocess from the bundle directory and binds execution to a receipt
python scripts/harness.py review --project /work/math-q1 --fresh \
  --backend-cmd "python /tools/reviewer.py" \
  --backend-kind ai --ai-tool-name Codex --ai-model gpt-5 --ai-provider OpenAI --json

# Once review evidence is current, run full W2 Gate (reusing deterministic QA)
python scripts/harness.py validate --project /work/math-q1 --strict

# Freeze results via the existing producer
python scripts/harness.py freeze --project /work/math-q1 --kind results \
  --source results.json --output frozen_results.json --run-id <run-id> \
  --model-contract model_contract.json --code model.py --validation validation.json

python scripts/harness.py profile --project /work/math-q1 --json
python scripts/harness.py doctor --project /work/math-q1 --json

# After manual portal submission, verify the portal receipt against F1 files/endpoint (read-only)
python scripts/harness.py submit receipt --project /work/math-q1 \
  --receipt submission_receipt.json --json
```

Use `--json` for agents and CI; without `--json`, `review` streams stage
progress to stderr and other commands emit human summaries. Exit codes reflect
factual status: a backend-less review waiting for a manual report returns
non-zero (`pending`), not success. `--fresh` binds bundle, working directory,
receipt, and report, but is not an OS sandbox; submission-grade runs still need
a genuinely separate context or independent model.

`check`/`validate --profile` is a compatibility assertion: it must match the
manifest's bound preset and cannot temporarily override Gate policy. Omit it in
normal operation.

Reviewer evidence scope and independence are separate axes. A report may narrow
`available_evidence_scope`, but cannot exceed what bound artifacts support;
out-of-scope blocker/high/medium findings must be marked
`requires_external_check`. The current review bundle supports up to
`result_artifacts`; free-text commands or the reviewer's own execution receipt
cannot prove model reproducibility.

## Stage-Scoped Prompts for Orchestrating Agents

Give the **Shared Execution Constraints** plus the active **Stage Prompt** to
Codex, Claude Code, or another coding agent. Different agents can run different
stages; each successor must hand off from persisted Harness state and on-disk
artifacts rather than trusting prior prose summaries. `PROJECT_ROOT` must be an
independent absolute path for the active problem.

### Shared Execution Constraints

Replace the five parameters at the top, then append one stage prompt.

```text
Use the existing Math Modeling Evidence Harness to complete the current stage's evidence-bound work.

Parameters:
- HARNESS_ROOT = <absolute path to math-modeling-harness>
- PROJECT_ROOT = <absolute path to the current competition project>
- COMPETITION = mcm_icm           # or cumcm / apmcm
- PRESET = research               # sprint / research / submission
- INPUTS = <absolute path to problem statement, data files, and user references>

Rules:
1. Read HARNESS_ROOT/SKILL.md completely, then load only the references needed for the current Gate via references/router.md.
2. Run all Harness commands from HARNESS_ROOT and write all competition artifacts inside PROJECT_ROOT. Never write project files into HARNESS_ROOT or edit Harness code, schemas, or tests.
3. From HARNESS_ROOT:
   If neither PROJECT_ROOT/run_manifest.json nor PROJECT_ROOT/.harness/state/run_manifest.json exists, run:
   python scripts/harness.py init --project "PROJECT_ROOT" --competition COMPETITION --preset PRESET --json
   Then always run:
   python scripts/harness.py doctor --project "PROJECT_ROOT" --offline --json
   python scripts/harness.py status --project "PROJECT_ROOT" --json
   Non-zero exit codes on an initialized project indicate real blockers; do not swallow them.
4. Stay strictly within the Gate range of the active stage prompt and preserve S0 -> M1 -> P1 -> P2 -> W1 -> W2 -> S1 -> F1. Always address the first blocker reported by status; never hand-edit manifests, receipts, hashes, DAG freshness, review verdicts, or Gate states.
   Run `prepare <STAGE>` before M1/W1/W2/S1 human reviews; projections assist review and never prove Gate PASS.
   Compile YAML authoring sources only when a machine consumer needs IR; `model --compile` never passes M1, and `solve` without a real command never proves computation.
   After upstream edits, run `solve --rerun-plan --changed <ID_OR_PATH> --json` and re-execute the affected runs.
5. For conceptual diagrams/workflows, default to inspected PPTX reference slides via `harness figure <ID> --semantic-type workflow --prepare-pptx --project "PROJECT_ROOT" --json`, edit the project copy, export, and perform final paper-scale review. Use `--diagram-backend drawio` only as an explicit fallback with a stated reason. Data figures must use deterministic plotting from real data. For `illustration`-routed figures, request/collect native image generation only when both tool capability and competition AI policy are explicitly confirmed; stop if either is `unknown`.
6. Stop downstream work and report immediately on missing inputs/data, unverified official rules, FAIL/ERROR commands, pending human checkpoints, hash drift, or insufficient evidence. Never fabricate data, citations, results, optimality, causal claims, award odds, or test status.
7. All model/code conclusions must trace back: paper claim -> evidence_registry -> frozen_results -> receipt/code -> raw data. Never mutate frozen artifacts in place; create a new version from the upstream Gate.
8. W2 `review` runs deterministic QA first and dispatches a reviewer only if QA passes. Same-context self-review is L0 only; submission requires at least one current L1+ or human L3 report. Editing the paper invalidates prior reviews.
9. Resolve `ai_usage_state` from `unknown` to `none` (`harness ai confirm-none`) or `used` (`harness ai record` + `harness ai verify` for any `pending` auto-logged review entries) before strict promotion.
10. After review evidence is current, run `harness validate --project "PROJECT_ROOT" --strict` and re-read `status --json`. Never commit, push, upload, or run Final Freeze without explicit user authorization.

Final report must include:
- Current preset, stage, first blocker, and factual Gate states;
- Exact commands executed and exit codes;
- Absolute paths of created/updated artifacts;
- Receipt IDs, selected run, frozen result, review report, and key hashes;
- Passed checks, failed/unrun checks, human todos, and residual risks;
- Figure routing details (PPTX source/copy/export, Draw.io fallback reason, or illustration request/AI entry/hash/review status);
- Explicit distinction between "research draft complete", "W2 passed", "submission ready", and "F1 frozen".
```

### Stage 1: Research & Modeling (S0 → M1)

```text
Current task: "Research & Modeling", scoped up to M1 (no solver coding or paper prose yet).

1. Read the problem statement, attachments, and competition profile; decompose sub-questions, I/O, data boundaries, and acceptance criteria.
2. Survey real literature within allowed sources, recording metadata_verified, content_verified, and publication_status_checked; never cite unsupported claims.
3. Compare a small set of viable models with rationale, assumptions, validity boundaries, failure modes, and Plan B.
4. Build a codable, falsifiable model contract via the authoring surface (symbols, equations, units, parameter sources, constraints, objective, I/O, and validation obligations).
5. Run `prepare M1`, review the modeling projection, and after human confirmation run `check M1 --profile PRESET --json`. Never fabricate implementation results or receipts.

Deliverables: problem analysis, source registry, model contract, validation plan, M1 status, and coding checklist. End with three paragraphs: why these models, how to falsify them, and what the coding agent should do next.
```

### Stage 2: Modeling Implementation (M1 → P1 → P2)

```text
Current task: "Modeling Implementation", starting from passed M1 and scoped up to P2 and Results Freeze (no paper prose yet).

1. Read status, model contract, validation obligations, and implementation checklist; map equations/assumptions to modules, I/O, and diagnostics.
2. Build a minimal runnable version and execute a real smoke run via `harness solve --stage smoke --covers-model ... --covers-question ... --covers-contract-item ... -- <command>`. Fix real failures before checking P1; never mock execution evidence.
3. Run full experiments, baselines, boundary tests, failure cases, and independent recomputation (out-of-sample, leakage, sensitivity, robustness, or extreme-value checks with explicit units and metric definitions).
4. Select one reproducible full run. After independent validation, freeze results with the Harness producer, build the evidence registry, and run `check P2`.

Deliverables: source code, environment, smoke/full receipts, validation report, selected run, frozen results, evidence registry, failure boundaries, P1/P2 status, and what the paper may and may not claim.
```

### Stage 3: Paper Writing (P2 → W1 → W2)

```text
Current task: "Paper Writing", starting from passed P2 and frozen results, scoped up to W2 (no S1, upload, or Final Freeze).

1. Run `prepare W1`. Establish the argument spine (problem -> method choice -> results -> validation -> limitations), claim-evidence map, page budget, figure plan, and section briefs before checking W1.
2. Draft cohesively with one Paper Writer. Abstract key numbers may come only from the evidence registry; keep symbols, units, significant figures, and terminology consistent across abstract, body, conclusions, and figures.
3. Enforce Figure Contracts: declare the claim, frozen data, chart-type rationale, and sub-question for every figure. Use deterministic plotting for data figures, PPTX/Draw.io for conceptual diagrams, and native image generation only for non-quantitative illustrations when permitted.
4. Strip all machine-facing writing traces (`ANCHOR-*`, `LOC-*`, internal claim IDs, TODOs, Gate names, routing notes, or agent instructions) from the final manuscript.
5. Run Reverse Outline, optional local `harness review --human-prose --section <id>`, consistency sweep, deterministic QA, math/citation/PDF/visual checks, then `prepare W2` and `review`.
6. Once review evidence is current, run `harness validate --strict` and re-read `status --json`.

Deliverables: paper source and PDF, paper plan, claim-evidence map, figure contracts, QA/review reports, and open issues, clearly distinguishing "draft complete", "W2 passed", and "submission ready".
```

## Directory Layout & Three-Layer Ownership

```text
project-root/
├── 00_PROJECT_BRIEF.md         # Human/agent project brief
├── 01_RESEARCH_NOTES.md        # Research, candidates, and exclusions
├── 02_MODEL_DECISION.md        # Model decisions; compiled to JSON IR when needed
├── 03_SOLUTION_REPORT.md       # Real execution and failure log
├── competition_profile.json    # Standalone competition rules contract (seed/unresolved/verified)
├── run_manifest.json           # v2 control plane: preset, roots, policy, checkpoints/safety
├── artifact_dag.json           # artifact_id, dependencies, lifecycle, live freshness
├── run_index.json              # Rebuildable projection: receipt IDs & selection
├── .harness/
│   ├── contracts/              # Default location for compiled contracts
│   ├── receipts/ evidence/ results/ reports/ indexes/ cache/
│   └── views/                  # Deterministic projections from prepare (not author docs)
├── receipts/                   # Produced by real subprocesses; never hand-written
├── figures/                    # Each figure starts with brief.md before selecting a backend
└── paper/                      # Contains 00_PAPER_PLAN.md and section-local drafts
```

Fixed three-layer ownership:

| Layer | Source of truth | Prohibited |
| --- | --- | --- |
| execution fact | `command_receipt` | Substituting manifest command text or copied exit codes |
| projection | `run_index` | Copying argv, acting as execution truth, or becoming a second digest registry |
| control decision | `run_manifest.control` | Flat Gate PASS fields or embedded competition profiles |

### Gate Chain

```text
S0 -> M1 -> P1 -> P2 -> W1 -> W2 -> S1 -> F1
```

Each Gate advances one decision: M1 (codable, falsifiable model and validation
plan), P1 (minimal real smoke), P2 (full run + independent recomputation +
freeze), W1 (claim/evidence plan), W2 (deterministic/math/writing/PDF/visual QA
plus real review plane under `reports/review/`), S1 (current-season rules and
submission staging), and F1 (immutable delivery binding). See
[Gate policy](references/workflow/gate_policy.md) and
[Review Execution Design](docs/REVIEW_EXECUTION_DESIGN.md).

Conceptual diagrams default to inspected PPTX reference slides in
[`assets/pptx_workflow`](assets/pptx_workflow/README.md). Five Draw.io
archetypes (`research_framework`, `computational_pipeline`,
`parallel_integration`, `method_architecture`, `iterative_optimization`) and
their [native XML samples](assets/drawio/archetypes/README.md) remain available
as an explicit fallback for native topology/XML QA:

```bash
python scripts/qa/check_drawio_delivery.py --project-root /work/math-q1 \
  --source figures/FIG-01/FIG-01.drawio
```

This checks `.drawio -> PDF -> pdfinfo -> PNG render` and reports
`status: not_available` (never PASS) when Draw.io or Poppler is absent.

## Three Presets

| Preset | Purpose | Hash / Check Posture |
| --- | --- | --- |
| `sprint` | Fast exploration and minimal smoke | Preserves identity, safety, human checkpoints, independent validation, and explicit freeze; avoids full-tree hashing |
| `research` | Default formal research chain | Selected run, independent validation, full evidence chain, selective I/O hashing |
| `submission` | Current-season contest delivery | Strict math/editorial checks, current template/bibliography, immutable final source/PDF/package |

Overrides are allow-listed capability adjustments only; they cannot disable
Contest Safety, human checkpoints, independent validation, result freezing, or
submission immutability, and never create a fourth preset.

## Competition Profiles & Rules

`competition_profiles/*.yaml` are maintainer seeds, not official rule evidence.
`harness init` creates a standalone profile marked `status: seed`; without a
verified official snapshot, S1/submission remains blocked. Attach an official
snapshot, URL, retrieval timestamp, endpoint, and page/AI/support/manual-check
semantics before verification. Never pass a prior season's profile, blog post,
chat log, or conservative local policy as current official rules.

## v1 Migration

Migration is explicit and non-destructive:

```bash
python scripts/harness.py migrate --project /work/legacy --json
```

Outputs go to `/work/legacy/migration_v2/` without overwriting legacy manifests,
frozen results, submission manifests, or historical receipts. Inspect
`migrated`, `inferred`, `unresolved`, `deprecated`, and
`manual_review_required`; unresolved items prevent promoting a run to research
or submission ready. Legacy command declarations without real receipts remain
`unresolved`.

## Hash Policy & Generated Evidence

Use SHA-256 only, with a single digest owner per artifact (DAG/metadata,
command receipt, `frozen_results.results_sha256`, or final submission
manifest). Hashes prove byte identity only — never leakage safety, mathematical
correctness, units, or causal claims. Follow:

```text
semantic validation -> accept -> freeze -> hash binding
```

Never edit generated evidence (receipts, indexes, DAG freshness, frozen
results, QA reports, claim inventories, or submission manifests) by hand;
re-run the producer instead.

## Benchmark & Precedent Boundaries

Regression tests prove code paths and negative guards; they are not a
capability benchmark. The capability benchmark plan lives in
[CAPABILITY_BENCHMARK_PLAN](docs/CAPABILITY_BENCHMARK_PLAN.md) and remains
unexecuted until real contest problems are run under matched A0/A1/A2 budgets.

Prior papers are quarantined under `references/precedents/cumcm/` and
`references/precedents/mcm-icm/` with provenance indexes; extract reusable
mechanisms into `references/precedents/pattern-cards/` before Writer use. Raw
precedent papers never enter current evidence registries or claim inventories.
See [`precedent_policy.md`](references/research/precedent_policy.md).

## Troubleshooting

| Symptom | Action |
| --- | --- |
| `status` shows M1 blocked | Add verified profile snapshot, model/evidence contract, and M1 human checkpoint; never edit `manifest.gates` |
| Profile is `seed`/`unresolved` | Bind a verifiable official rules snapshot and re-check |
| Missing or multiple selected receipts | Rebuild selection per `control.selection_policy`; never copy `exit_code` |
| DAG stale / immutable drift | Inspect actual files and producer receipts, create a new version, and re-run downstream Gates |
| `migrate` reports manual review | Resolve page limits, receipts, profile, or artifact collisions manually; never edit the report to pass |
| CLI reports missing dependency | Run `python scripts/harness.py doctor --lang en-US`, install `requirements-dev.txt`, and retry |
| `validate` fails | Keep raw checker stdout/stderr and exit code; fix the artifact named by the Gate |
| `ai_usage_state` is `unknown` | Log real uses with `harness ai record`, or confirm none with `harness ai confirm-none` |
| Reviewer AI entry is `pending` | After human review, run `harness ai verify --usage-id ... --human-changes "..."` |
| `submission/final/` is empty after `prepare S1` | Expected; `staging/` is mutable and only the F1 producer writes immutable `final/` |

## Debug Appendix

Normal usage does not require memorizing 14 low-level path flags. Use the
underlying checkers directly only when debugging:

```bash
python scripts/doctor.py --offline --project-root /work/math-q1
python scripts/qa/check_gates.py --manifest run_manifest.json --project-root /work/math-q1 --gate M1 --strict
python scripts/qa/run_deterministic_qa.py --manifest run_manifest.json --project-root /work/math-q1 --output reports/deterministic_qa.json --force
python scripts/qa/check_artifact_dag.py --dag artifact_dag.json --project-root /work/math-q1 --strict
```

For full contract, validation, writing, figure, literature, and submission
details, load on demand from the [reference router](references/router.md).

## Development Checks

```bash
python -m unittest discover -s tests -q
python scripts/harness.py agents check
python evaluation/redteam.py
python -c "import json; from pathlib import Path; [json.loads(p.read_text(encoding='utf-8')) for p in Path('schemas').glob('*.schema.json')]"
ruff check <each modified .py file>
```

Report actual command results honestly; unrun full regressions, real
benchmarks, PDF visual reviews, or contest submissions must never be reported
as complete.
