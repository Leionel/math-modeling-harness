"""Harness observability console: a read-only view over the MCP tool surface.

The deliberate design constraint: this server has **no write path**. Every byte
it renders comes from the same MCP tools an external agent calls
(``get_run_state``, ``list_artifacts``, ``check_gate``, ``verify_artifact``)
plus the generated evidence already on disk. A button here cannot approve a
freeze, pass a Gate or edit an artifact, because the Harness does not accept a
decision from a console — a human decision is a control-state record with its
own boundary, and a freeze is a producer command.

Run it against a demo project::

    python dashboard/server.py --project tmp/demo-run --port 8765

``DASHBOARD_ALLOWED_ROOTS`` (os.pathsep-separated) gates which project roots may
be served; unset means serve nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import threading
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DASHBOARD_DIR = Path(__file__).resolve().parent
REPO_ROOT = DASHBOARD_DIR.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import mcp_server  # noqa: E402
from project_layout import (  # noqa: E402
    CONTROL_FILENAMES,
    HIDDEN_STATE_RELATIVE,
    LAYOUT_MARKER_RELATIVE,
    resolve_control_path,
)
from workflow_sources import source_catalog, read_source  # noqa: E402
from views.question_assets import figure_catalog, PREVIEW_TYPES  # noqa: E402

ALLOWED_ROOTS_ENV = "DASHBOARD_ALLOWED_ROOTS"
GATE_ORDER = ("S0", "M1", "P1", "P2", "W1", "W2", "S1", "F1")
_CACHE_INIT_LOCK = threading.Lock()
_WATCHED_ROOT_FILES = (
    *CONTROL_FILENAMES,
    "00_PROJECT_BRIEF.md",
    "01_RESEARCH_NOTES.md",
    "02_MODEL_DECISION.md",
    "03_SOLUTION_REPORT.md",
)
_WATCHED_DIRS = (
    HIDDEN_STATE_RELATIVE,
    Path(".harness/authoring"),
    Path(".harness/contracts"),
    Path(".harness/evidence"),
    Path(".harness/indexes"),
    Path(".harness/receipts"),
    Path(".harness/reports"),
    Path(".harness/results"),
    Path(".harness/views"),
    Path("receipts"),
    Path("reports/review"),
    Path("figures"),
    Path("paper"),
)


def _tool(root: Path, name: str, **arguments: Any) -> dict[str, Any]:
    envelope = mcp_server.call_tool(name, {"project_root": str(root), **arguments}, None)
    return envelope.get("structuredContent") or {"errors": ["tool returned no structured content"]}


def _rel_path(root: Path | None, path: Path) -> str:
    if root is not None:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def _read_json(
    path: Path,
    *,
    root: Path | None = None,
    warnings: list[dict[str, str]] | None = None,
    scope: str = "",
) -> dict[str, Any]:
    if not path.exists():
        return {}
    rel = _rel_path(root, path)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if warnings is not None:
            warnings.append({"path": rel, "error": str(exc), "scope": scope})
        return {}
    if not isinstance(value, dict):
        if warnings is not None:
            warnings.append({"path": rel, "error": "expected a JSON object", "scope": scope})
        return {}
    return value


def _receipts(root: Path, warnings: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    index_path = resolve_control_path(root, "run_index.json")
    index = _read_json(index_path, root=root, warnings=warnings, scope="receipts")
    rows = []
    for entry in index.get("receipts", []) if isinstance(index.get("receipts"), list) else []:
        if not isinstance(entry, dict):
            continue
        receipt_path = (root / str(entry.get("receipt_path", ""))).resolve()
        if not mcp_server.is_within(receipt_path, root.resolve()):
            continue
        before = len(warnings) if warnings is not None else 0
        receipt = _read_json(receipt_path, root=root, warnings=warnings, scope="receipts")
        if warnings is not None and len(warnings) > before:
            continue
        rows.append({
            "receipt_id": entry.get("receipt_id"),
            "stage": entry.get("stage") or receipt.get("stage"),
            "selected": (entry.get("receipt_id") in (index.get("selection") or {}).get("selected_receipt_ids", [])),
            "exit_code": receipt.get("exit_code"),
            "argv": receipt.get("argv"),
            "started_at": receipt.get("started_at"),
            "finished_at": receipt.get("finished_at"),
            "path": entry.get("receipt_path"),
        })
    return sorted(rows, key=lambda row: str(row.get("started_at") or ""))


def _reviews(root: Path, warnings: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    rows = []
    for path in sorted((root / "reports" / "review").glob("*.json")):
        if not mcp_server.is_within(path.resolve(), root.resolve()):
            continue
        report = _read_json(path, root=root, warnings=warnings, scope="reviews")
        if "perspective" not in report:
            continue
        rows.append({
            "perspective": report.get("perspective"),
            "independence_level": report.get("independence_level"),
            "verdict": report.get("verdict"),
            "reviewed_at": report.get("reviewed_at"),
            "findings": len(report.get("findings") or []),
            "path": path.relative_to(root).as_posix(),
        })
    return rows


def _timeline(state: dict[str, Any], receipts: list[dict[str, Any]], reviews: list[dict[str, Any]],
              mode_history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge Gate, execution, review and operator-mode facts into one trace."""
    events: list[dict[str, Any]] = []
    for receipt in receipts:
        events.append({
            "at": receipt.get("started_at"),
            "kind": "execution",
            "label": f"{receipt.get('stage')} run",
            "detail": " ".join(str(item) for item in (receipt.get("argv") or [])[:3]),
            "ok": receipt.get("exit_code") == 0,
        })
    for review in reviews:
        events.append({
            "at": review.get("reviewed_at"),
            "kind": "review",
            "label": f"{review.get('perspective')} ({review.get('independence_level')})",
            "detail": f"verdict={review.get('verdict')} findings={review.get('findings')}",
            "ok": review.get("verdict") == "pass",
        })
    for entry in mode_history:
        events.append({
            "at": entry.get("set_at"),
            "kind": "mode",
            "label": f"operator mode → {entry.get('mode')}",
            "detail": f"set_by={entry.get('set_by')}",
            "ok": True,
        })
    return sorted(events, key=lambda row: str(row.get("at") or ""))


