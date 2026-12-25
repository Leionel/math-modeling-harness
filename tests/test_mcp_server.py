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


class AllowedRootFlagAndCliTest(unittest.TestCase):
    """CLI --allowed-root merging, harness mcp serve, and harness mcp config."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="mcp-cli-")
        self.base = Path(self.temp.name)
        self.project_a = self.base / "proj-a"
        self.project_b = self.base / "proj-b"
        self.outside = self.base / "outside"
        for folder in (self.project_a, self.project_b, self.outside):
            folder.mkdir()
        init = subprocess.run(
            [sys.executable, str(CLI), "init", "--project", str(self.project_a), "--competition", "cumcm", "--preset", "sprint", "--json"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_allowed_roots_merges_env_and_extra_roots_without_duplicates(self) -> None:
        merged = mcp_server.allowed_roots(
            {mcp_server.ALLOWED_ROOTS_ENV: str(self.project_a)},
            extra_roots=[str(self.project_b), str(self.project_a), "   "],
        )
        self.assertEqual(merged, [self.project_a.resolve(), self.project_b.resolve()])
        self.assertEqual(
            mcp_server.ensure_allowed(self.project_b, {}, extra_roots=[self.project_b]),
            self.project_b.resolve(),
        )
        with self.assertRaises(mcp_server.ToolCallError) as caught:
            mcp_server.ensure_allowed(self.project_a, {}, extra_roots=["", "  "])
        self.assertIn(mcp_server.ALLOWED_ROOTS_ENV, str(caught.exception))

    def _spawn_harness_mcp_serve(self, extra_args: list[str], env_roots: str | None = None) -> subprocess.Popen:
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env.pop(mcp_server.ALLOWED_ROOTS_ENV, None)
        if env_roots is not None:
            env[mcp_server.ALLOWED_ROOTS_ENV] = env_roots
        return subprocess.Popen(
            [sys.executable, str(CLI), "mcp", "serve", *extra_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(ROOT),
            env=env,
        )

    def _rpc(self, proc: subprocess.Popen, payload: dict) -> dict:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        proc.stdin.flush()
        line = proc.stdout.readline()
        self.assertTrue(line, "server closed stdio without answering")
        return json.loads(line.decode("utf-8"))

    def test_harness_mcp_serve_with_allowed_root_accepts_inside_and_rejects_outside(self) -> None:
        proc = self._spawn_harness_mcp_serve(["--allowed-root", str(self.project_a)])
        try:
            init_resp = self._rpc(proc, {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": mcp_server.PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
            })
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], mcp_server.SERVER_NAME)

            ok_resp = self._rpc(proc, {
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "research_status", "arguments": {"project_root": str(self.project_a)}},
            })
            self.assertFalse(ok_resp["result"].get("isError", False), ok_resp)
            self.assertEqual(ok_resp["result"]["structuredContent"]["exit_code"], 0)

            denied_resp = self._rpc(proc, {
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "research_status", "arguments": {"project_root": str(self.outside)}},
            })
            self.assertTrue(denied_resp["result"].get("isError"), denied_resp)
            self.assertIn("outside the allowed roots", denied_resp["result"]["content"][0]["text"])
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.wait(timeout=10)
            if proc.stdout and not proc.stdout.closed:
                proc.stdout.close()

    def test_harness_mcp_serve_without_roots_fails_closed(self) -> None:
        proc = self._spawn_harness_mcp_serve([])
        try:
            resp = self._rpc(proc, {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "research_status", "arguments": {"project_root": str(self.project_a)}},
            })
            self.assertTrue(resp["result"].get("isError"), resp)
            text = resp["result"]["content"][0]["text"]
            self.assertIn("fail-closed", text)
            self.assertIn(mcp_server.ALLOWED_ROOTS_ENV, text)
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            proc.wait(timeout=10)
            if proc.stdout and not proc.stdout.closed:
                proc.stdout.close()

    def test_harness_mcp_config_prints_valid_snippets_for_all_clients_without_writing(self) -> None:
        resolved = str(self.project_a.resolve())
        for client in ("claude", "cursor"):
            with self.subTest(client=client):
                res = subprocess.run(
                    [sys.executable, str(CLI), "mcp", "config", "--client", client, "--project", str(self.project_a)],
                    cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
                )
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                parsed = json.loads(res.stdout)
                entry = parsed["mcpServers"]["math_harness"]
                self.assertEqual(entry["command"], "harness")
                self.assertEqual(entry["args"], ["mcp", "serve", "--allowed-root", resolved])
        self.assertFalse((self.project_a / ".mcp.json").exists())
        self.assertFalse((self.project_a / ".cursor" / "mcp.json").exists())

        codex = subprocess.run(
            [
                sys.executable, str(CLI), "mcp", "config",
                "--client", "codex", "--project", str(self.project_a), "--agent-role", "reviewer",
            ],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(codex.returncode, 0, codex.stdout + codex.stderr)
        self.assertIn("[mcp_servers.math_harness]", codex.stdout)
        self.assertIn('command = "harness"', codex.stdout)
        self.assertIn("--agent-role", codex.stdout)
        self.assertFalse((self.project_a / ".codex" / "config.toml").exists())
        if sys.version_info >= (3, 11):
            import tomllib  # noqa: PLC0415

            parsed_toml = tomllib.loads(codex.stdout)
            entry = parsed_toml["mcp_servers"]["math_harness"]
            self.assertEqual(entry["command"], "harness")
            self.assertEqual(entry["args"], ["mcp", "serve", "--allowed-root", resolved, "--agent-role", "reviewer"])

        as_json = subprocess.run(
            [sys.executable, str(CLI), "mcp", "config", "--client", "claude", "--project", str(self.project_a), "--json"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(as_json.returncode, 0, as_json.stdout + as_json.stderr)
        payload = json.loads(as_json.stdout)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["written"])
        self.assertEqual(payload["project_root"], resolved)

    def test_harness_mcp_config_write_preserves_unrelated_entries(self) -> None:
        claude_path = self.project_a / ".mcp.json"
        claude_path.write_text(
            json.dumps({"otherKey": True, "mcpServers": {"existing": {"command": "echo", "args": ["hi"]}}}),
            encoding="utf-8",
        )
        res_json = subprocess.run(
            [sys.executable, str(CLI), "mcp", "config", "--client", "claude", "--project", str(self.project_a), "--write", "--json"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(res_json.returncode, 0, res_json.stdout + res_json.stderr)
        self.assertTrue(json.loads(res_json.stdout)["written"])
        merged_json = json.loads(claude_path.read_text(encoding="utf-8"))
        self.assertTrue(merged_json["otherKey"])
        self.assertEqual(merged_json["mcpServers"]["existing"], {"command": "echo", "args": ["hi"]})
        self.assertEqual(merged_json["mcpServers"]["math_harness"]["command"], "harness")

        codex_path = self.project_a / ".codex" / "config.toml"
        codex_path.parent.mkdir(parents=True, exist_ok=True)
        codex_path.write_text(
            'model = "o3"\n\n[mcp_servers.math_harness]\ncommand = "old"\nargs = []\n\n[mcp_servers.other]\ncommand = "keep"\n',
            encoding="utf-8",
        )
        res_toml = subprocess.run(
            [sys.executable, str(CLI), "mcp", "config", "--client", "codex", "--project", str(self.project_a), "--write"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(res_toml.returncode, 0, res_toml.stdout + res_toml.stderr)
        merged_toml_text = codex_path.read_text(encoding="utf-8")
        self.assertIn('model = "o3"', merged_toml_text)
        self.assertIn('[mcp_servers.other]\ncommand = "keep"', merged_toml_text)
        self.assertIn('command = "harness"', merged_toml_text)
        self.assertNotIn('command = "old"', merged_toml_text)
        if sys.version_info >= (3, 11):
            import tomllib  # noqa: PLC0415

            parsed = tomllib.loads(merged_toml_text)
            self.assertEqual(parsed["model"], "o3")
            self.assertEqual(parsed["mcp_servers"]["other"]["command"], "keep")
            self.assertEqual(parsed["mcp_servers"]["math_harness"]["command"], "harness")

