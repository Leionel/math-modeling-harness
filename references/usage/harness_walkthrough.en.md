# Harness Walkthrough

> [中文版](harness_walkthrough.md) · [English README](../../README.md)

This guide explains **how to operate the Harness**, not how to do mathematical modeling. For problem analysis, modeling methods, and paper writing, see [references/router.md](../router.md). This document answers one question: from an empty directory to submission-ready materials, which commands to run, in what order, and what artifacts they leave behind.

Every command below is a real CLI interface. When in doubt, `python scripts/harness.py <command> --help` is the source of truth. After an editable install (`python -m pip install --no-deps -e .`), you can run `harness` directly.

Keep one rule in mind: **Agents reason, write, and revise; the Harness decides what counts as a fact.** Every rule below is a concrete instance of that principle.

## First run: copy-and-run executable tutorial

Install the development dependencies first, then run from the Harness checkout root:

PowerShell:

```powershell
./examples/user_walkthrough/run.ps1
```

Linux / macOS bash:

```bash
bash examples/user_walkthrough/run.sh
```

Both commands execute the same teaching workflow, create and retain a unique temporary project, and print the real paths and full commands step by step. It covers model compilation, a figure brief with an explicit ID, execution receipts, independent validation, and full-parameter result freezing, while intentionally keeping M1 rule and human-checkpoint blockers intact. See [the executable tutorial guide](../../examples/user_walkthrough/README.en.md) for details. Commands below containing placeholders such as `<ROOT>` are **interface illustrations** — replace them with your actual paths and artifacts.

## Install and check the environment

```bash
python -m pip install -r requirements-dev.txt
python -m pip install --no-deps -e .
python scripts/harness.py --help
```

Check your environment before starting:

```bash
python scripts/harness.py doctor --project <PROJECT_ROOT> --offline --json
```

`doctor` reports what the Harness can **actually use**: Python interpreter, optional backends, and current stage requirements. It never downloads anything from the network (`--offline` makes that explicit). Human-readable output shows the interpreter path, missing items for the current stage, and repair commands (use `--lang en-US` or `HARNESS_LANG=en-US`, or let it read `competition_profile.json`). Pass `--stage M1` to focus on one stage, and `--verbose` to inspect later or optional tools. Running without `--stage` performs a base capability check and does not imply every Gate is runnable.

## Start a run

```bash
python scripts/harness.py init --project <PROJECT_ROOT> --competition mcm_icm --preset research
```

`init` writes four control JSON files — `run_manifest.json`, `competition_profile.json`, `artifact_dag.json`, and `run_index.json` — and scaffolds the human authoring Markdown documents, structured YAML templates (in English for `en-US` competitions such as `mcm_icm`/`apmcm`, or Chinese for `zh-CN` competitions such as `cumcm`), and working directories. Templates do not represent completed research or Gate verdicts. Explain decisions in Markdown first, then fill `.harness/authoring/*.yaml` and run the corresponding `--compile` command to produce machine IR; never hand-edit generated JSON.

The three presets are **capability profiles**, not difficulty tiers:

- `sprint` — minimal evidence chain;
- `research` — adds validation and review checks;
- `submission` — adds full editorial, bibliography, and submission immutability checks.

A preset can tighten Gate requirements, but **cannot disable** contest safety, human checkpoints, independent validation, result freezing, or submission immutability.

## Main workflow: one Gate at a time

| Task | Command | What it leaves behind |
| --- | --- | --- |
| Write model decisions | `harness model --project <ROOT>` | Editable model contract source; compile after editing |
| Break into coding tasks | `harness solve --project <ROOT> --tasks` | Implementation task list projected from the contract |
| Execute a real run | `harness execute --project <ROOT> --stage smoke -- <command>` | A receipt: argv, cwd, exit code, timestamps |
| Record contract coverage | Same as above with `--covers-model` / `--covers-question` / `--covers-contract-item` | Coverage verifiable by P1/P2 |
| Freeze numbers | See the full-parameter example below | Frozen results bound to the **selected receipt** |
| Plan and draft paper | `harness paper plan --project <ROOT>`, then `harness figure FIG-01 --project <ROOT>` | Paper plan, section drafts, figure briefs |
| Audit a draft | `harness paper audit --project <ROOT> --tex paper/main.tex --pdf paper/main.pdf --log paper/main.log --plan .harness/contracts/paper_plan.json --json` | Read-only TeX/PDF findings list (`gate_effect=none`) |
| Run review | `harness review --project <ROOT> --semantic` | `reports/review/*.json` with verdict and independence level |
| Recompute a Gate | `harness check --project <ROOT> W1` | Verdict, or exact reasons it is blocked |
| Run full W2 deterministic QA | `harness validate --project <ROOT>` | Gate checker results |
| Check submission package | `harness submit check --project <ROOT>` | Factual S1 verdict |

Two rules are worth remembering before your first run because they explain why the workflow is shaped this way.

Full-parameter result freeze example (replace every path and run ID with values from your actual run; the validation report must come from independent validation and the selected receipt must already exist):

```powershell
harness freeze --project '<ROOT>' --kind results --source '<RESULTS_JSON>' --output '<FROZEN_RESULTS_JSON>' --run-id '<RUN_ID>' --model-contract '<MODEL_CONTRACT_JSON>' --code '<SOLVER_FILE>' --validation '<VALIDATION_JSON>' --receipt '<FULL_RECEIPT_JSON>' --manifest '<ACTIVE_MANIFEST_JSON>'
```