BOUNDARY_STAGES = ("S0", "F1")


MCP_ROOTS_ENV = "MATH_HARNESS_ALLOWED_ROOTS"


def _narrow_mcp_roots(root: Path) -> None:
    """Restrict the MCP fail-closed allowlist to the project being served."""

    configured = os.environ.get(MCP_ROOTS_ENV, "")
    entries = [Path(item).expanduser().resolve() for item in configured.split(os.pathsep) if item.strip()]
    if entries:
        if not any(mcp_server.is_within(root, allowed) for allowed in entries):
            msg = f"refusing {root}: outside {MCP_ROOTS_ENV}"
            raise RuntimeError(msg)
        return
    os.environ[MCP_ROOTS_ENV] = str(root)


def snapshot(root: Path) -> dict[str, Any]:
    """One recomputed view of a project. Nothing here is cached or written."""

    _narrow_mcp_roots(root.resolve())
    state = _tool(root, "get_run_state")
    artifacts = _tool(root, "list_artifacts")
    try:
        figures = figure_catalog(root, artifacts.get("artifacts") or [])
        figure_errors = []
    except (OSError, ValueError, TypeError, KeyError) as exc:
        figures = []
        figure_errors = [str(exc)]
    gates = [str(name).lower() for name in (state.get("gates_passed") or [])]
    blocked = str(state.get("first_blocked_gate") or "").lower()
    warnings: list[dict[str, str]] = []
    receipts = _receipts(root, warnings)
    reviews = _reviews(root, warnings)
    source_errors: list[str] = []
    try:
        user_sources = source_catalog(root, errors=source_errors)
    except (OSError, ValueError, TypeError) as exc:
        user_sources = []
        source_errors.append(str(exc))
    manifest = _read_json(
        resolve_control_path(root, "run_manifest.json"),
        root=root,
        warnings=warnings,
        scope="manifest",
    )
    seen_paths = {item["path"] for item in warnings}
    for err in source_errors:
        if ": " in err:
            err_path, err_msg = err.split(": ", 1)
            if err_path and err_path not in seen_paths:
                seen_paths.add(err_path)
                warnings.append({"path": err_path, "error": err_msg, "scope": "sources"})
    control = manifest.get("control") if isinstance(manifest.get("control"), dict) else {}
    mode_history = [row for row in control.get("operator_mode_history", []) if isinstance(row, dict)]
    checkpoints: dict[str, dict[str, Any]] = {}
    for row in manifest.get("human_checkpoints", []):
        if not isinstance(row, dict):
            continue
        stage = str(row.get("stage"))
        kept = checkpoints.get(stage)
        # A Gate counts the stage once any human row exists, so the console must
        # not let a later agent row hide the human decision beside it.
        if kept is None or (
            kept.get("actor_class", "human") == "agent" and row.get("actor_class", "human") == "human"
        ):
            checkpoints[stage] = row
    return {
        "project_root": str(root),
        "run_id": state.get("run_id"),
        "stage": state.get("stage"),
        "preset": state.get("preset"),
        "operator_mode": state.get("operator_mode"),
        "operator_mode_history": mode_history,
        "gate_status": state.get("gate_status"),
        "status_errors": state.get("errors") or [],
        "status_exit_code": state.get("status_exit_code"),
        "next_action": state.get("next_action"),
        "question_workbench": state.get("question_workbench"),
        "first_blocked_gate": state.get("first_blocked_gate"),
        "gates": [
            {
                "gate": gate,
                "state": (
                    "unknown" if state.get("gate_status") in {"ERROR", "LEGACY", None}
                    else "boundary" if gate in BOUNDARY_STAGES
                    else "passed" if gate.lower() in gates
                    else "blocked" if gate.lower() == blocked
                    else "locked"
                ),
                "human_checkpoint": (checkpoints.get(gate.lower()) or {}).get("decision"),
                "checkpoint_by": (checkpoints.get(gate.lower()) or {}).get("decided_by"),
                "checkpoint_actor": (
                    (checkpoints.get(gate.lower()) or {}).get("actor_class", "human")
                    if (checkpoints.get(gate.lower()) or {}).get("decision") else None
                ),
            }
            for gate in GATE_ORDER
        ],
        "blockers": state.get("blockers") or [],
        "next_actions": state.get("next_actions") or [],
        "stale_artifacts": state.get("stale_artifacts") or [],
        "pending_human_checkpoints": state.get("pending_human_checkpoints") or [],
        "artifacts": artifacts.get("artifacts") or [],
        "artifact_errors": artifacts.get("errors") or [],
        "receipts": receipts,
        "reviews": reviews,
        "timeline": _timeline(state, receipts, reviews, mode_history),
        "ai_usage_state": manifest.get("ai_usage_state"),
        "sources": [
            "mcp:get_run_state", "mcp:list_artifacts",
            "run_index.json + receipts/*.json", "reports/review/*.json", "run_manifest.json",
        ],
        "read_only": True,
        "user_sources": user_sources,
        "figures": figures,
        "figure_errors": figure_errors,
        "source_errors": source_errors,
        "warnings": warnings,
    }


