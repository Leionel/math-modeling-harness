#!/usr/bin/env python3
"""Read/query MCP facade over ``scripts/harness.py`` for DeepSeek Harness sessions.

Implements the minimal Model Context Protocol surface consumed by
``@deepseek-ai/dsh-mcp-client``: newline-delimited JSON-RPC 2.0 over stdio with
``initialize``, ``tools/list``, and ``tools/call``. The official ``mcp`` package
is deliberately not a dependency: this facade only bridges high-intent
read/check tools (Phase 0 decision in docs/DSH_PLUGIN_INTEGRATION_WORKPLAN_2026-08-22.md).

Safety contract (P0):

- Every tool takes an explicit ``project_root``; the server never assumes its
  own working directory is the project root.
- Roots are canonicalized and must sit inside ``MATH_HARNESS_ALLOWED_ROOTS``
  (an ``os.pathsep``-separated list). An unset or empty variable denies every
  call; out-of-tree paths are rejected with the reason echoed back.
- Every child process runs with ``cwd=project_root`` and forced UTF-8.
- Checker verdicts pass through verbatim: the server reports the child's exit
  code and output and never translates a FAIL into a PASS. ``isError`` marks
  execution failures only (bad arguments, rejected roots, timeouts), never a
  checker verdict.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, TypeVar

if __package__:
    from .redaction import redact_text
else:
    from redaction import redact_text

HARNESS_REPO = Path(__file__).resolve().parent.parent
HARNESS_CLI = HARNESS_REPO / "scripts" / "harness.py"
ALLOWED_ROOTS_ENV = "MATH_HARNESS_ALLOWED_ROOTS"
CALL_TIMEOUT_SECONDS = 55
PROTOCOL_VERSION = "2025-03-26"
SERVER_NAME = "math_harness"
SERVER_VERSION = "1.1.0"
# When set, the session serves only the tools the named role's contract compiles to.
AGENT_ROLE_ENV = "HARNESS_AGENT_ROLE"
GATES = ("M1", "P1", "P2", "W1", "W2", "S1")

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

if __package__:
    from . import mcp_tools
else:
    import mcp_tools

from artifact_dag_projector import project_artifact_dag  # noqa: E402
from project_layout import resolve_control_path  # noqa: E402
from runtime import read_api  # noqa: E402

_T = TypeVar("_T")
_STDIO_CAPTURE_LOCK = threading.Lock()
READ_API_TOOLS = frozenset({"research_status", "validate_current_stage", "submission_check"})

PARSE_ERROR = -32700
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


class ToolCallError(Exception):
    """A tool call cannot be executed; the reason is reported to the caller."""


def allowed_roots(env: Mapping[str, str] | None = None) -> list[Path]:
    """Canonicalize the configured allowlist; an empty configuration denies all."""

    source = os.environ if env is None else env
    raw = source.get(ALLOWED_ROOTS_ENV, "")
    roots: list[Path] = []
    for item in raw.split(os.pathsep):
        candidate = item.strip()
        if candidate:
            roots.append(Path(candidate).expanduser().resolve())
    return roots


def is_within(child: Path, ancestor: Path) -> bool:
    """Containment check that is case-insensitive where the OS is."""

    child_text = os.path.normcase(str(child))
    ancestor_text = os.path.normcase(str(ancestor))
    return child_text == ancestor_text or child_text.startswith(ancestor_text.rstrip(os.sep) + os.sep)


def ensure_allowed(project_root: Any, env: Mapping[str, str] | None = None) -> Path:
    """Return the canonical project root or raise :class:`ToolCallError`."""

    raw = os.fspath(project_root) if isinstance(project_root, (str, os.PathLike)) else ""
    if not isinstance(raw, str) or not raw.strip():
        raise ToolCallError("project_root must be a non-empty string path")
    canonical = Path(raw).expanduser().resolve()
    roots = allowed_roots(env)
    if not roots:
        raise ToolCallError(
            f"rejected: {ALLOWED_ROOTS_ENV} is unset or empty, so every project_root is denied "
            "(fail-closed whitelist); configure it in the MCP row's env before use"
        )
    for root in roots:
        if is_within(canonical, root):
            return canonical
    listing = os.pathsep.join(str(root) for root in roots)
    raise ToolCallError(f"rejected: project_root {canonical} is outside the allowed roots [{listing}]")


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "exit_code": {"type": "integer"}, "stdout": {"type": "string"}, "stderr": {"type": "string"}},
    "required": ["ok", "exit_code", "stdout", "stderr"],
}


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"name": name, "description": description, "inputSchema": _schema(properties, required), "outputSchema": OUTPUT_SCHEMA}


PROJECT_ROOT_PROPERTY: dict[str, Any] = {
    "project_root": {
        "type": "string",
        "description": "Absolute path of the contest project root; must be inside MATH_HARNESS_ALLOWED_ROOTS.",
    }
}


def _build_research_status(arguments: Mapping[str, Any]) -> list[str]:
    return ["status"]


def _build_research_context(arguments: Mapping[str, Any]) -> list[str]:
    stage = arguments.get("stage")
    if not isinstance(stage, str) or not stage.strip():
        raise ToolCallError("stage must be one of research / model / solve / paper:<section>")
    return ["context", "--stage", stage]


def _build_model_status(arguments: Mapping[str, Any]) -> list[str]:
    return ["model"]


def _build_solve_status(arguments: Mapping[str, Any]) -> list[str]:
    return ["solve"]


def _build_paper_status(arguments: Mapping[str, Any]) -> list[str]:
    return ["paper", "plan"]


def _build_validate_current_stage(arguments: Mapping[str, Any]) -> list[str]:
    gate = arguments.get("gate")
    if gate not in GATES:
        raise ToolCallError(f"gate must be one of {', '.join(GATES)}")
    argv = ["check", gate]
    if arguments.get("strict") is True:
        argv.append("--strict")
    return argv


def _build_submission_check(arguments: Mapping[str, Any]) -> list[str]:
    argv = ["submit", "check"]
    if arguments.get("strict") is True:
        argv.append("--strict")
    return argv


def _build_doctor(arguments: Mapping[str, Any]) -> list[str]:
    argv = ["doctor", "--offline"]
    stage = arguments.get("stage")
    if stage is not None:
        if stage not in ("S0", "M1", "P1", "P2", "W1", "W2", "S1", "F1"):
            raise ToolCallError("stage must be one of S0 / M1 / P1 / P2 / W1 / W2 / S1 / F1")
        argv.extend(["--stage", str(stage)])
    return argv


def _build_ai_status(arguments: Mapping[str, Any]) -> list[str]:
    return ["ai", "status"]


FACADE_TOOLS: list[dict[str, Any]] = [
    _tool(
        "research_status",
        "Read-only factual status projection of a v2 harness project (gates, pending human checkpoints, stale artifacts).",
        PROJECT_ROOT_PROPERTY,
        ["project_root"],
    ),
    _tool(
        "research_context",
        "Show the minimal stage-local context plan before authoring a stage.",
        {**PROJECT_ROOT_PROPERTY, "stage": {"type": "string", "description": "research, model, solve, or paper:<section>"}},
        ["project_root", "stage"],
    ),
    _tool(
        "model_status",
        "Model-decision authoring surface state (reads 01_RESEARCH_NOTES.md, targets 02_MODEL_DECISION.md).",
        PROJECT_ROOT_PROPERTY,
        ["project_root"],
    ),
    _tool(
        "solve_status",
        "Solve-stage surface state (reads 02_MODEL_DECISION.md, targets 03_SOLUTION_REPORT.md); runs no computation.",
        PROJECT_ROOT_PROPERTY,
        ["project_root"],
    ),
    _tool(
        "paper_status",
        "Paper-plan surface state (targets paper/00_PAPER_PLAN.md when absent).",
        PROJECT_ROOT_PROPERTY,
        ["project_root"],
    ),
    _tool(
        "validate_current_stage",
        "Run one existing deterministic Gate checker (M1/P1/P2/W1/W2/S1) and pass its JSON verdict and exit code through verbatim.",
        {**PROJECT_ROOT_PROPERTY, "gate": {"type": "string", "enum": list(GATES)}, "strict": {"type": "boolean", "description": "Enable strict mode."}},
        ["project_root", "gate"],
    ),
    _tool(
        "submission_check",
        "Run the existing factual S1 submission checker and pass its JSON verdict and exit code through verbatim.",
        {**PROJECT_ROOT_PROPERTY, "strict": {"type": "boolean", "description": "Enable strict mode."}},
        ["project_root"],
    ),
    _tool(
        "doctor",
        "Check Python, optional dependencies, schemas, and critical files for a project root.",
        {**PROJECT_ROOT_PROPERTY, "stage": {"type": "string", "enum": ["S0", "M1", "P1", "P2", "W1", "W2", "S1", "F1"], "description": "Optional workflow stage whose required capabilities should be evaluated."}},
        ["project_root"],
    ),
    _tool(
        "ai_status",
        "Show the current tri-state AI usage declaration recorded in the run manifest.",
        PROJECT_ROOT_PROPERTY,
        ["project_root"],
    ),
]

TOOL_BUILDERS = {
    "research_status": _build_research_status,
    "research_context": _build_research_context,
    "model_status": _build_model_status,
    "solve_status": _build_solve_status,
    "paper_status": _build_paper_status,
    "validate_current_stage": _build_validate_current_stage,
    "submission_check": _build_submission_check,
    "doctor": _build_doctor,
    "ai_status": _build_ai_status,
}

# Shared dependencies handed to computed handlers so this module stays the only
# place that knows about processes, roots and redaction.
MODULE_CTX: dict[str, Any] = {
    "HARNESS_CLI": HARNESS_CLI,
    "SCHEMA_DIR": HARNESS_REPO / "schemas",
    "ToolCallError": ToolCallError,
    "project_artifact_dag": project_artifact_dag,
    "read_api": read_api,
    "resolve_control_path": resolve_control_path,
    "run_harness": None,  # bound below once the function is defined
}

MUTATING_TOOL_NAMES = frozenset(
    name for name, spec in mcp_tools.COMPUTED_TOOLS.items() if spec.get("mutating")
)

FACADE_TOOLS.extend(
    _tool(
        name,
        str(spec["description"]),
        {**PROJECT_ROOT_PROPERTY, **spec["properties"]},
        ["project_root", *spec["required"]],
    )
    for name, spec in sorted(mcp_tools.COMPUTED_TOOLS.items())
)


def tool_surface(include_mutating: bool = False) -> list[str]:
    """Every tool name this server can serve; used by the agent contract check."""

    names = set(TOOL_BUILDERS) | set(mcp_tools.COMPUTED_TOOLS)
    if not include_mutating:
        names -= MUTATING_TOOL_NAMES
    return sorted(names)


def build_argv(tool_name: str, arguments: Mapping[str, Any], project_root: Path) -> list[str]:
    """Compose the full harness.py argv for one facade call (used by tests too)."""

    builder = TOOL_BUILDERS.get(tool_name)
    if builder is None:
        raise ToolCallError(f"unknown tool: {tool_name}")
    return [sys.executable, str(HARNESS_CLI), *builder(arguments), "--project", str(project_root), "--json"]


def run_harness(argv: list[str], project_root: Path, timeout: float = CALL_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    """Run harness.py with cwd=project_root under forced UTF-8 and capture output."""

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(argv, cwd=str(project_root), capture_output=True, env=env, timeout=timeout, check=False)
    decode_errors = "backslashreplace"
    stdout = redact_text(completed.stdout.decode("utf-8", errors=decode_errors))
    stderr = redact_text(completed.stderr.decode("utf-8", errors=decode_errors))
    return completed.returncode, stdout, stderr


MODULE_CTX["run_harness"] = run_harness


def _redact_strings(value: Any) -> Any:
    """Apply redact_text to string leaves while preserving JSON structure."""

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [_redact_strings(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_strings(item) for key, item in value.items()}
    return value


def _run_with_timeout(fn: Callable[[], _T], timeout: float = CALL_TIMEOUT_SECONDS) -> _T:
    """Enforce CALL_TIMEOUT_SECONDS on an in-process handler across POSIX and Windows."""

    if timeout <= 0:
        raise TimeoutError(f"timed out after {timeout}s")
    if (
        threading.current_thread() is threading.main_thread()
        and hasattr(signal, "SIGALRM")
        and hasattr(signal, "setitimer")
    ):
        def _alarm(_signum: int, _frame: Any) -> None:
            raise TimeoutError(f"timed out after {timeout}s")

        previous_handler = signal.getsignal(signal.SIGALRM)
        previous_timer = signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, _alarm)
        signal.setitimer(signal.ITIMER_REAL, timeout)
        try:
            return fn()
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous_handler)
            if previous_timer != (0.0, 0.0):
                signal.setitimer(signal.ITIMER_REAL, *previous_timer)

    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised on caller thread
            box["error"] = exc

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(f"timed out after {timeout}s")
    if "error" in box:
        raise box["error"]
    return box["result"]


def _run_read_api_tool(
    name: str,
    arguments: Mapping[str, Any],
    project_root: Path,
    timeout: float = CALL_TIMEOUT_SECONDS,
) -> tuple[int, str, str]:
    """Execute status/gate facade tools directly through runtime.read_api."""

    def _invoke() -> tuple[int, str, str]:
        try:
            if name == "research_status":
                view = read_api.get_state(project_root)
                stdout = json.dumps(view.payload, ensure_ascii=False) + "\n"
                return view.exit_code, redact_text(stdout), ""
            gate = "S1" if name == "submission_check" else str(arguments["gate"])
            strict = arguments.get("strict") is True
            view = read_api.check_gate(project_root, gate, strict=strict)
            stdout = json.dumps(view.payload, ensure_ascii=False, indent=2) + "\n"
            return view.exit_code, redact_text(stdout), ""
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            payload = {"ok": False, "status": "error", "errors": [str(exc)]}
            return 2, redact_text(json.dumps(payload, ensure_ascii=False) + "\n"), ""

    return _run_with_timeout(_invoke, timeout)


def _run_harness_in_process(
    cli_argv: list[str],
    timeout: float = CALL_TIMEOUT_SECONDS,
) -> tuple[int, str, str]:
    """Invoke scripts/harness.py in-process while capturing and redacting streams."""

    import harness as harness_cli  # noqa: PLC0415

    def _invoke() -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with _STDIO_CAPTURE_LOCK, contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                code = int(harness_cli.main(cli_argv))
            except SystemExit as exc:
                raw_code = exc.code
                if raw_code is None:
                    code = 0
                elif isinstance(raw_code, int):
                    code = raw_code
                else:
                    err_buf.write(str(raw_code))
                    code = 1
        return code, redact_text(out_buf.getvalue()), redact_text(err_buf.getvalue())

    return _run_with_timeout(_invoke, timeout)


def policy_allowed_tools(role: str) -> set[str]:
    """The MCP tool names one agent role may call.

    The contract is the claim; the compiled policy is what this boundary
    enforces. An unknown role or an uncompilable contract raises rather than
    granting the default surface.
    """

    from agent_contracts import policy  # noqa: PLC0415 - policy imports this module

    return set(policy.compile_policy(role)["mcp_tools"])


def visible_tools(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Tools this server advertises right now.

    A mutating tool is listed only when the operator enabled it, so an agent
    cannot discover and try a capability that is off by default.
    """

    source = os.environ if env is None else env
    enabled = source.get(mcp_tools.review.ALLOW_ENV) == "1"
    tools = [tool for tool in FACADE_TOOLS if enabled or tool["name"] not in MUTATING_TOOL_NAMES]
    role = source.get(AGENT_ROLE_ENV)
    if role:
        allowed = policy_allowed_tools(role)
        tools = [tool for tool in tools if tool["name"] in allowed]
    return tools