**Numbers without a receipt cannot enter frozen results.** `freeze` never fabricates an execution; it binds only to an existing receipt. To verify that a run really reproduces, run `harness reproduce <receipt.json>`: it re-executes the recorded command and compares outputs byte for byte. That is the difference between "I ran it once" and "this is reproducible."

**Projections are not truth.** `harness prepare M1|W1|W2|S1` renders human-readable views (status summaries and checklists) from files on disk. It writes no verdicts, and editing a projection changes no facts.

`paper audit` can inspect an existing draft even while M1 is blocked, without compiling or running formal review. Exit code 0 means completed with no high-severity findings, 1 means completed with high-severity findings, and 2 means input error; omitted PDF, log, or plan inputs appear under `skipped_checks`. `source_binding` is `verified` only when both the build receipt's source tree and PDF digest match the current files. Formal W2 still requires registered paper artifacts, deterministic QA, independent review, and the human checkpoint.

`readiness_diagnostics` in `harness status --project <ROOT> --json` is a read-only pre-diagnostic: it groups unverified official rules, pending human decisions, the first formal Gate blocker, selected-receipt output byte drift, and current draft candidate issues. Output drift reuses P2's digest verification; unexecuted downstream Gates never receive fabricated PASS or FAIL values.

## When a human must explicitly approve

Some judgments cannot be inferred from files — whether a human reviewed model selection, verified paper claims, or checked the final PDF. Record those explicitly:

```bash
python scripts/harness.py checkpoint approve w1 --project <ROOT> \
  --role "team-lead" --decision approve
```

This appends a hash-chained decision artifact under `.harness/human_decisions/` and appends a row to `run_manifest.human_checkpoints`. The manifest row is control truth; the file is the evidence artifact.

The same command accepts `--actor human|agent` (default `human`):

```bash
python scripts/harness.py checkpoint approve w1 --project <ROOT> \
  --role "orchestrator" --decision approve --actor agent
```

**Gates requiring human confirmation only accept rows with `actor_class: human`.** Legacy rows recorded before this field existed are read as `human`, so older runs keep their checkpoints on upgrade.

Be clear about what this prevents and what it does not: it prevents an agent from accidentally clearing a human Gate under `--actor agent`, but it **cannot prevent** a caller from misrepresenting `--actor human`, because both `role` and `actor_class` are self-declared rather than cryptographically verified. Closing that gap requires pre-shared role keys or external identity tokens; `docs/THREAT_MODEL.md` §5.2 records this as an open gap.

## Operator mode: how far an agent may go

```bash
python scripts/harness.py mode auto --project <ROOT> --set-by "your-name"
```

Two modes are recorded in `run_manifest.control.operator_mode`, with every change appended to `operator_mode_history` (append-only):

- **`accept-edits`** — the agent proposes changes and you approve them step by step. Gate decisions always ask you.
- **`auto`** — all **recomputable** steps proceed without asking (running commands, capturing receipts, drafting and compiling artifacts). The agent still must stop at any Gate requiring human confirmation because it cannot record an effective human decision.

Operator mode is a declaration about agent behavior outside the Harness, so the Harness cannot enforce whether an external agent obeyed it. What it guarantees is: **mode never relaxes any Gate.** Its purpose is auditability — an unsupervised run cannot later be misrepresented as supervised, and mid-run mode switches stay in the history and dashboard timeline.

## When blocked by a Gate, run this first

Do not edit files blindly; inspect the blocker first:

```bash
python scripts/harness.py status --project <ROOT> --json
```

`status` reports `first_blocked_gate`, each blocker with its `next_action`, stale artifacts, and pending human checkpoints. Supply the missing evidence and re-run the named check command. `harness check` recomputes from disk every time, so there is no cache to clear and no state to manually reset.

If an upstream artifact changes after a review, downstream reviews become stale and affected Gates return to blocked/pending. **That is by design, not a bug to work around.**

## Watching a run

Inspect evidence by question (replace the path with your project):

```powershell
harness questions --project 'D:\contest-project' --question q2 --lang en-US
```

`question_id` must be explicitly declared in the compiled model contract. The workbench separates tasks, models, executed outputs, validation obligations, writer evidence, and actual TeX locations; missing writer packages or unregistered results remain unverified. After editing an authoring source, recompile and re-run the affected validation.

Start the read-only console:

```bash
python dashboard/server.py --project <ROOT> --port 8765
```

The console reads through the same MCP tools as any agent: Gate chain, blockers, timeline, artifact lineage, receipts, and reviews. It has no write path — every `POST` returns `405` and names the CLI producer command instead. Servable roots are constrained by `DASHBOARD_ALLOWED_ROOTS`.

The sidebar organizes Overview, Problem & models, Question outcomes, Runs & reviews, Paper & figures, Deliverables, and Environment & sources; the inspector shows explanations, producers, and dependencies. Deliverables filters, searches, downloads, and previews registered project files (unregistered files are not served; missing files return `404`). The top bar lets you pause polling, switch themes, and toggle Chinese/English; **raw diagnostic text and IDs remain verbatim Harness output** so evidence is never rewritten into words it did not emit.

## What the Harness will not do for you

- It will never fabricate a Gate PASS, receipt, hash, frozen result, or review verdict.
- It will never verify who typed `--role`. It records declarations, not attested identities.
- It will never prove your mathematics is right. A passing regression test proves a code path ran; it is neither a mathematical proof nor a capability benchmark.
