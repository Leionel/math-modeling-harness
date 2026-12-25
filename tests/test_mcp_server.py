from __future__ import annotations

import json
import os
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "scripts" / "mcp_server.py"
CLI = ROOT / "scripts" / "harness.py"
SCRIPTS = ROOT / "scripts"

sys.path.insert(0, str(SCRIPTS))

import mcp_server  # noqa: E402
import harness as harness_cli  # noqa: E402


EXPECTED_TOOLS = {
    "research_status",
    "research_context",
    "model_status",
    "solve_status",
    "paper_status",
    "validate_current_stage",
    "submission_check",
    "doctor",
    "ai_status",
}

# Computed handlers still call the Harness, but they reshape its answer instead
# of passing stdout through, so they are tracked separately from the argv facade.
READ_ONLY_COMPUTED_TOOLS = {
    "get_run_state",
    "check_gate",
    "list_artifacts",
    "verify_artifact",
}
MUTATING_TOOLS = {"request_review"}


def sample_arguments(tool: str) -> dict:
    if tool == "research_context":
        return {"stage": "model"}
    if tool == "validate_current_stage":
        return {"gate": "M1", "strict": True}
    if tool == "submission_check":
        return {"strict": True}
    return {}


class FacadeMappingTest(unittest.TestCase):
    """Every facade tool must map onto the real harness CLI surface."""

    def test_facade_covers_exactly_the_planned_tools(self) -> None:
        self.assertEqual(
            {row["name"] for row in mcp_server.FACADE_TOOLS},
            EXPECTED_TOOLS | READ_ONLY_COMPUTED_TOOLS | MUTATING_TOOLS,
        )
        self.assertEqual(set(mcp_server.TOOL_BUILDERS), EXPECTED_TOOLS)
        self.assertEqual(set(mcp_server.MUTATING_TOOL_NAMES), MUTATING_TOOLS)

    def test_mutating_tools_are_not_advertised_by_default(self) -> None:
        advertised = {row["name"] for row in mcp_server.visible_tools({})}
        self.assertEqual(advertised, EXPECTED_TOOLS | READ_ONLY_COMPUTED_TOOLS)
        enabled = {row["name"] for row in mcp_server.visible_tools(
            {"MATH_HARNESS_ALLOW_REVIEW_TOOL": "1"},
        )}
        self.assertIn("request_review", enabled)

    def test_package_module_imports_from_a_clean_working_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run(
                [sys.executable, "-c", "import scripts.mcp_server"],
                cwd=temp,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_every_mapping_parses_with_the_real_cli_parser(self) -> None:
        parser = harness_cli.build_parser()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for tool in sorted(EXPECTED_TOOLS):
                argv = mcp_server.build_argv(tool, sample_arguments(tool), root)
                self.assertEqual(argv[:2], [sys.executable, str(CLI)], tool)
                try:
                    parsed = parser.parse_args(argv[2:])
                except SystemExit as exc:  # argparse rejects unknown commands/flags
                    self.fail(f"{tool} argv rejected by the real CLI parser: {argv[2:]} ({exc})")
                self.assertEqual(str(Path(parsed.project).resolve()), str(root.resolve()), tool)

    def test_strict_flag_and_stage_reach_the_argv(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            strict_argv = mcp_server.build_argv("validate_current_stage", {"gate": "W2", "strict": True}, root)
            self.assertIn("--strict", strict_argv)
            self.assertIn("W2", strict_argv)
            context_argv = mcp_server.build_argv("research_context", {"stage": "paper:intro"}, root)
            self.assertEqual(context_argv[3:5], ["--stage", "paper:intro"])

    def test_invalid_arguments_are_tool_call_errors(self) -> None:
        with self.assertRaises(mcp_server.ToolCallError):
            mcp_server.build_argv("validate_current_stage", {"gate": "XX"}, Path("."))
        with self.assertRaises(mcp_server.ToolCallError):
            mcp_server.build_argv("research_context", {}, Path("."))
        with self.assertRaises(mcp_server.ToolCallError):
            mcp_server.build_argv("no_such_tool", {}, Path("."))


class WhitelistTest(unittest.TestCase):
    """P0 rule: project_root must be validated against an explicit allowlist."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="mcp-whitelist-")
        self.allowed = Path(self.temp.name)
        self.inside = self.allowed / "contest-a"
        self.inside.mkdir()
        self.outside = Path(self.temp.name + "-sibling")
        self.outside.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()
        self.outside.rmdir()

    def _env(self, **override: str) -> dict[str, str]:
        env = dict(os.environ)
        env[mcp_server.ALLOWED_ROOTS_ENV] = str(self.allowed)
        env.update(override)
        return env

    def test_inside_root_passes_and_canonicalizes(self) -> None:
        canonical = mcp_server.ensure_allowed(str(self.inside / ".." / "contest-a"), self._env())
        self.assertEqual(canonical, self.inside.resolve())

    def test_nested_path_under_allowed_root_passes(self) -> None:
        nested = self.inside / "deep" / "nested"
        nested.mkdir(parents=True)
        self.assertEqual(mcp_server.ensure_allowed(nested, self._env()), nested.resolve())

    def test_outside_root_is_rejected_with_reason(self) -> None:
        with self.assertRaises(mcp_server.ToolCallError) as caught:
            mcp_server.ensure_allowed(self.outside, self._env())
        self.assertIn("outside the allowed roots", str(caught.exception))

    def test_empty_or_missing_whitelist_denies_everything(self) -> None:
        with self.assertRaises(mcp_server.ToolCallError) as caught:
            mcp_server.ensure_allowed(self.inside, {})
        self.assertIn(mcp_server.ALLOWED_ROOTS_ENV, str(caught.exception))
        with self.assertRaises(mcp_server.ToolCallError):
            mcp_server.ensure_allowed(self.inside, {mcp_server.ALLOWED_ROOTS_ENV: ""})

    def test_case_only_path_differences_match_on_windows_semantics(self) -> None:
        upper = str(self.inside).upper()
        if os.path.normcase(upper) == os.path.normcase(str(self.inside)):
            self.assertEqual(mcp_server.ensure_allowed(upper, self._env()), self.inside.resolve())

    def test_blank_project_root_is_rejected(self) -> None:
        with self.assertRaises(mcp_server.ToolCallError):
            mcp_server.ensure_allowed("", self._env())
        with self.assertRaises(mcp_server.ToolCallError):
            mcp_server.ensure_allowed(None, self._env())


class ServerClient:
    """Minimal newline-JSON MCP test client around one spawned server."""

    def __init__(self, allowed_roots: list[Path] | None) -> None:
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env.pop(mcp_server.ALLOWED_ROOTS_ENV, None)
        if allowed_roots is not None:
            env[mcp_server.ALLOWED_ROOTS_ENV] = os.pathsep.join(str(path) for path in allowed_roots)
        self.process = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(ROOT),
            env=env,
        )
        self.next_id = 0

    def send(self, payload: dict | list) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        self.process.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> tuple[int, dict]:
        self.next_id += 1
        identifier = self.next_id
        payload: dict = {"jsonrpc": "2.0", "id": identifier, "method": method}
        if params is not None:
            payload["params"] = params
        self.send(payload)
        return identifier, self.receive(identifier)

    def receive(self, identifier: int) -> dict:
        assert self.process.stdout is not None
        for _ in range(32):
            line = self.process.stdout.readline()
            if not line:
                raise AssertionError("server closed the stream before answering")
            message = json.loads(line.decode("utf-8"))
            if message.get("id") == identifier:
                return message
        raise AssertionError(f"no response for id {identifier}")

    def initialize(self) -> dict:
        _, message = self.request(
            "initialize",
            {"protocolVersion": mcp_server.PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return message["result"]

    def close(self) -> None:
        try:
            if self.process.stdin is not None and not self.process.stdin.closed:
                self.process.stdin.close()
            self.process.wait(timeout=10)
        except Exception:
            self.process.kill()
            self.process.wait(timeout=10)
        finally:
            for stream in (self.process.stdout, self.process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()


class ProtocolEndToEndTest(unittest.TestCase):
    """Drive the real stdio server against a real initialized v2 project."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="mcp-e2e-")
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        init = subprocess.run(
            [sys.executable, str(CLI), "init", "--project", str(self.project), "--competition", "cumcm", "--preset", "research", "--json"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def call(self, client: ServerClient, name: str, arguments: dict) -> dict:
        _, message = client.request("tools/call", {"name": name, "arguments": arguments})
        return message["result"]

    def test_initialize_negotiates_and_lists_exactly_the_facade(self) -> None:
        client = ServerClient([self.root])
        try:
            result = client.initialize()
            self.assertEqual(result["protocolVersion"], mcp_server.PROTOCOL_VERSION)
            self.assertEqual(result["serverInfo"]["name"], mcp_server.SERVER_NAME)
            _, message = client.request("tools/list")
            tools = message["result"]["tools"]
            self.assertEqual({row["name"] for row in tools}, EXPECTED_TOOLS | READ_ONLY_COMPUTED_TOOLS)
            for row in tools:
                self.assertIn("project_root", row["inputSchema"]["properties"])
                self.assertIn("project_root", row["inputSchema"]["required"])
        finally:
            client.close()

    def test_status_call_returns_verbatim_json_and_exit_code_zero(self) -> None:
        client = ServerClient([self.root])
        try:
            client.initialize()
            result = self.call(client, "research_status", {"project_root": str(self.project)})
            self.assertNotIn("isError", result)
            structured = result["structuredContent"]
            self.assertTrue(structured["ok"])
            self.assertEqual(structured["exit_code"], 0)
            report = json.loads(structured["stdout"])
            self.assertEqual(report["schema_version"], "2.0")
            self.assertEqual(json.loads(result["content"][0]["text"]), report)
        finally:
            client.close()

    def test_gate_failure_is_a_verdict_not_an_execution_error(self) -> None:
        client = ServerClient([self.root])
        try:
            client.initialize()
            result = self.call(client, "validate_current_stage", {"project_root": str(self.project), "gate": "M1"})
            self.assertNotIn("isError", result)
            structured = result["structuredContent"]
            self.assertFalse(structured["ok"])
            self.assertEqual(structured["exit_code"], 1)
            verdict = json.loads(structured["stdout"])
            self.assertFalse(verdict["ok"])
            self.assertTrue(verdict["errors"])
        finally:
            client.close()

    def test_out_of_tree_project_root_is_rejected_with_reason(self) -> None:
        client = ServerClient([self.project])
        try:
            client.initialize()
            outside = self.root.parent
            result = self.call(client, "doctor", {"project_root": str(outside)})
            self.assertTrue(result.get("isError"))
            self.assertIn("outside the allowed roots", result["content"][0]["text"])
        finally:
            client.close()

    def test_unset_whitelist_denies_every_call(self) -> None:
        client = ServerClient(None)
        try:
            client.initialize()
            result = self.call(client, "ai_status", {"project_root": str(self.project)})
            self.assertTrue(result.get("isError"))
            self.assertIn(mcp_server.ALLOWED_ROOTS_ENV, result["content"][0]["text"])
        finally:
            client.close()

    def test_unknown_tool_and_invalid_params_report_errors(self) -> None:
        client = ServerClient([self.root])
        try:
            client.initialize()
            unknown = self.call(client, "freeze_results", {"project_root": str(self.project)})
            self.assertTrue(unknown.get("isError"))
            self.assertIn("unknown tool", unknown["content"][0]["text"])
            bad_gate = self.call(client, "validate_current_stage", {"project_root": str(self.project), "gate": "F9"})
            self.assertTrue(bad_gate.get("isError"))
            self.assertIn("gate must be one of", bad_gate["content"][0]["text"])
            missing_root = self.call(client, "doctor", {})
            self.assertTrue(missing_root.get("isError"))
        finally:
            client.close()

    def test_ping_and_batch_requests_are_answered_per_jsonrpc(self) -> None:
        client = ServerClient([self.root])
        try:
            _, pong = client.request("ping")
            self.assertEqual(pong["result"], {})
            client.next_id += 1
            identifier = client.next_id
            client.send([
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": identifier, "method": "ping"},
            ])
            self.assertEqual(client.receive(identifier)["result"], {})
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()


class ComputedToolTest(unittest.TestCase):
    """Computed tools must answer from a recomputed Harness verdict."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="mcp-computed-")
        self.root = Path(self.temp.name)
        subprocess.run(
            [sys.executable, str(CLI), "init", "--project", str(self.root),
             "--competition", "cumcm", "--preset", "sprint", "--json"],
            text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        self.env = {"MATH_HARNESS_ALLOWED_ROOTS": str(self.root)}

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _call(self, name: str, **arguments: object) -> dict:
        result = mcp_server.call_tool(name, {"project_root": str(self.root), **arguments}, self.env)
        self.assertNotIn("isError", result, result)
        return result["structuredContent"]

    def test_get_run_state_reports_the_first_blocker(self) -> None:
        payload = self._call("get_run_state")
        self.assertEqual(payload["gate_status"], "BLOCKED")
        self.assertEqual(payload["first_blocked_gate"], "m1")
        self.assertTrue(payload["blockers"])
        self.assertTrue(payload["next_actions"])
        self.assertTrue(all("next_action" in row for row in payload["blockers"]))

    def test_get_run_state_names_pending_stages_rather_than_projected_rows(self) -> None:
        payload = self._call("get_run_state")
        self.assertTrue(payload["pending_human_checkpoints"])
        self.assertTrue(
            all(row in ("m1", "p1", "p2", "w1", "w2", "s1", "f1") for row in payload["pending_human_checkpoints"]),
            payload["pending_human_checkpoints"],
        )

    def test_check_gate_refuses_and_names_the_reason(self) -> None:
        payload = self._call("check_gate", gate="M1")
        self.assertFalse(payload["allowed"])
        self.assertNotEqual(payload["reason"], "gate_recomputed_pass")
        self.assertIn("recomputed", payload["note"])

    def test_verify_artifact_recomputes_freshness(self) -> None:
        listed = self._call("list_artifacts")
        profile = listed["artifacts"][0]
        # identity_only hashing declares no digest for this node, so there is no
        # drift to detect; the tool must say so rather than invent one.
        unhashed = self._call("verify_artifact", artifact_id=profile["artifact_id"])
        self.assertTrue(unhashed["verified"], unhashed["errors"])
        self.assertIsNone(profile.get("sha256"))

        draft = self.root / "paper.txt"
        draft.write_text("first draft\n", encoding="utf-8")
        dag_path = self.root / "artifact_dag.json"
        dag = json.loads(dag_path.read_text(encoding="utf-8"))
        dag["nodes"].append({
            "artifact_id": "ART-PAPER-9", "role": "paper",
            "path": "paper.txt", "producer_id": "test",
            "dependencies": [], "lifecycle": "mutable", "freshness": "current",
            "digest_owner": "artifact_dag", "digest_algorithm": "sha256",
            "sha256": hashlib.sha256(draft.read_bytes()).hexdigest(),
        })
        dag_path.write_text(json.dumps(dag, indent=2), encoding="utf-8")
        self.assertTrue(self._call("verify_artifact", artifact_id="ART-PAPER-9")["verified"])

        draft.write_text("second draft\n", encoding="utf-8")
        stale = self._call("verify_artifact", artifact_id="ART-PAPER-9")
        self.assertFalse(stale["verified"])
        self.assertTrue(any("digest_drift" in row for row in stale["errors"]), stale["errors"])

    def test_unknown_artifact_is_reported_not_crashed(self) -> None:
        payload = self._call("verify_artifact", artifact_id="ART-NOPE")
        self.assertFalse(payload["verified"])
        self.assertTrue(any("no artifact DAG node matches" in row for row in payload["errors"]))

    def test_mutating_review_tool_is_denied_without_server_opt_in(self) -> None:
        with self.assertRaises(mcp_server.ToolCallError) as raised:
            mcp_server.call_tool("request_review", {"project_root": str(self.root)}, self.env)
        self.assertIn("disabled", str(raised.exception))

    def test_a_disallowed_root_is_denied_before_any_handler_runs(self) -> None:
        with self.assertRaises(mcp_server.ToolCallError):
            mcp_server.call_tool("get_run_state", {"project_root": str(self.root)}, {"MATH_HARNESS_ALLOWED_ROOTS": ""})


VOLATILE_PARITY_KEYS = {"generated_at", "recorded_at"}


def _strip_volatile(value: object) -> object:
    if isinstance(value, dict):
        return {k: _strip_volatile(v) for k, v in value.items() if k not in VOLATILE_PARITY_KEYS}
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value


class InProcessDispatchAndLazyImportTest(unittest.TestCase):
    """Regression tests for in-process MCP dispatch and lazy CLI imports."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="mcp-inproc-")
        self.root = Path(self.temp.name)
        init = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "init",
                "--project",
                str(self.root),
                "--competition",
                "cumcm",
                "--preset",
                "research",
                "--json",
            ],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        self.env = {"MATH_HARNESS_ALLOWED_ROOTS": str(self.root)}

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_all_facade_tools_match_harness_subprocess_parity(self) -> None:
        cases: list[tuple[str, dict[str, object]]] = [
            ("research_status", {}),
            ("research_context", {"stage": "model"}),
            ("model_status", {}),
            ("solve_status", {}),
            ("paper_status", {}),
            ("validate_current_stage", {"gate": "M1"}),
            ("validate_current_stage", {"gate": "M1", "strict": True}),
            ("submission_check", {}),
            ("doctor", {"stage": "M1"}),
            ("ai_status", {}),
        ]
        for tool_name, extra_args in cases:
            with self.subTest(tool=tool_name, args=extra_args):
                args = {"project_root": str(self.root), **extra_args}
                inproc = mcp_server.call_tool(tool_name, args, self.env)
                self.assertNotIn("isError", inproc, inproc)
                structured = inproc["structuredContent"]

                argv = mcp_server.build_argv(tool_name, extra_args, self.root)
                sub_code, sub_out, _sub_err = mcp_server.run_harness(argv, self.root)

                self.assertEqual(structured["exit_code"], sub_code, tool_name)
                self.assertEqual(structured["ok"], sub_code == 0, tool_name)
                self.assertEqual(
                    _strip_volatile(json.loads(structured["stdout"])),
                    _strip_volatile(json.loads(sub_out)),
                    tool_name,
                )

    def test_get_run_state_and_check_gate_match_subprocess_projection(self) -> None:
        inproc_state = mcp_server.call_tool(
            "get_run_state", {"project_root": str(self.root)}, self.env
        )["structuredContent"]
        sub_state = mcp_server.mcp_tools.state.get_run_state(
            self.root,
            {},
            {"HARNESS_CLI": str(CLI), "run_harness": mcp_server.run_harness},
        )
        self.assertEqual(_strip_volatile(inproc_state), _strip_volatile(sub_state))

        inproc_gate = mcp_server.call_tool(
            "check_gate", {"project_root": str(self.root), "gate": "M1"}, self.env
        )["structuredContent"]
        sub_gate = mcp_server.mcp_tools.state.check_gate(
            self.root,
            {"gate": "M1"},
            {"HARNESS_CLI": str(CLI), "run_harness": mcp_server.run_harness},
        )
        self.assertEqual(_strip_volatile(inproc_gate), _strip_volatile(sub_gate))

    def test_read_only_tools_do_not_invoke_subprocess_run(self) -> None:
        from unittest import mock

        all_read_only_tools: list[tuple[str, dict[str, object]]] = [
            ("get_run_state", {}),
            ("check_gate", {"gate": "M1"}),
            ("research_status", {}),
            ("research_context", {"stage": "model"}),
            ("model_status", {}),
            ("solve_status", {}),
            ("paper_status", {}),
            ("validate_current_stage", {"gate": "M1"}),
            ("submission_check", {}),
            ("doctor", {"stage": "M1"}),
            ("ai_status", {}),
        ]
        real_subprocess_run = subprocess.run

        def _guard_harness_subprocess(argv: object, *args: object, **kwargs: object) -> object:
            cmd = [str(part) for part in argv] if isinstance(argv, (list, tuple)) else [str(argv)]
            for forbidden in ("harness.py", "harness_status.py", "check_gates.py"):
                if any(part.endswith(forbidden) for part in cmd):
                    raise AssertionError(f"unexpected subprocess dispatch to {forbidden}: {cmd}")
            return real_subprocess_run(argv, *args, **kwargs)

        with (
            mock.patch("subprocess.run", side_effect=_guard_harness_subprocess),
            mock.patch.object(
                mcp_server,
                "run_harness",
                side_effect=AssertionError("mcp_server.run_harness must not be called"),
            ),
        ):
            for tool_name, extra_args in all_read_only_tools:
                with self.subTest(scope="mcp_server", tool=tool_name):
                    result = mcp_server.call_tool(
                        tool_name, {"project_root": str(self.root), **extra_args}, self.env
                    )
                    self.assertNotIn("isError", result, result)

        # Pure in-process facade tools must not invoke subprocess.run anywhere at all.
        pure_in_process_tools: list[tuple[str, dict[str, object]]] = [
            ("research_context", {"stage": "model"}),
            ("model_status", {}),
            ("solve_status", {}),
            ("paper_status", {}),
            ("ai_status", {}),
        ]
        with mock.patch("subprocess.run", side_effect=AssertionError("subprocess.run must not be called")):
            for tool_name, extra_args in pure_in_process_tools:
                with self.subTest(scope="global", tool=tool_name):
                    result = mcp_server.call_tool(
                        tool_name, {"project_root": str(self.root), **extra_args}, self.env
                    )
                    self.assertNotIn("isError", result, result)

    def test_importing_harness_does_not_eagerly_load_heavy_subcommand_modules(self) -> None:
        heavy_modules = ("bench_run", "doctor_core", "qa.paper_audit", "figures.tool_router")
        probe = (
            "import json, sys; "
            f"sys.path.insert(0, {str(SCRIPTS)!r}); "
            "import harness; "
            "harness.build_parser(); "
            f"loaded = [name for name in {heavy_modules!r} if name in sys.modules]; "
            "print(json.dumps(loaded))"
        )
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(json.loads(completed.stdout), [])

    def test_stdio_session_isolates_handler_exceptions_and_timeouts(self) -> None:
        from unittest import mock

        session = mcp_server.StdioSession(None, None, env=self.env)
        for exc in (SystemExit(3), OSError("disk error"), ValueError("bad value"), RuntimeError("boom")):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(mcp_server, "call_tool", side_effect=exc):
                    response = session._call({"name": "ai_status", "arguments": {"project_root": str(self.root)}})
                    self.assertTrue(response.get("isError"))
                    self.assertIn("tool execution failed", response["content"][0]["text"])

        with mock.patch.object(mcp_server, "CALL_TIMEOUT_SECONDS", 0.01):
            with mock.patch.object(mcp_server, "_run_with_timeout", side_effect=TimeoutError("timed out")):
                response = session._call({"name": "ai_status", "arguments": {"project_root": str(self.root)}})
                self.assertTrue(response.get("isError"))
                self.assertIn("timed out", response["content"][0]["text"])

    def test_in_process_capture_redacts_secrets(self) -> None:
        from unittest import mock

        secret = "sk-test-abcdefghijklmnop"

        def fake_main(_argv: list[str]) -> int:
            print(f"API_KEY={secret}")
            sys.stderr.write(f"Bearer {secret}\n")
            return 0

        with mock.patch.object(harness_cli, "main", side_effect=fake_main):
            code, stdout, stderr = mcp_server._run_harness_in_process(["ai", "status"])
        self.assertEqual(code, 0)
        self.assertNotIn(secret, stdout)
        self.assertNotIn(secret, stderr)
        self.assertIn("[REDACTED]", stdout)
        self.assertIn("Bearer [REDACTED]", stderr)

