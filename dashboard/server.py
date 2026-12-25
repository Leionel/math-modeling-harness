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
import sys
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DASHBOARD_DIR = Path(__file__).resolve().parent
REPO_ROOT = DASHBOARD_DIR.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import mcp_server  # noqa: E402
from project_layout import resolve_control_path  # noqa: E402
from workflow_sources import source_catalog, read_source  # noqa: E402
from views.question_assets import figure_catalog, PREVIEW_TYPES  # noqa: E402

ALLOWED_ROOTS_ENV = "DASHBOARD_ALLOWED_ROOTS"
GATE_ORDER = ("S0", "M1", "P1", "P2", "W1", "W2", "S1", "F1")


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


def _snapshot_context(
    root: Path,
    warnings: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Read control files, receipts, and reviews once for a single snapshot request."""
    resolved_root = root.resolve()
    manifest = _read_json(
        resolve_control_path(root, "run_manifest.json"),
        root=root,
        warnings=warnings,
        scope="manifest",
    )
    run_index = _read_json(
        resolve_control_path(root, "run_index.json"),
        root=root,
        warnings=warnings,
        scope="receipts",
    )
    receipts: dict[str, dict[str, Any]] = {}
    failed_receipts: set[str] = set()
    raw_entries = run_index.get("receipts", [])
    if isinstance(raw_entries, list):
        for entry in raw_entries:
            if not isinstance(entry, dict):
                continue
            raw_path = entry.get("receipt_path")
            if not isinstance(raw_path, str) or not raw_path or raw_path in receipts:
                continue
            receipt_path = (root / raw_path).resolve()
            if not mcp_server.is_within(receipt_path, resolved_root):
                continue
            before = len(warnings) if warnings is not None else 0
            receipt = _read_json(receipt_path, root=root, warnings=warnings, scope="receipts")
            receipts[raw_path] = receipt
            if warnings is not None and len(warnings) > before:
                failed_receipts.add(raw_path)
    reviews: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted((root / "reports" / "review").glob("*.json")):
        if not mcp_server.is_within(path.resolve(), resolved_root):
            continue
        reviews.append((path, _read_json(path, root=root, warnings=warnings, scope="reviews")))
    return {
        "manifest": manifest,
        "run_index": run_index,
        "receipts": receipts,
        "failed_receipts": failed_receipts,
        "reviews": reviews,
    }


def _receipts(
    root: Path,
    warnings: list[dict[str, str]] | None = None,
    *,
    run_index: dict[str, Any] | None = None,
    receipts: dict[str, dict[str, Any]] | None = None,
    failed_receipts: set[str] | None = None,
) -> list[dict[str, Any]]:
    resolved_root = root.resolve()
    index = (
        run_index
        if run_index is not None
        else _read_json(
            resolve_control_path(root, "run_index.json"),
            root=root,
            warnings=warnings,
            scope="receipts",
        )
    )
    selected_ids = set(
        (index.get("selection") or {}).get("selected_receipt_ids", [])
    )
    rows = []
    for entry in index.get("receipts", []) if isinstance(index.get("receipts"), list) else []:
        if not isinstance(entry, dict):
            continue
        raw_path = str(entry.get("receipt_path", ""))
        receipt_path = (root / raw_path).resolve()
        if not mcp_server.is_within(receipt_path, resolved_root):
            continue
        if failed_receipts is not None and raw_path in failed_receipts:
            continue
        if receipts is not None and raw_path in receipts:
            receipt = receipts[raw_path]
        else:
            before = len(warnings) if warnings is not None else 0
            receipt = _read_json(receipt_path, root=root, warnings=warnings, scope="receipts")
            if warnings is not None and len(warnings) > before:
                continue
        rows.append({
            "receipt_id": entry.get("receipt_id"),
            "stage": entry.get("stage") or receipt.get("stage"),
            "selected": entry.get("receipt_id") in selected_ids,
            "exit_code": receipt.get("exit_code"),
            "argv": receipt.get("argv"),
            "started_at": receipt.get("started_at"),
            "finished_at": receipt.get("finished_at"),
            "path": entry.get("receipt_path"),
        })
    return sorted(rows, key=lambda row: str(row.get("started_at") or ""))


def _reviews(
    root: Path,
    warnings: list[dict[str, str]] | None = None,
    *,
    reviews: list[tuple[Path, dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    resolved_root = root.resolve()
    if reviews is None:
        review_items = [
            (path, _read_json(path, root=root, warnings=warnings, scope="reviews"))
            for path in sorted((root / "reports" / "review").glob("*.json"))
            if mcp_server.is_within(path.resolve(), resolved_root)
        ]
    else:
        review_items = reviews
    rows = []
    for path, report in review_items:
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
    state = _tool(root, "get_run_state", include_artifacts=True)
    warnings: list[dict[str, str]] = []
    ctx = _snapshot_context(root, warnings=warnings)
    manifest = ctx["manifest"]
    artifact_rows = state.get("artifacts") or []
    artifact_errors = state.get("artifact_errors") or []
    try:
        figures = figure_catalog(root, artifact_rows, manifest=manifest)
        figure_errors = []
    except (OSError, ValueError, TypeError, KeyError) as exc:
        figures = []
        figure_errors = [str(exc)]
    gates = [str(name).lower() for name in (state.get("gates_passed") or [])]
    blocked = str(state.get("first_blocked_gate") or "").lower()
    receipts = _receipts(
        root,
        warnings=warnings,
        run_index=ctx["run_index"],
        receipts=ctx["receipts"],
        failed_receipts=ctx["failed_receipts"],
    )
    reviews = _reviews(root, warnings=warnings, reviews=ctx["reviews"])
    source_errors: list[str] = [
        f"{item['path']}: {item['error']}"
        for item in warnings
        if item.get("scope") in {"receipts", "reviews"}
    ]
    try:
        user_sources = source_catalog(
            root,
            errors=source_errors,
            verify_digests=False,
            run_index=ctx["run_index"],
            receipts=ctx["receipts"],
            reviews=ctx["reviews"],
        )
    except (OSError, ValueError, TypeError) as exc:
        user_sources = []
        source_errors.append(str(exc))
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
        "artifacts": artifact_rows,
        "artifact_errors": artifact_errors,
        "receipts": receipts,
        "reviews": reviews,
        "timeline": _timeline(state, receipts, reviews, mode_history),
        "ai_usage_state": manifest.get("ai_usage_state"),
        "sources": [
            "mcp:get_run_state",
            "run_index.json + receipts/*.json", "reports/review/*.json", "run_manifest.json",
        ],
        "read_only": True,
        "user_sources": user_sources,
        "figures": figures,
        "figure_errors": figure_errors,
        "source_errors": source_errors,
        "warnings": warnings,
    }


class Handler(BaseHTTPRequestHandler):
    root: Path = Path(".")  # set by serve()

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
                self._json(200, snapshot(self.root))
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