def _snapshot_fingerprint(root: Path) -> tuple[tuple[str, int, int], ...]:
    """Compute a lightweight mtime/size fingerprint for snapshot inputs."""

    resolved_root = root.resolve()
    candidates: set[Path] = {resolved_root / LAYOUT_MARKER_RELATIVE}
    for name in _WATCHED_ROOT_FILES:
        candidates.add(resolved_root / name)
    for rel_dir in _WATCHED_DIRS:
        directory = resolved_root / rel_dir
        if directory.is_dir():
            for path in directory.rglob("*"):
                if path.is_file():
                    candidates.add(path)
    for control_dir in (resolved_root, resolved_root / HIDDEN_STATE_RELATIVE):
        dag = _read_json(control_dir / "artifact_dag.json")
        nodes = dag.get("nodes")
        if isinstance(nodes, list):
            for node in nodes:
                if isinstance(node, dict) and isinstance(node.get("path"), str):
                    target = (resolved_root / node["path"]).resolve()
                    if mcp_server.is_within(target, resolved_root):
                        candidates.add(target)
        index = _read_json(control_dir / "run_index.json")
        receipts = index.get("receipts")
        if isinstance(receipts, list):
            for entry in receipts:
                if isinstance(entry, dict) and isinstance(entry.get("receipt_path"), str):
                    target = (resolved_root / entry["receipt_path"]).resolve()
                    if mcp_server.is_within(target, resolved_root):
                        candidates.add(target)
    entries: list[tuple[str, int, int]] = []
    for path in candidates:
        try:
            info = path.stat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        try:
            rel = path.resolve().relative_to(resolved_root).as_posix()
        except (OSError, ValueError):
            continue
        entries.append((rel, info.st_mtime_ns, info.st_size))
    return tuple(sorted(entries))


