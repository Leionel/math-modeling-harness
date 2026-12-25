# Unified Competition Workflow: CLI, MCP, and Dashboard

[Back to README](../README.md) · [MCP Architecture](MCP_ARCHITECTURE.md) · [Dashboard Design](DASHBOARD_DESIGN.md) · [中文使用说明](../references/usage/harness_walkthrough.md) · [Threat Model](THREAT_MODEL.md)

This guide connects all three Harness surfaces across one competition run (`S0 → M1 → P1 → P2 → W1 → W2 → S1 → F1`) so human operators and external agents share one mental model.

## Three surfaces, one truth layer

| Surface | Entry point | Authority | Typical user |
| --- | --- | --- | --- |
| **CLI** | `harness` (`scripts/harness.py`) | Runs producers, captures receipts, compiles contracts, records human checkpoints and operator mode, recomputes Gates | Human team members and scripted automation |
| **MCP server** | `scripts/mcp_server.py` (JSON-RPC/stdio) | Read-only by default (13 tools) within `MATH_HARNESS_ALLOWED_ROOTS`; 1 opt-in mutating tool (`request_review`) when server-enabled | External reasoning agents (Codex, Claude Code, Cursor, custom loops) |
| **Dashboard** | `python dashboard/server.py --project <ROOT> --port 8765` | Strictly read-only (`POST /*` returns 405); renders the same `get_run_state` and `list_artifacts` answers as MCP | Human operators inspecting blockers, lineage, receipts, and reviews |

All three surfaces read the same project root and recompute Gate verdicts from files on disk. Neither an agent over MCP nor a human in the dashboard can write a Gate PASS, forge a receipt, or approve a checkpoint through the browser.

## Startup checklist

1. **Initialize and check the environment (CLI)**:
   ```bash
   harness init --project <PROJECT_ROOT> --competition cumcm --preset research
   harness doctor --project <PROJECT_ROOT> --stage M1
   harness mode accept-edits --project <PROJECT_ROOT> --set-by "<operator>"
   ```
2. **Expose the project root to your agent (MCP)**:
   - Set `MATH_HARNESS_ALLOWED_ROOTS=<PROJECT_ROOT>` before starting `scripts/mcp_server.py` (unset/empty denies all calls; see [MCP Architecture](MCP_ARCHITECTURE.md)).
   - Only set `MATH_HARNESS_ALLOW_REVIEW_TOOL=1` and `MATH_HARNESS_REVIEW_BACKEND=...` if you want the agent to trigger `request_review`.
3. **Open the read-only console (Dashboard)**:
   ```bash
   python dashboard/server.py --project <PROJECT_ROOT> --port 8765
   ```
   Open `http://127.0.0.1:8765/` to watch Gate status, diagnostics, receipts, and artifacts live.

## Stage-by-stage workflow across CLI, MCP, and Dashboard

| Stage | Goal | CLI (Human / Producer) | MCP (External Agent) | Dashboard (Read-Only View) |
| --- | --- | --- | --- | --- |
| **S0** | Project init & environment boundary | `harness init`, `harness doctor --stage S0`, bind official competition profile snapshot | `doctor`, `get_run_state` to inspect active layout and initial blockers | **Overview** + **Environment & sources** show seed vs. verified profile status |
| **M1** | Model contract, validation plan & human decision | `harness research`, `harness model --compile`, `harness prepare M1`, `harness checkpoint approve m1 --role <role> --decision approve`, `harness check M1` | `research_status`, `research_context`, `model_status`, `get_run_state`, `check_gate` | **Problem & models** shows compiled model contracts and pending M1 human checkpoint |
| **P1** | Minimal runnable smoke execution | `harness solve --tasks`, `harness execute --stage smoke --covers-model ... -- <cmd>`, `harness check P1` | `solve_status`, `list_artifacts`, `check_gate` | **Runs & reviews** shows smoke receipt, exit code, and stdout/stderr preview |
| **P2** | Full run, independent validation & results freeze | `harness execute --stage full --selected -- <cmd>`, run independent validation, `harness freeze --kind results ...`, `harness check P2` | `list_artifacts`, `verify_artifact`, `check_gate` | **Deliverables** & **Runs & reviews** trace `frozen_results` → selected receipt → source code |
| **W1** | Paper argument plan, claims & figure contracts | `harness paper plan --compile`, `harness figure <ID>`, `harness prepare W1`, `harness checkpoint approve w1 --role <role> --decision approve`, `harness check W1` | `paper_status`, `get_run_state`, `check_gate` | **Paper & figures** displays question workbench links and claim/figure registration |
| **W2** | Deterministic QA, draft audit & fresh review | `harness paper audit --tex ...`, `harness prepare W2`, `harness review` (or `--fresh --backend-cmd ...`), `harness ai verify ...`, `harness check W2` | `validate_current_stage`, `ai_status`, opt-in `request_review`, `check_gate` | **Runs & reviews** displays review independence level, findings, and staleness on edits |
| **S1** | Competition rules check & submission staging | Resolve AI declaration (`harness ai confirm-none` or `record`/`verify`), `harness prepare S1`, `harness submit check` | `submission_check`, `ai_status`, `get_run_state` | **Overview** & **Deliverables** show staging artifacts and remaining S1 blockers |
| **F1** | Immutable final package & portal receipt check | `harness freeze --kind submission ...`, manual portal upload, `harness submit receipt --receipt <file>` | `verify_artifact`, `get_run_state` | **Deliverables** shows immutable final package metadata (no upload or freeze button) |

## Truth boundaries to keep in mind

- **Dashboard copies commands, never executes them**: Clicking a diagnostic in the dashboard copies the exact CLI recheck or compile command for your shell; execution always happens via the CLI.
- **Human checkpoints stay on the CLI**: `harness checkpoint approve <stage> --role <role> --decision approve` writes an append-only decision artifact and manifest row. Agent-declared rows (`--actor agent`) never satisfy a human Gate.
- **Known attestation limits**: Receipt provenance and self-declared human checkpoint identity are not externally attested; see [Threat Model](THREAT_MODEL.md) §5–§6 for exact boundaries and allowed wording.
