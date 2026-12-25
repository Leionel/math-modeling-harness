"""Dashboard console tests.

Two properties matter more than the rendering: the console must show what the
Harness recomputes (not what a manifest claims), and it must have no write path.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "dashboard"))

import server as console  # noqa: E402


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()


class DashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="dashboard-")
        cls.project = Path(cls.temp.name) / "proj"
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "harness.py"), "init",
             "--project", str(cls.project), "--competition", "cumcm", "--preset", "sprint", "--json"],
            text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def setUp(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), console.Handler)
        console.Handler.root = self.project.resolve()
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def get(self, path: str) -> tuple[int, bytes]:
        with urllib.request.urlopen(self.base + path, timeout=20) as response:
            return response.status, response.read()

    def test_snapshot_is_recomputed_and_names_its_sources(self) -> None:
        snapshot = console.snapshot(self.project)
        self.assertTrue(snapshot["read_only"])
        self.assertEqual(snapshot["gate_status"], "BLOCKED")
        states = {row["gate"]: row["state"] for row in snapshot["gates"]}
        self.assertEqual(states["M1"], "blocked")
        # S0 and F1 are boundary stages, not recomputable Gates: they must not
        # be rendered as if a Gate were pending.
        self.assertEqual(states["S0"], "boundary")
        self.assertEqual(states["F1"], "boundary")
        self.assertTrue(any("mcp:" in source for source in snapshot["sources"]))
        self.assertTrue(snapshot["blockers"])
        self.assertTrue(all(row.get("next_action") for row in snapshot["blockers"]))

    def test_api_serves_the_snapshot_and_index(self) -> None:
        code, body = self.get("/api/snapshot")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["project_root"], str(self.project.resolve()))
        self.assertEqual(len(payload["gates"]), 8)
        status, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Harness Console", page)
        self.assertIn(b"/api/snapshot", page)

    def test_status_failure_makes_all_gate_states_unknown(self) -> None:
        def tool(root, name, **kwargs):
            return {"gate_status": "ERROR", "errors": ["bad manifest"], "status_exit_code": 2} if name == "get_run_state" else {"artifacts": []}
        with patch.object(console, "_tool", side_effect=tool):
            payload = json.loads(self.get("/api/snapshot")[1])
        self.assertEqual(payload["status_errors"], ["bad manifest"])
        self.assertTrue(all(row["state"] == "unknown" for row in payload["gates"]))

    def test_artifact_download_uses_registered_identity_and_actual_bytes(self) -> None:
        path = self.project / "preview.png"
        path.write_bytes(b"actual artifact bytes")
        self.addCleanup(path.unlink)
        with patch.object(console, "_tool", return_value={"artifacts": [{"artifact_id": "FIG 1", "path": "preview.png"}]}):
            with urllib.request.urlopen(self.base + "/api/artifact?id=FIG%201", timeout=20) as response:
                self.assertEqual(response.read(), b"actual artifact bytes")
                self.assertEqual(response.headers["Content-Type"], "image/png")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            with urllib.request.urlopen(self.base + "/api/artifact?id=FIG%201&download=1", timeout=20) as response:
                self.assertEqual(response.headers["Content-Disposition"], "attachment")

    def test_artifact_route_rejects_unregistered_missing_and_escaping_files(self) -> None:
        for nodes, wanted, expected in [
            ([], "anything", 404),
            ([{"artifact_id": "missing", "path": "absent.pdf"}], "missing", 404),
            ([{"artifact_id": "escape", "path": "../outside.pdf"}], "escape", 403),
        ]:
            with self.subTest(wanted=wanted), patch.object(console, "_tool", return_value={"artifacts": nodes}):
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    self.get("/api/artifact?id=" + wanted)
                self.assertEqual(raised.exception.code, expected)

    def test_active_content_is_downloaded_instead_of_rendered(self) -> None:
        path = self.project / "unsafe.html"
        path.write_text("<script>alert(1)</script>", encoding="utf-8")
        self.addCleanup(path.unlink)
        with patch.object(console, "_tool", return_value={"artifacts": [{"artifact_id": "page", "path": "unsafe.html"}]}):
            with urllib.request.urlopen(self.base + "/api/artifact?id=page", timeout=20) as response:
                self.assertEqual(response.headers["Content-Type"], "application/octet-stream")
                self.assertEqual(response.headers["Content-Disposition"], "attachment")

    def test_author_source_is_readable_by_named_identity_only(self) -> None:
        source = self.project / ".harness/authoring/model_contract.yaml"
        payload = json.loads(self.get("/api/source?id=authoring%3Amodel_contract")[1])
        self.assertEqual(payload["text"], source.read_bytes().decode("utf-8"))
        self.assertEqual(payload["kind"], "authoring")
        for identifier, expected in [("../../secret", 404), ("escape", 403)]:
            rows = [{"source_id": "escape", "path": "../outside.txt", "kind": "log", "freshness": "unknown"}]
            with self.subTest(identifier=identifier), patch("workflow_sources.source_catalog", return_value=rows):
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    self.get("/api/source?id=" + identifier)
                self.assertEqual(raised.exception.code, expected)
                raised.exception.close()

    def test_serving_never_mutates_the_project(self) -> None:
        before = _tree_digest(self.project)
        self.get("/api/snapshot")
        self.get("/")
        artifact_id = json.loads(self.get("/api/snapshot")[1])["artifacts"][0]["artifact_id"]
        console.snapshot(self.project)
        self.assertIsNotNone(artifact_id)
        self.assertEqual(_tree_digest(self.project), before, "the console wrote to the project")

    def test_post_is_refused_with_the_producer_command_instead(self) -> None:
        request = urllib.request.Request(self.base + "/api/approve", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=20)
        self.assertEqual(raised.exception.code, 405)
        body = json.loads(raised.exception.read())
        self.assertIn("read-only", body["error"])
        self.assertIn("harness check", body["instead"])

    def test_snapshot_surfaces_the_declared_mode_and_who_recorded_a_checkpoint(self) -> None:
        manifest_path = console.resolve_control_path(self.project, "run_manifest.json")
        original = manifest_path.read_bytes()
        self.addCleanup(manifest_path.write_bytes, original)
        manifest = json.loads(original.decode("utf-8"))
        control = manifest.setdefault("control", {})
        control["operator_mode"] = "auto"
        control["operator_mode_history"] = [
            {"mode": "auto", "set_by": "shengxin", "set_at": "2026-09-19T00:00:00+00:00"},
        ]
        manifest["human_checkpoints"] = [{
            "checkpoint_id": "CHK-M1-001", "stage": "m1", "decision": "pass",
            "actor_class": "agent", "decided_by": "orchestrator",
        }]
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

        snapshot = console.snapshot(self.project)
        self.assertEqual(snapshot["operator_mode"], "auto")
        self.assertEqual([row["kind"] for row in snapshot["timeline"]], ["mode"])
        m1 = next(row for row in snapshot["gates"] if row["gate"] == "M1")
        self.assertEqual(m1["checkpoint_actor"], "agent")
        self.assertEqual(m1["checkpoint_by"], "orchestrator")

    def test_unknown_route_is_a_404_not_a_stack_trace(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as raised:
            self.get("/api/evaluations")
        self.assertEqual(raised.exception.code, 404)

    def test_serve_refuses_a_project_outside_the_allowlist(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "dashboard" / "server.py"), "--project", str(self.project), "--port", "0"],
            text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            env={**os.environ, "DASHBOARD_ALLOWED_ROOTS": str(Path(self.temp.name) / "elsewhere")},
        )
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("refusing to serve", result.stderr)

    def test_snapshot_skips_source_hashing_while_read_source_detects_stale_review(self) -> None:
        from _common import sha256_file
        from workflow_sources import read_source

        reviewed = self.project / "reviewed_snapshot.tex"
        reviewed.write_text("reviewed v1", encoding="utf-8")
        self.addCleanup(lambda: reviewed.unlink(missing_ok=True))

        review_dir = self.project / "reports" / "review"
        review_dir.mkdir(parents=True, exist_ok=True)
        review_file = review_dir / "snapshot_test.json"
        review_file.write_text(
            json.dumps({
                "perspective": "human_prose",
                "independence_level": "L1_fresh_context",
                "verdict": "pass",
                "reviewed_at": "2026-09-19T00:00:00+00:00",
                "findings": [],
                "reviewed_artifacts": [
                    {"path": "reviewed_snapshot.tex", "sha256": sha256_file(reviewed)},
                ],
            }),
            encoding="utf-8",
        )
        self.addCleanup(lambda: review_file.unlink(missing_ok=True))

        log_dir = self.project / "receipts"
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout_log = log_dir / "snap_rec.stdout"
        stdout_log.write_text("log line\n", encoding="utf-8")
        self.addCleanup(lambda: stdout_log.unlink(missing_ok=True))
        rec_file = log_dir / "snap_rec.json"
        rec_file.write_text(
            json.dumps({
                "receipt_id": "REC-SNAP-1",
                "stage": "smoke",
                "exit_code": 0,
                "argv": ["python", "model.py"],
                "started_at": "2026-09-19T00:00:00+00:00",
                "finished_at": "2026-09-19T00:00:01+00:00",
                "stdout_path": "receipts/snap_rec.stdout",
                "stdout_sha256": sha256_file(stdout_log),
            }),
            encoding="utf-8",
        )
        self.addCleanup(lambda: rec_file.unlink(missing_ok=True))

        index_path = console.resolve_control_path(self.project, "run_index.json")
        orig_index = index_path.read_bytes()
        self.addCleanup(index_path.write_bytes, orig_index)
        index_data = json.loads(orig_index.decode("utf-8"))
        index_data.setdefault("receipts", []).append({
            "receipt_id": "REC-SNAP-1",
            "stage": "smoke",
            "receipt_path": "receipts/snap_rec.json",
        })
        index_path.write_text(json.dumps(index_data), encoding="utf-8")

        with patch("workflow_sources.sha256_file", wraps=sha256_file) as mock_source_sha, \
             patch("artifact_dag_projector.sha256_file", wraps=sha256_file) as mock_dag_sha:
            snap = console.snapshot(self.project)
            self.assertEqual(mock_source_sha.call_count, 0)
            self.assertEqual(mock_dag_sha.call_count, 0)

        reviewed_entry = next(
            row for row in snap["user_sources"] if row["source_id"] == "review:snapshot_test:0"
        )
        self.assertEqual(reviewed_entry["freshness"], "unverified")

        reviewed.write_text("reviewed v2 modified", encoding="utf-8")
        stale = read_source(self.project, "review:snapshot_test:0")
        self.assertEqual(stale["freshness"], "stale")
        self.assertEqual(stale["text"], "")
        self.assertTrue(stale["unavailable_reason"])

    def test_snapshot_reads_control_files_once_and_does_not_call_list_artifacts(self) -> None:
        review_dir = self.project / "reports" / "review"
        review_dir.mkdir(parents=True, exist_ok=True)
        review_file = review_dir / "single_pass.json"
        review_file.write_text(
            json.dumps({
                "perspective": "semantic_critic",
                "independence_level": "L1_fresh_context",
                "verdict": "pass",
                "reviewed_at": "2026-09-19T00:00:00+00:00",
                "findings": [],
                "reviewed_artifacts": [],
            }),
            encoding="utf-8",
        )
        self.addCleanup(lambda: review_file.unlink(missing_ok=True))

        rec_dir = self.project / "receipts"
        rec_dir.mkdir(parents=True, exist_ok=True)
        rec_file = rec_dir / "single_pass_rec.json"
        rec_file.write_text(
            json.dumps({
                "receipt_id": "REC-ONCE-1",
                "stage": "smoke",
                "exit_code": 0,
                "argv": ["python", "model.py"],
                "started_at": "2026-09-19T00:00:00+00:00",
                "finished_at": "2026-09-19T00:00:01+00:00",
            }),
            encoding="utf-8",
        )
        self.addCleanup(lambda: rec_file.unlink(missing_ok=True))

        index_path = console.resolve_control_path(self.project, "run_index.json")
        orig_index = index_path.read_bytes()
        self.addCleanup(index_path.write_bytes, orig_index)
        index_data = json.loads(orig_index.decode("utf-8"))
        index_data.setdefault("receipts", []).append({
            "receipt_id": "REC-ONCE-1",
            "stage": "smoke",
            "receipt_path": "receipts/single_pass_rec.json",
        })
        index_path.write_text(json.dumps(index_data), encoding="utf-8")

        tracked = {
            console.resolve_control_path(self.project, "run_manifest.json").resolve(): 0,
            index_path.resolve(): 0,
            rec_file.resolve(): 0,
            review_file.resolve(): 0,
        }
        orig_read_text = Path.read_text

        def counting_read_text(path_self: Path, *args, **kwargs) -> str:
            resolved = path_self.resolve()
            if resolved in tracked:
                tracked[resolved] += 1
            return orig_read_text(path_self, *args, **kwargs)

        called_tools: list[str] = []
        orig_tool = console._tool

        def tracking_tool(root: Path, name: str, **kwargs):
            called_tools.append(name)
            return orig_tool(root, name, **kwargs)

        with patch.object(Path, "read_text", counting_read_text), \
             patch.object(console, "_tool", side_effect=tracking_tool):
            snap = console.snapshot(self.project)

        self.assertEqual(called_tools, ["get_run_state"])
        self.assertTrue(snap["artifacts"])
        for path, count in tracked.items():
            self.assertLessEqual(count, 1, f"{path} was read {count} times in-process during snapshot()")

    def test_cli_rejects_missing_or_non_directory_project(self) -> None:
        missing = Path(self.temp.name) / "does-not-exist"
        file_path = Path(self.temp.name) / "not-a-dir.txt"
        file_path.write_text("hi", encoding="utf-8")
        self.addCleanup(file_path.unlink)
        for flag in ([], ["--snapshot"]):
            for target, snippet in [(missing, "does not exist"), (file_path, "not a directory")]:
                with self.subTest(target=target.name, flag=flag):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "dashboard" / "server.py"), "--project", str(target), *flag],
                        text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
                    )
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn(snippet, result.stderr)

    def test_corrupt_review_and_run_index_record_warnings_and_preserve_healthy_sources(self) -> None:
        baseline = console.snapshot(self.project)
        healthy_source_count = len(baseline["user_sources"])
        self.assertGreater(healthy_source_count, 0)
        self.assertEqual(baseline["warnings"], [])

        review_dir = self.project / "reports" / "review"
        review_dir.mkdir(parents=True, exist_ok=True)
        good_review = review_dir / "good.json"
        bad_review = review_dir / "bad.json"
        good_review.write_text(
            json.dumps({
                "perspective": "methodology",
                "independence_level": "independent",
                "verdict": "pass",
                "reviewed_at": "2026-09-20T00:00:00+00:00",
                "findings": [],
            }),
            encoding="utf-8",
        )
        bad_review.write_text("{broken json", encoding="utf-8")
        self.addCleanup(lambda: (good_review.unlink(missing_ok=True), bad_review.unlink(missing_ok=True)))

        index_path = console.resolve_control_path(self.project, "run_index.json")
        original_index = index_path.read_bytes() if index_path.exists() else None
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index_path.write_text("{not valid json", encoding="utf-8")
        def restore_index() -> None:
            if original_index is None:
                index_path.unlink(missing_ok=True)
            else:
                index_path.write_bytes(original_index)
        self.addCleanup(restore_index)

        snap = console.snapshot(self.project)
        self.assertGreaterEqual(len(snap["user_sources"]), healthy_source_count)
        self.assertEqual([r["perspective"] for r in snap["reviews"]], ["methodology"])
        warning_paths = {w["path"] for w in snap["warnings"]}
        self.assertIn("reports/review/bad.json", warning_paths)
        rel_index = index_path.resolve().relative_to(self.project.resolve()).as_posix()
        self.assertIn(rel_index, warning_paths)
        self.assertTrue(any("reports/review/bad.json" in err for err in snap["source_errors"]))
        self.assertTrue(any(rel_index in err for err in snap["source_errors"]))

    def test_inspector_heading_escapes_html_metacharacters(self) -> None:
        status, page_bytes = self.get("/")
        self.assertEqual(status, 200)
        page = page_bytes.decode("utf-8")
        self.assertIn('<h2>${esc(title)}</h2>', page)
        self.assertNotIn('<h2>${title}</h2>', page)

        node = shutil.which("node")
        if not node:
            return

        _, outcomes_bytes = self.get("/outcomes.js")
        outcomes_js = outcomes_bytes.decode("utf-8")
        script_match = re.search(r"<script>(.*)</script>", page, re.DOTALL)
        self.assertIsNotNone(script_match, "inline dashboard script not found")
        index_js = script_match.group(1)

        marker = 'q1<span data-xss-canary="1">ok</span>'
        fig_marker = 'fig1<span data-xss-canary="1">ok</span>'
        driver = """