def _server_cache(server: Any) -> tuple[threading.Lock, dict[str, Any]]:
    cache = getattr(server, "_snapshot_cache", None)
    if cache is None:
        with _CACHE_INIT_LOCK:
            cache = getattr(server, "_snapshot_cache", None)
            if cache is None:
                cache = (threading.Lock(), {})
                server._snapshot_cache = cache
    return cache


class Handler(BaseHTTPRequestHandler):
    root: Path = Path(".")  # set by serve()

    def _cached_snapshot(self, *, force: bool = False) -> dict[str, Any]:
        root = self.root.resolve()
        _narrow_mcp_roots(root)
        fingerprint = _snapshot_fingerprint(root)
        lock, cache = _server_cache(self.server)
        with lock:
            if (
                not force
                and cache.get("root") == root
                and cache.get("fingerprint") == fingerprint
                and "payload" in cache
            ):
                return cache["payload"]
            payload = snapshot(root)
            cache["root"] = root
            cache["fingerprint"] = fingerprint
            cache["payload"] = payload
            return payload

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
        route = urlsplit(self.path)
        if route.path == "/api/figure":
            try:
                _narrow_mcp_roots(self.root.resolve())
                params = parse_qs(route.query)
                identifier = params.get("id", [""])[0]
                figures = figure_catalog(self.root)
                figure = next((row for row in figures if row["figure_id"] == identifier), None)
                index = int(params.get("file", ["0"])[0])
                if figure is None or index < 0 or index >= len(figure["previews"]):
                    self._json(404, {"error": "figure preview is not declared"})
                    return
                path = (self.root / figure["previews"][index]["path"]).resolve()
                if not path.is_relative_to(self.root.resolve()):
                    raise ValueError("figure preview escapes project")
                if not path.is_file():
                    self._json(404, {"error": "declared figure has not been produced"})
                    return
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", PREVIEW_TYPES.get(path.suffix.lower(), "application/octet-stream"))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "sandbox")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", "inline" if path.suffix.lower() in PREVIEW_TYPES and "download" not in params else "attachment")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ValueError, TypeError, mcp_server.ToolCallError, RuntimeError) as exc:
                self._json(403, {"error": str(exc)})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return
        if route.path == "/api/source":
            try:
                _narrow_mcp_roots(self.root.resolve())
                identifier = parse_qs(route.query).get("id", [""])[0]
                self._json(200, read_source(self.root, identifier))
            except (KeyError, FileNotFoundError) as exc:
                self._json(404, {"error": str(exc)})
            except (ValueError, RuntimeError, mcp_server.ToolCallError) as exc:
                self._json(403, {"error": str(exc)})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return
        if self.path in ("/", "/index.html"):
            self._send(200, (DASHBOARD_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            return
        if route.path == "/outcomes.js":
            self._send(200, (DASHBOARD_DIR / "outcomes.js").read_bytes(), "text/javascript; charset=utf-8")
            return
        if route.path == "/api/artifact":
            wanted = parse_qs(route.query).get("id", [""])[0]
            try:
                _narrow_mcp_roots(self.root.resolve())
                listed = _tool(self.root, "list_artifacts")
                node = next((row for row in listed.get("artifacts", []) if row.get("artifact_id") == wanted), None)
                if node is None:
                    self._json(404, {"error": "artifact is not registered"})
                    return
                path = (self.root / str(node.get("path", ""))).resolve()
                if not mcp_server.is_within(path, self.root.resolve()):
                    self._json(403, {"error": "artifact is outside the project root"})
                    return
                if not path.is_file():
                    self._json(404, {"error": "registered artifact has not been produced"})
                    return
                preview_types = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
                content_type = preview_types.get(path.suffix.lower(), "application/octet-stream")
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "sandbox")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", "attachment" if "download" in parse_qs(route.query) or content_type == "application/octet-stream" else "inline")
                body = path.read_bytes()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (mcp_server.ToolCallError, RuntimeError) as exc:
                self._json(403, {"error": str(exc)})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return
        if route.path == "/api/snapshot":
            try:
                params = parse_qs(route.query)
                force = params.get("force", [""])[0] in {"1", "true", "yes"}
                self._json(200, self._cached_snapshot(force=force))
            except (mcp_server.ToolCallError, RuntimeError) as exc:
                self._json(403, {"error": str(exc)})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return
        self._json(404, {"error": f"no route {self.path}"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
        self._json(405, {
            "error": "the console is read-only by design",
            "why": (
                "a Gate PASS, freeze, receipt or human decision must come from a producer command "
                "or a control-state record, never from a dashboard button"
            ),
            "instead": "harness check <GATE> · harness freeze · harness ai verify · harness review",
        })

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - protocol name
        sys.stderr.write(f"dashboard: {format % args}\n")


def _validate_project(project: Path) -> Path | None:
    resolved = project.resolve()
    if not resolved.exists():
        print(f"error: project directory does not exist: {resolved}", file=sys.stderr)
        return None
    if not resolved.is_dir():
        print(f"error: project path is not a directory: {resolved}", file=sys.stderr)
        return None
    return resolved


def serve(project: Path, port: int, host: str = "127.0.0.1") -> int:
    resolved = _validate_project(project)
    if resolved is None:
        return 2
    allowed = os.environ.get(ALLOWED_ROOTS_ENV, "")
    roots = [Path(item).expanduser().resolve() for item in allowed.split(os.pathsep) if item.strip()]
    if roots and resolved not in roots:
        print(
            f"refusing to serve {project}: not in {ALLOWED_ROOTS_ENV} "
            f"({allowed!r}); unset it to serve any single explicit project",
            file=sys.stderr,
        )
        return 2
    Handler.root = resolved
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"harness console: http://{host}:{server.server_address[1]}/  project={resolved}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path, help="contest project root to observe")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--snapshot", action="store_true", help="print one snapshot and exit")
    args = parser.parse_args(argv)
    resolved = _validate_project(args.project)
    if resolved is None:
        return 2
    if args.snapshot:
        print(json.dumps(snapshot(resolved), ensure_ascii=False, indent=2))
        return 0
    return serve(resolved, args.port, args.host)


if __name__ == "__main__":
    raise SystemExit(main())