def call_tool(
    name: Any,
    arguments: Any,
    env: Mapping[str, str] | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    """Execute one tools/call and return its MCP result envelope."""

    if not isinstance(name, str):
        raise ToolCallError("params.name must be a string")
    if name not in TOOL_BUILDERS and name not in mcp_tools.COMPUTED_TOOLS:
        raise ToolCallError(f"unknown tool: {name}")
    source = os.environ if env is None else env
    effective_role = role if role is not None else (source.get(AGENT_ROLE_ENV) or None)
    if effective_role is not None and name not in policy_allowed_tools(effective_role):
        raise ToolCallError(f"tool {name} is outside the policy of agent role {effective_role}")
    if name in MUTATING_TOOL_NAMES and source.get(mcp_tools.review.ALLOW_ENV) != "1":
        raise ToolCallError(
            f"{name} is disabled: set {mcp_tools.review.ALLOW_ENV}=1 on the server to enable a "
            "mutating tool"
        )
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise ToolCallError("params.arguments must be an object")
    project_root = ensure_allowed(arguments.get("project_root"), env)
    if name in mcp_tools.COMPUTED_TOOLS:
        ctx = {**MODULE_CTX, "env": dict(os.environ if env is None else env)}
        handler = mcp_tools.COMPUTED_TOOLS[name]["handler"]
        try:
            if name in MUTATING_TOOL_NAMES:
                payload = handler(project_root, arguments, ctx)
            else:
                payload = _run_with_timeout(lambda: handler(project_root, arguments, ctx), CALL_TIMEOUT_SECONDS)
        except (subprocess.TimeoutExpired, TimeoutError) as exc:
            raise ToolCallError(
                f"harness call timed out after {CALL_TIMEOUT_SECONDS}s; run long builds via background jobs instead"
            ) from exc
        redacted_payload = _redact_strings(payload)
        text = json.dumps(redacted_payload, ensure_ascii=False, indent=2)
        return {"content": [{"type": "text", "text": redact_text(text)}], "structuredContent": redacted_payload}
    try:
        argv = build_argv(name, arguments, project_root)
        if name in READ_API_TOOLS:
            exit_code, stdout, stderr = _run_read_api_tool(name, arguments, project_root)
        else:
            exit_code, stdout, stderr = _run_harness_in_process(argv[2:])
    except (subprocess.TimeoutExpired, TimeoutError) as exc:
        raise ToolCallError(f"harness call timed out after {CALL_TIMEOUT_SECONDS}s; run long builds via background jobs instead") from exc
    text = stdout if stdout.strip() else stderr
    structured = {"ok": exit_code == 0, "exit_code": exit_code, "stdout": stdout, "stderr": stderr}
    return {"content": [{"type": "text", "text": text}], "structuredContent": structured}


class StdioSession:
    """One stdio MCP session; each DSH preset row spawns its own instance."""

    def __init__(self, reader: Any, writer: Any, env: Mapping[str, str] | None = None) -> None:
        self._reader = reader
        self._writer = writer
        self._env = env

    def serve(self) -> None:
        for raw_line in iter(self._reader.readline, b""):
            line = raw_line.strip()
            if not line:
                continue
            responses: list[dict[str, Any]] = []
            try:
                message = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                responses.append(self._error(None, PARSE_ERROR, "parse error: request line is not valid JSON"))
            else:
                batch = message if isinstance(message, list) else [message]
                for item in batch:
                    response = self._handle(item)
                    if response is not None:
                        responses.append(response)
            for response in responses:
                self._write(response)

    def _handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, Mapping):
            return self._error(None, PARSE_ERROR, "parse error: request is not an object")
        identifier = message.get("id")
        method = message.get("method")
        if method is None:
            # A pure response or notification without a method carries no work.
            return None
        params = message.get("params") or {}
        if method == "initialize":
            requested = params.get("protocolVersion") if isinstance(params, Mapping) else None
            result = {
                "protocolVersion": requested if isinstance(requested, str) else PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
            return self._result(identifier, result)
        if method == "ping":
            return self._result(identifier, {})
        if method == "tools/list":
            return self._result(identifier, {"tools": visible_tools(self._env)})
        if method == "tools/call":
            return self._result(identifier, self._call(params))
        if isinstance(identifier, (str, int)):
            return self._error(identifier, METHOD_NOT_FOUND, f"method not found: {method}")
        return None

    def _call(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            return self._error_envelope("params must be an object")
        try:
            return call_tool(params.get("name"), params.get("arguments"), self._env)
        except ToolCallError as exc:
            return self._error_envelope(str(exc))
        except (SystemExit, OSError, ValueError, RuntimeError) as exc:
            return self._error_envelope(redact_text(f"tool execution failed: {exc}"))

    def _error_envelope(self, reason: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": reason}], "isError": True}

    def _result(self, identifier: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": identifier, "result": result}

    def _error(self, identifier: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": message}}

    def _write(self, payload: Mapping[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False)
        self._writer.write((line + "\n").encode("utf-8"))
        self._writer.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--agent-role",
        help="enforce one agent contract's capability policy; an unknown role refuses to start",
    )
    args = parser.parse_args()
    if args.agent_role:
        try:
            allowed = policy_allowed_tools(args.agent_role)
        except Exception as exc:  # noqa: BLE001 - AgentPolicyError, reported as a failed start
            sys.stderr.write(f"ERROR: {exc}\n")
            return 2
        os.environ[AGENT_ROLE_ENV] = args.agent_role
        sys.stderr.write(
            f"{SERVER_NAME} {SERVER_VERSION}: enforcing policy of role {args.agent_role} "
            f"({len(allowed)} tool(s))\n"
        )
    else:
        sys.stderr.write(f"{SERVER_NAME} {SERVER_VERSION}: serving harness facade on stdio\n")
    StdioSession(sys.stdin.buffer, sys.stdout.buffer).serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