const vm = require("node:vm");
const payload = JSON.parse(process.argv[1]);
const elements = Object.create(null);
const el = (id) => (elements[id] ||= {
  id, innerHTML: "", textContent: "", style: {}, dataset: {},
  setAttribute() {}, getAttribute() { return ""; },
  insertAdjacentHTML() {}, querySelectorAll() { return []; },
});
const ctx = {
  console, JSON, String, Number, Boolean, Array, Object, Date, Error, RegExp, Math, Promise,
  encodeURIComponent,
  setInterval: () => 0,
  clearInterval: () => {},
  fetch: () => new Promise(() => {}),
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  localStorage: { getItem: () => null, setItem() {} },
  navigator: { clipboard: { writeText: async () => {} } },
  URL: { createObjectURL: () => "blob:test", revokeObjectURL() {} },
  document: {
    documentElement: { lang: "", dataset: {} },
    getElementById: el,
    addEventListener() {},
  },
};
vm.createContext(ctx);
vm.runInContext(payload.outcomesJs, ctx);
vm.runInContext(payload.indexJs, ctx);
const result = vm.runInContext(`
  data = {
    question_workbench: {
      questions: [{
        question_id: ${JSON.stringify(payload.marker)},
        task: "Test task",
        models: [],
        executed_outputs: [],
        validation_obligations: [],
        writer_eligibility: "blocked",
        writer_limits: [],
        paper_locations: [],
      }],
      paper_binding: { status: "unverified" },
    },
    figures: [{
      figure_id: ${JSON.stringify(payload.figMarker)},
      kind: "data",
      message: "Test figure",
      question_ids: [],
      caption: "",
      review_status: "pending",
      qa_status: "pending",
      previews: [],
      brief_exists: false,
    }],
    user_sources: [{ source_id: "src1", path: "a.yaml", freshness: "current" }],
    sources: [],
  };
  selection = { kind: "question", id: ${JSON.stringify(payload.marker)} };
  inspect();
  const questionHtml = $("inspector").innerHTML;
  selection = { kind: "figure", id: ${JSON.stringify(payload.figMarker)} };
  inspect();
  const figureHtml = $("inspector").innerHTML;
  lang = "en";
  selection = { kind: "source", id: "src1" };
  inspect();
  const sourceHtml = $("inspector").innerHTML;
  ({ questionHtml, figureHtml, sourceHtml });
`, ctx);
process.stdout.write(JSON.stringify(result));
"""
        proc = subprocess.run(
            [node, "-e", driver, json.dumps({
                "outcomesJs": outcomes_js,
                "indexJs": index_js,
                "marker": marker,
                "figMarker": fig_marker,
            })],
            text=True, capture_output=True, encoding="utf-8", check=True,
        )
        rendered = json.loads(proc.stdout)

        class _FirstH2Parser(HTMLParser):
            def __init__(self) -> None:
                super().__init__(convert_charrefs=True)
                self.in_h2 = False
                self.done = False
                self.nested_tags: list[str] = []
                self.text_parts: list[str] = []

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                if self.done:
                    return
                if tag == "h2" and not self.in_h2:
                    self.in_h2 = True
                elif self.in_h2:
                    self.nested_tags.append(tag)

            def handle_endtag(self, tag: str) -> None:
                if self.in_h2 and tag == "h2":
                    self.in_h2 = False
                    self.done = True

            def handle_data(self, chunk: str) -> None:
                if self.in_h2:
                    self.text_parts.append(chunk)

        for key, expected_text in [
            ("questionHtml", '<SPAN DATA-XSS-CANARY="1">OK</SPAN>'),
            ("figureHtml", fig_marker),
            ("sourceHtml", "Source & version"),
        ]:
            parser = _FirstH2Parser()
            parser.feed(rendered[key])
            self.assertEqual(parser.nested_tags, [], f"unexpected HTML tags parsed in {key}: {rendered[key]}")
            self.assertIn(expected_text, "".join(parser.text_parts))


if __name__ == "__main__":
    unittest.main()
