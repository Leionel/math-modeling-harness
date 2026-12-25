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

    def test_dashboard_has_no_innerhtml_append_writes(self) -> None:
        pattern = re.compile(r"innerHTML\s*\+=")
        for rel in ("dashboard/index.html", "dashboard/outcomes.js"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(
                pattern.findall(text),
                [],
                f"{rel} must batch HTML assembly instead of using innerHTML +=",
            )

    def test_dashboard_frontend_polling_diffing_search_and_settings(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is required to execute dashboard frontend regression tests")

        harness_js = r"""
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const repoRoot = process.argv[1];
const html = fs.readFileSync(path.join(repoRoot, "dashboard", "index.html"), "utf8");
const outcomesJs = fs.readFileSync(path.join(repoRoot, "dashboard", "outcomes.js"), "utf8");
const scriptMatch = html.match(/<script>\s*([\s\S]*?)<\/script>\s*<\/body>/);
assert.ok(scriptMatch, "inline dashboard script not found");
const inlineJs = scriptMatch[1];

function makeElement(id = "") {
  let _innerHTML = "";
  const listeners = new Map();
  const el = {
    id,
    dataset: {},
    textContent: "",
    title: "",
    value: "",
    open: false,
    onclick: null,
    innerHTMLWrites: 0,
    get innerHTML() {
      return _innerHTML;
    },
    set innerHTML(val) {
      this.innerHTMLWrites += 1;
      _innerHTML = String(val);
      if (id === "content") {
        // Recreate child elements that scripts query inside #content
        elements.delete("search");
        elements.delete("artifact-list");
        elements.delete("snapshot-details");
        if (_innerHTML.includes('id="search"')) {
          elements.set("search", makeElement("search"));
        }
        if (_innerHTML.includes('id="artifact-list"')) {
          elements.set("artifact-list", makeElement("artifact-list"));
        }
        if (_innerHTML.includes('id="snapshot-details"')) {
          const pre = makeElement("snapshot-pre");
          const details = makeElement("snapshot-details");
          details.querySelector = (sel) => (sel === "pre" ? pre : null);
          elements.set("snapshot-details", details);
        }
      }
    },
    insertAdjacentHTML(_pos, chunk) {
      _innerHTML += String(chunk);
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of listeners.get(evt.type) || []) fn(evt);
    },
    closest() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    focus() {},
    setSelectionRange() {},
  };
  return el;
}

const elements = new Map();
for (const id of [
  "brand", "project", "nav", "readonly", "breadcrumb", "connection",
  "refresh", "pause", "theme", "lang", "error", "content", "notice", "inspector",
]) {
  elements.set(id, makeElement(id));
}

const docListeners = new Map();
let docHidden = false;
const document = {
  documentElement: { lang: "zh-CN", dataset: {} },
  get hidden() {
    return docHidden;
  },
  getElementById(id) {
    return elements.get(id) || null;
  },
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  dispatch(type, evt = {}) {
    for (const fn of docListeners.get(type) || []) fn(evt);
  },
};

const intervals = [];
const timeouts = new Map();
let nextTimerId = 1;
let now = 1700000000000;

const baseSnapshot = {
  run_id: "RUN-1",
  project_root: "/tmp/proj",
  gate_status: "BLOCKED",
  first_blocked_gate: "M1",
  stage: "m1",
  operator_mode: "manual",
  status_exit_code: 1,
  gates: [{ gate: "M1", state: "blocked" }],
  blockers: [{ gate: "M1", message: "missing contract", next_action: "fill contract" }],
  pending_human_checkpoints: [],
  artifacts: [
    { artifact_id: "A1", role: "model_code", freshness: "current", lifecycle: "draft", path: "src/model.py" },
    { artifact_id: "A2", role: "paper_pdf", freshness: "current", lifecycle: "draft", path: "paper/main.pdf" },
  ],
  receipts: [],
  reviews: [],
  timeline: [],
  sources: ["mcp:get_run_state"],
  user_sources: [],
  figures: [],
  question_workbench: { questions: [] },
};

const fetchQueue = [];
let fetchCount = 0;

function enqueueSnapshot(obj, ok = true, status = 200) {
  fetchQueue.push(async () => ({
    ok,
    status,
    async text() {
      return JSON.stringify(obj);
    },
  }));
}

function enqueueFailure(msg) {
  fetchQueue.push(async () => {
    throw new Error(msg);
  });
}

const RealDate = Date;
class FakeDate extends RealDate {
  constructor(...args) {
    super(...(args.length ? args : [now]));
  }
  static now() {
    return now;
  }
}

const sandbox = {
  document,
  Date: FakeDate,
  URL: { createObjectURL: () => "blob:1", revokeObjectURL: () => {} },
  navigator: { clipboard: { writeText: async () => {} } },
  localStorage: { getItem: () => null, setItem: () => {} },
  matchMedia: () => ({ matches: false, addEventListener: () => {} }),
  setInterval(fn, ms) {
    intervals.push({ fn, ms });
    return intervals.length;
  },
  setTimeout(fn, ms) {
    const id = nextTimerId++;
    timeouts.set(id, { fn, ms });
    return id;
  },
  clearTimeout(id) {
    timeouts.delete(id);
  },
  async fetch(url) {
    assert.strictEqual(url, "/api/snapshot");
    fetchCount += 1;
    const handler = fetchQueue.shift();
    assert.ok(handler, "unexpected fetch call #" + fetchCount);
    return handler();
  },
  console,
  encodeURIComponent,
  JSON,
  Error,
  Set,
  Object,
  String,
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

async function flush() {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

(async () => {
  // Initial load
  enqueueSnapshot(baseSnapshot);
  vm.createContext(sandbox);
  vm.runInContext(outcomesJs, sandbox, { filename: "outcomes.js" });
  vm.runInContext(inlineJs, sandbox, { filename: "index.html" });
  await flush();

  assert.strictEqual(fetchCount, 1, "initial refresh should fetch once");
  const contentEl = elements.get("content");
  const writesAfterInit = contentEl.innerHTMLWrites;

  // 1) Hidden-tab gating on 10s interval
  assert.strictEqual(intervals.length, 1);
  assert.strictEqual(intervals[0].ms, 10000);
  docHidden = true;
  intervals[0].fn();
  await flush();
  assert.strictEqual(fetchCount, 1, "hidden tab must skip interval refresh");

  // Returning to visible triggers one immediate refresh
  docHidden = false;
  now += 15000;
  enqueueSnapshot(baseSnapshot);
  document.dispatch("visibilitychange");
  await flush();
  assert.strictEqual(fetchCount, 2, "visibilitychange to visible must refresh once");

  // 2) Unchanged snapshot skips render() and updates #connection
  assert.strictEqual(
    contentEl.innerHTMLWrites,
    writesAfterInit,
    "unchanged snapshot must not rewrite #content",
  );
  const connAfterSame = elements.get("connection").textContent;
  assert.ok(connAfterSame.length > 0);

  // Paused tab skips visibilitychange refresh
  elements.get("pause").onclick();
  document.dispatch("visibilitychange");
  await flush();
  assert.strictEqual(fetchCount, 2, "paused tab must skip visibilitychange refresh");
  elements.get("pause").onclick(); // resume

  // 3) Transport error recovery: failure renders error, next identical payload clears it & re-renders
  enqueueFailure("network down");
  now += 10000;
  intervals[0].fn();
  await flush();
  assert.strictEqual(fetchCount, 3);
  assert.ok(elements.get("error").innerHTML.includes("network down"));
  const writesAfterError = contentEl.innerHTMLWrites;

  enqueueSnapshot(baseSnapshot);
  now += 10000;
  intervals[0].fn();
  await flush();
  assert.strictEqual(fetchCount, 4);
  assert.strictEqual(elements.get("error").innerHTML, "");
  assert.strictEqual(
    contentEl.innerHTMLWrites,
    writesAfterError + 1,
    "recovery from transportError must re-render even if snapshot text matches previous",
  );

  // 4) Outcomes view batches innerHTML into a single write
  const clickBtn = (dataset) => ({
    target: {
      closest: (sel) =>
        Object.keys(dataset).some((k) =>
          sel.includes("data-" + k.replace(/[A-Z]/g, (m) => "-" + m.toLowerCase())),
        )
          ? { dataset }
          : null,
    },
  });
  const writesBeforeOutcomes = contentEl.innerHTMLWrites;
  document.dispatch("click", clickBtn({ view: "outcomes" }));
  assert.strictEqual(
    contentEl.innerHTMLWrites,
    writesBeforeOutcomes + 1,
    "renderOutcomes must write #content.innerHTML exactly once",
  );

  // 5) Scoped debounced #search preserves #search element identity
  document.dispatch("click", clickBtn({ view: "results" }));
  const searchEl = elements.get("search");
  const listEl = elements.get("artifact-list");
  assert.ok(searchEl && listEl, "results view must separate #search and #artifact-list");
  const writesBeforeSearch = contentEl.innerHTMLWrites;
  const listWritesBeforeSearch = listEl.innerHTMLWrites;

  searchEl.value = "model";
  document.dispatch("input", { target: searchEl });
  assert.strictEqual(elements.get("search"), searchEl, "#search node must not be replaced");
  assert.strictEqual(contentEl.innerHTMLWrites, writesBeforeSearch, "typing must not rewrite #content");
  assert.strictEqual(listEl.innerHTMLWrites, listWritesBeforeSearch, "search must be debounced");
  assert.strictEqual(timeouts.size, 1);
  const [timer] = timeouts.values();
  assert.strictEqual(timer.ms, 100);
  timer.fn();
  assert.strictEqual(listEl.innerHTMLWrites, listWritesBeforeSearch + 1);
  assert.ok(listEl.innerHTML.includes("src/model.py"));
  assert.ok(!listEl.innerHTML.includes("paper/main.pdf"));

  // 6) Lazy Settings <details> JSON serialization
  document.dispatch("click", clickBtn({ view: "settings" }));
  const details = elements.get("snapshot-details");
  assert.ok(details, "settings view must render #snapshot-details");
  const pre = details.querySelector("pre");
  assert.strictEqual(pre.textContent, "", "collapsed Settings <pre> must stay empty");
  details.open = true;
  details.dispatchEvent({ type: "toggle" });
  assert.strictEqual(
    pre.textContent,
    JSON.stringify(baseSnapshot, null, 2),
    "expanding Settings <details> must populate formatted snapshot JSON",
  );

  console.log("frontend-regression-ok");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        result = subprocess.run(
            [node, "-e", harness_js, str(ROOT)],
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("frontend-regression-ok", result.stdout)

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
  setTimeout: () => 0,
  clearTimeout: () => {},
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
