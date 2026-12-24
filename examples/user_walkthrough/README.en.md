# Executable Walkthrough Tutorial

> [中文版](README.md) · [English Harness Walkthrough](../../references/usage/harness_walkthrough.en.md)

Run from the Harness checkout root after installing `requirements-dev.txt`. The script creates and retains a unique temporary project without touching any real contest project or overwriting existing files.

PowerShell:

```powershell
./examples/user_walkthrough/run.ps1
```

Linux / macOS bash:

```bash
bash examples/user_walkthrough/run.sh
```

To choose a specific Python interpreter, pass `-Python '<interpreter path>'` in PowerShell or set the `PYTHON` environment variable in bash. `run.py` locates the Harness from its own file path, so it can also be launched by absolute path from outside the repository.

## What it actually executes

1. Runs public `harness init` to create the control plane and reads the generated run ID.
2. Runs `doctor --stage M1` to inspect the environment and `model` to initialize the authoring entry point.
3. Writes an explicit teaching contract to YAML and compiles it to JSON via `model --compile`; the toy model minimizes `(x - 3)^2` over nine integer points, and `ready` is only a teaching authoring declaration.
4. Runs `figure FIG-Q2 --semantic-type trend` to scaffold a figure brief (without claiming an image was generated).
5. Runs the solver via `execute`, capturing real stdout/stderr and a selected full receipt.
6. Runs an independent analytic check via a second `execute` call: squares are non-negative and zero occurs only at `x = 3`. The validation report is recomputed by `validation/evaluate_obligations.py` rather than hand-written.
7. Calls `freeze` with full parameters binding the model contract, solver code, independent validation report, real selected full receipt, and active manifest; freezing itself is executed through `execute --stage freeze` so it captures a receipt.
8. Runs `status` and `check M1` to verify that formal Gates remain blocked and no human checkpoint was forged.

The script prints every full command formatted for the active shell along with the actual interpreter and temporary project path. On failure it prints the last command and project location; on success it retains the project for dashboard inspection.

## Exploring the retained project

The printed `Project retained` path is a real project directory. Inspect `stdout_path`/`stderr_path` in `receipts/full.json`, start `dashboard/server.py` against that directory, or run `harness questions --lang en-US` to view question-level tasks, validation, and paper eligibility. This walkthrough deliberately does not complete official rule verification, human model approval, paper planning, writer packaging, independent review, or formal submission; none of those can be inferred from the teaching frozen result.

Full competition delivery depends on verified current-season rules, an actual paper, build receipts, independent review, and explicit human decisions. Blockers are intentionally preserved instead of simulating an auto-passing chain with synthetic approvals.

## Verification scope

`tests/test_user_walkthrough.py` runs the same public script from outside the repository in a temporary directory containing spaces and non-ASCII characters, checking CLI exit codes, emitted files, solver stdout, validation reports, and formal blockers. CI runs the bash entry point in the Ubuntu `unit` job and the PowerShell entry point in `windows-light`.
