#!/usr/bin/env python3
"""Diff two v2 run roots as facts, never as a verdict.

``diff_runs`` answers "what changed between these two states?" with identities,
root-level leaf changes, artifact freshness, receipt outcomes, gate outcomes and
review verdicts.  ``compare_runs`` adds the scientific-branching question: are
the checkpoints each side recorded still true?  Neither function ranks a branch
or names a better model.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import checkpoints  # noqa: E402
import runtime  # noqa: E402
from _common import load_structured, rel_path, require_within, sha256_file  # noqa: E402
from project_layout import StateLayoutError, resolve_control_path, resolve_manifest_path  # noqa: E402
from runtime_state import RuntimeStateError, load_runtime_state  # noqa: E402

LEAF_DIFF_CAP = 40


def _leaf_diff(
    a: Any,
    b: Any,
    path: str,
    added: list[str],
    removed: list[str],
    changed: list[dict[str, Any]],
) -> None:
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        for key in sorted(set(a) | set(b)):
            child = f"{path}.{key}"
            if key not in a:
                added.append(child)
            elif key not in b:
                removed.append(child)
            else:
                _leaf_diff(a[key], b[key], child, added, removed, changed)
        return
    if isinstance(a, list) and isinstance(b, list):
        for index in range(max(len(a), len(b))):
            child = f"{path}[{index}]"
            if index >= len(a):
                added.append(child)
            elif index >= len(b):
                removed.append(child)
            else:
                _leaf_diff(a[index], b[index], child, added, removed, changed)
        return
    if a != b:
        changed.append({"path": path, "a": a, "b": b})


def _root_documents(root: Path, manifest: Mapping[str, Any]) -> dict[str, Any]:
    documents: dict[str, Any] = {}
    roots = manifest.get("roots")
    for name in sorted(roots) if isinstance(roots, Mapping) else []:
        reference = roots.get(name)
        raw = reference.get("path") if isinstance(reference, Mapping) else None
        if not isinstance(raw, str):
            continue
        path = (root / raw).resolve()
        if not path.is_file():
            documents[name] = {"path": rel_path(path, root), "absent": True}
            continue
        try:
            documents[name] = {
                "path": rel_path(path, root),
                "sha256": sha256_file(path),
                "document": load_structured(path),
            }
        except (OSError, ValueError, TypeError) as exc:
            documents[name] = {"path": rel_path(path, root), "error": str(exc)}
    return documents


def project_facts(root: Path) -> dict[str, Any]:
    """Read one side of the comparison without writing anything."""

    try:
        manifest_path = resolve_manifest_path(root)
        manifest = load_structured(manifest_path)
    except (OSError, ValueError, TypeError) as exc:
        return {"root": str(root), "ok": False, "errors": [f"cannot read manifest: {exc}"]}
    if not isinstance(manifest, Mapping):
        return {"root": str(root), "ok": False, "errors": ["run_manifest must be an object"]}
    facts: dict[str, Any] = {
        "root": str(root),
        "ok": True,
        "manifest": {"path": rel_path(manifest_path, root), "sha256": sha256_file(manifest_path)},
        "run": {
            "project_id": manifest.get("project_id"),
            "run_id": manifest.get("run_id"),
            "schema_version": manifest.get("schema_version"),
            "preset": manifest.get("preset"),
            "stage": manifest.get("stage"),
            "status": manifest.get("status"),
        },
        "errors": [],
    }
    state = None
    try:
        state = load_runtime_state(manifest_path, project_root=root, allow_legacy=False)
    except (OSError, ValueError, TypeError, RuntimeStateError) as exc:
        facts["errors"].append(str(exc))
    state_view = runtime.get_state(root)
    payload = state_view.payload
    gates = payload.get("gates", {}) if isinstance(payload.get("gates"), Mapping) else {}
    receipts = payload.get("receipts", {}) if isinstance(payload.get("receipts"), Mapping) else {}
    dag = payload.get("dag", {}) if isinstance(payload.get("dag"), Mapping) else {}
    review = payload.get("review", {}) if isinstance(payload.get("review"), Mapping) else {}
    facts["gates"] = {
        "statuses": {name: view.get("status") for name, view in sorted(gates.items()) if isinstance(view, Mapping)},
        "first_blocked_gate": payload.get("first_blocked_gate"),
    }
    artifacts = dag.get("artifacts", []) if isinstance(dag.get("artifacts"), list) else []
    digests: dict[str, str] = {}
    for row in artifacts:
        if not isinstance(row, Mapping) or not isinstance(row.get("artifact_id"), str):
            continue
        raw = row.get("path")
        if not isinstance(raw, str):
            continue
        path = (root / raw).resolve()
        if path.is_file():
            digests[str(row["artifact_id"])] = sha256_file(path)
    facts["artifacts"] = {
        "ids": sorted(str(row.get("artifact_id")) for row in artifacts if isinstance(row, Mapping)),
        "stale": sorted(str(row.get("artifact_id")) for row in artifacts if isinstance(row, Mapping) and row.get("freshness") != "current"),
        "digests": dict(sorted(digests.items())),
    }
    facts["receipts"] = {
        "count": receipts.get("count", 0),
        "failed_ids": sorted(str(value) for value in receipts.get("failed_receipt_ids", [])),
        "successful_stages": sorted(str(value) for value in receipts.get("successful_stages", [])),
    }
    perspectives = review.get("perspectives", {}) if isinstance(review.get("perspectives"), Mapping) else {}
    facts["review"] = {
        "verdicts": {
            name: view.get("verdict") if isinstance(view, Mapping) else None
            for name, view in sorted(perspectives.items())
        }
    }
    fork_record = root / checkpoints.FORK_RECORD
    if fork_record.is_file():
        try:
            fork = load_structured(fork_record)
        except (OSError, ValueError, TypeError):
            fork = None
        if isinstance(fork, Mapping):
            facts["fork"] = {
                "fork_id": fork.get("fork_id"),
                "parent_root": fork.get("parent_root"),
                "parent_checkpoint": fork.get("parent_checkpoint"),
            }
    facts["checkpoints"] = [row["name"] for row in checkpoints.list_checkpoints(root)]
    if state is None:
        facts["ok"] = False
    return facts


def diff_runs(root_a: Path | str, root_b: Path | str) -> dict[str, Any]:
    """Return the factual difference between two run roots."""

    a = Path(root_a).resolve()
    b = Path(root_b).resolve()
    facts_a = project_facts(a)
    facts_b = project_facts(b)
    documents_a = _root_documents(a, {}) if not facts_a.get("ok") else _root_documents(a, load_structured(resolve_manifest_path(a)))
    documents_b = _root_documents(b, {}) if not facts_b.get("ok") else _root_documents(b, load_structured(resolve_manifest_path(b)))
    roots: dict[str, Any] = {}
    for name in sorted(set(documents_a) | set(documents_b)):
        entry_a = documents_a.get(name, {})
        entry_b = documents_b.get(name, {})
        added: list[str] = []
        removed: list[str] = []
        changed: list[dict[str, Any]] = []
        if "document" in entry_a and "document" in entry_b:
            _leaf_diff(entry_a["document"], entry_b["document"], "$", added, removed, changed)
        roots[name] = {
            "a": {key: entry_a[key] for key in ("path", "sha256", "absent", "error") if key in entry_a},
            "b": {key: entry_b[key] for key in ("path", "sha256", "absent", "error") if key in entry_b},
            "sha256_equal": entry_a.get("sha256") == entry_b.get("sha256"),
            "added": added[:LEAF_DIFF_CAP],
            "removed": removed[:LEAF_DIFF_CAP],
            "changed": changed[:LEAF_DIFF_CAP],
            "truncated": any(len(items) > LEAF_DIFF_CAP for items in (added, removed, changed)),
        }
    digests_a = facts_a.get("artifacts", {}).get("digests", {})
    digests_b = facts_b.get("artifacts", {}).get("digests", {})
    artifact_ids_a = set(facts_a.get("artifacts", {}).get("ids", []))
    artifact_ids_b = set(facts_b.get("artifacts", {}).get("ids", []))
    stale_a = set(facts_a.get("artifacts", {}).get("stale", []))
    stale_b = set(facts_b.get("artifacts", {}).get("stale", []))
    gate_status_a = facts_a.get("gates", {}).get("statuses", {})
    gate_status_b = facts_b.get("gates", {}).get("statuses", {})
    review_a = facts_a.get("review", {}).get("verdicts", {})
    review_b = facts_b.get("review", {}).get("verdicts", {})
    return {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ok": bool(facts_a.get("ok")) and bool(facts_b.get("ok")),
        "a": facts_a,
        "b": facts_b,
        "roots": roots,
        "artifacts": {
            "added": sorted(artifact_ids_b - artifact_ids_a),
            "removed": sorted(artifact_ids_a - artifact_ids_b),
            "stale_only_in_a": sorted(stale_a - stale_b),
            "stale_only_in_b": sorted(stale_b - stale_a),
            "content_changed": [
                {"artifact_id": artifact_id, "a": digests_a[artifact_id], "b": digests_b[artifact_id]}
                for artifact_id in sorted(set(digests_a) & set(digests_b))
                if digests_a[artifact_id] != digests_b[artifact_id]
            ],
        },
        "gates": {
            "changed": {
                name: {"a": gate_status_a.get(name), "b": gate_status_b.get(name)}
                for name in sorted(set(gate_status_a) | set(gate_status_b))
                if gate_status_a.get(name) != gate_status_b.get(name)
            }
        },
        "receipts": {
            "count_a": facts_a.get("receipts", {}).get("count"),
            "count_b": facts_b.get("receipts", {}).get("count"),
            "failed_only_in_a": sorted(set(facts_a.get("receipts", {}).get("failed_ids", [])) - set(facts_b.get("receipts", {}).get("failed_ids", []))),
            "failed_only_in_b": sorted(set(facts_b.get("receipts", {}).get("failed_ids", [])) - set(facts_a.get("receipts", {}).get("failed_ids", []))),
        },
        "review": {
            "changed": {
                name: {"a": review_a.get(name), "b": review_b.get(name)}
                for name in sorted(set(review_a) | set(review_b))
                if review_a.get(name) != review_b.get(name)
            }
        },
    }


def compare_runs(root_a: Path | str, root_b: Path | str) -> tuple[dict[str, Any], int]:
    """Return the diff plus each side's checkpoint truth, and an exit code."""

    a = Path(root_a).resolve()
    b = Path(root_b).resolve()
    document = diff_runs(a, b)
    problems: list[str] = []
    for side, root in (("a", a), ("b", b)):
        statuses: list[dict[str, Any]] = []
        for row in checkpoints.list_checkpoints(root):
            ok, errors = checkpoints.verify_checkpoint(root, str(row["name"]))
            statuses.append({"name": row["name"], "ok": ok, "errors": errors})
            if not ok:
                problems.extend(f"{side}: {error}" for error in errors)
        document[side]["checkpoints"] = statuses
    document["ok"] = bool(document["ok"]) and not problems
    document["checkpoint_problems"] = sorted(problems)
    return document, (0 if document["ok"] else 1)


def human_summary(document: Mapping[str, Any]) -> str:
    """Render the fact table the way both CLIs print it."""

    lines = [
        f"a: {document['a'].get('run', {}).get('run_id')}  b: {document['b'].get('run', {}).get('run_id')}",
    ]
    for name, entry in document["roots"].items():
        lines.append(f"root {name}: sha256_equal={entry['sha256_equal']} changed={len(entry['changed'])}")
        for change in entry["changed"][:10]:
            lines.append(f"  {change['path']}: {change['a']!r} -> {change['b']!r}")
    content_changed = document["artifacts"]["content_changed"]
    if content_changed:
        lines.append(f"artifact content changed: {len(content_changed)}")
        for row in content_changed[:10]:
            lines.append(f"  {row['artifact_id']}: {row['a'][:12]} -> {row['b'][:12]}")
    lines.append(f"gates changed: {len(document['gates']['changed'])}")
    for name, entry in document["gates"]["changed"].items():
        lines.append(f"  {name}: {entry['a']} -> {entry['b']}")
    if "checkpoint_problems" in document:
        lines.append(f"checkpoint problems: {len(document['checkpoint_problems'])}")
        for problem in document["checkpoint_problems"][:10]:
            lines.append(f"  {problem}")
    return "\n".join(lines)


_RECEIPT_COMPARE_FIELDS = (
    "stage",
    "argv",
    "exit_code",
    "started_at",
    "finished_at",
    "duration_s",
    "seed",
    "cwd",
    "command_id",
    "run_id",
    "selected",
    "stdout_sha256",
    "stderr_sha256",
)


def _index_receipts(root: Path) -> tuple[dict[str, dict[str, Any]], set[str], list[str]]:
    errors: list[str] = []
    try:
        index_path = resolve_control_path(root, "run_index.json")
    except StateLayoutError as exc:
        return {}, set(), [str(exc)]
    if not index_path.is_file():
        return {}, set(), [f"run_index.json does not exist under {root}"]
    try:
        index = load_structured(index_path)
    except (OSError, ValueError, TypeError) as exc:
        return {}, set(), [f"cannot read run_index.json: {exc}"]
    if not isinstance(index, Mapping):
        return {}, set(), ["run_index.json must be an object"]
    selection = index.get("selection") if isinstance(index.get("selection"), Mapping) else {}
    selected_ids = {str(item) for item in (selection.get("selected_receipt_ids") or [])}
    entries: dict[str, dict[str, Any]] = {}
    for entry in index.get("receipts", []) if isinstance(index.get("receipts"), list) else []:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("receipt_id"), str):
            continue
        entries[str(entry["receipt_id"])] = dict(entry)
    return entries, selected_ids, errors


def _load_one_receipt(
    root: Path,
    receipt_id: str,
    entries: Mapping[str, Mapping[str, Any]],
    selected_ids: set[str],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    entry = entries.get(receipt_id)
    if entry is None:
        return None, None, f"receipt not found in run_index.json: {receipt_id}"
    raw_path = entry.get("receipt_path")
    if not isinstance(raw_path, str) or not raw_path:
        return None, None, f"receipt {receipt_id} has no receipt_path in run_index.json"
    try:
        receipt_path = require_within((root / raw_path).resolve(), root, label=f"receipt {receipt_id}")
    except ValueError as exc:
        return None, None, str(exc)
    if not receipt_path.is_file():
        return None, None, f"receipt file does not exist: {raw_path}"
    try:
        document = load_structured(receipt_path)
    except (OSError, ValueError, TypeError) as exc:
        return None, None, f"cannot read receipt {receipt_id}: {exc}"
    if not isinstance(document, Mapping):
        return None, None, f"receipt {receipt_id} must be a JSON object"
    raw = dict(document)
    summary = {
        "receipt_id": receipt_id,
        "path": rel_path(receipt_path, root),
        "stage": raw.get("stage") or entry.get("stage"),
        "command_id": raw.get("command_id"),
        "run_id": raw.get("run_id"),
        "argv": raw.get("argv") or [],
        "cwd": raw.get("cwd"),
        "exit_code": raw.get("exit_code"),
        "started_at": raw.get("started_at"),
        "finished_at": raw.get("finished_at"),
        "duration_s": raw.get("duration_s"),
        "seed": raw.get("seed"),
        "selected": receipt_id in selected_ids,
        "stdout_path": raw.get("stdout_path"),
        "stderr_path": raw.get("stderr_path"),
        "stdout_sha256": raw.get("stdout_sha256"),
        "stderr_sha256": raw.get("stderr_sha256"),
        "input_refs": [dict(row) for row in (raw.get("input_refs") or []) if isinstance(row, Mapping)],
        "output_refs": [dict(row) for row in (raw.get("output_refs") or []) if isinstance(row, Mapping)],
    }
    return summary, raw, None


def _diff_artifact_refs(
    refs_a: list[Mapping[str, Any]],
    refs_b: list[Mapping[str, Any]],
) -> dict[str, Any]:
    def _keyed(refs: list[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for ref in refs:
            key = str(ref.get("artifact_id") or ref.get("path") or "")
            if key:
                result[key] = {
                    "key": key,
                    "artifact_id": ref.get("artifact_id"),
                    "path": ref.get("path"),
                    "sha256": ref.get("sha256"),
                }
        return result

    map_a = _keyed(refs_a)
    map_b = _keyed(refs_b)
    added = [map_b[key] for key in sorted(set(map_b) - set(map_a))]
    removed = [map_a[key] for key in sorted(set(map_a) - set(map_b))]
    changed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    for key in sorted(set(map_a) & set(map_b)):
        item_a = map_a[key]
        item_b = map_b[key]
        if item_a.get("sha256") != item_b.get("sha256") or item_a.get("path") != item_b.get("path"):
            changed.append(
                {
                    "key": key,
                    "artifact_id": item_a.get("artifact_id") or item_b.get("artifact_id"),
                    "path_a": item_a.get("path"),
                    "path_b": item_b.get("path"),
                    "sha256_a": item_a.get("sha256"),
                    "sha256_b": item_b.get("sha256"),
                }
            )
        else:
            unchanged.append(item_a)
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged": unchanged,
    }


def diff_receipts(project_root: Path | str, receipt_id_a: str, receipt_id_b: str) -> dict[str, Any]:
    """Compare two execution receipts inside one project root as factual deltas."""

    root = Path(project_root).resolve()
    entries, selected_ids, errors = _index_receipts(root)
    summary_a, raw_a, err_a = _load_one_receipt(root, receipt_id_a, entries, selected_ids) if not errors else (None, None, None)
    summary_b, raw_b, err_b = _load_one_receipt(root, receipt_id_b, entries, selected_ids) if not errors else (None, None, None)
    if err_a:
        errors.append(err_a)
    if err_b:
        errors.append(err_b)

    fields: dict[str, dict[str, Any]] = {}
    inputs: dict[str, Any] = {"added": [], "removed": [], "changed": [], "unchanged": []}
    outputs: dict[str, Any] = {"added": [], "removed": [], "changed": [], "unchanged": []}
    leaf_added: list[str] = []
    leaf_removed: list[str] = []
    leaf_changed: list[dict[str, Any]] = []

    if summary_a is not None and summary_b is not None and raw_a is not None and raw_b is not None:
        for field in _RECEIPT_COMPARE_FIELDS:
            val_a = summary_a.get(field)
            val_b = summary_b.get(field)
            fields[field] = {"a": val_a, "b": val_b, "changed": val_a != val_b}
        inputs = _diff_artifact_refs(summary_a["input_refs"], summary_b["input_refs"])
        outputs = _diff_artifact_refs(summary_a["output_refs"], summary_b["output_refs"])
        _leaf_diff(raw_a, raw_b, "$", leaf_added, leaf_removed, leaf_changed)

    return {
        "schema_version": "1.0",
        "kind": "receipt_diff",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ok": not errors,
        "errors": errors,
        "project_root": str(root),
        "a": summary_a or {"receipt_id": receipt_id_a, "missing": True},
        "b": summary_b or {"receipt_id": receipt_id_b, "missing": True},
        "fields": fields,
        "inputs": inputs,
        "outputs": outputs,
        "leaf_diff": {
            "added": leaf_added[:LEAF_DIFF_CAP],
            "removed": leaf_removed[:LEAF_DIFF_CAP],
            "changed": leaf_changed[:LEAF_DIFF_CAP],
            "truncated": any(len(items) > LEAF_DIFF_CAP for items in (leaf_added, leaf_removed, leaf_changed)),
        },
    }


def _short_hash(value: Any) -> str:
    if isinstance(value, str) and len(value) > 12:
        return value[:12]
    return "—" if value is None else str(value)


def _fmt_val(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value)


def format_receipt_diff_text(document: Mapping[str, Any]) -> str:
    """Render a receipt diff as human-readable plain text."""

    id_a = document.get("a", {}).get("receipt_id")
    id_b = document.get("b", {}).get("receipt_id")
    lines = [f"Receipt diff: {id_a} vs {id_b}"]
    if not document.get("ok"):
        for err in document.get("errors") or []:
            lines.append(f"Error: {err}")
        return "\n".join(lines)

    lines.append("Fields:")
    for name, entry in (document.get("fields") or {}).items():
        marker = "*" if entry.get("changed") else " "
        val_a = _short_hash(entry.get("a")) if name.endswith("sha256") else _fmt_val(entry.get("a"))
        val_b = _short_hash(entry.get("b")) if name.endswith("sha256") else _fmt_val(entry.get("b"))
        lines.append(f" {marker} {name}: {val_a} -> {val_b}")

    for label, section in (("Inputs", document.get("inputs") or {}), ("Outputs", document.get("outputs") or {})):
        lines.append(f"{label}:")
        has_rows = False
        for row in section.get("changed") or []:
            has_rows = True
            lines.append(f" * {row['key']}: {_short_hash(row.get('sha256_a'))} -> {_short_hash(row.get('sha256_b'))}")
        for row in section.get("added") or []:
            has_rows = True
            lines.append(f" + {row['key']}: {_short_hash(row.get('sha256'))} (added in B)")
        for row in section.get("removed") or []:
            has_rows = True
            lines.append(f" - {row['key']}: {_short_hash(row.get('sha256'))} (removed in B)")
        for row in section.get("unchanged") or []:
            has_rows = True
            lines.append(f"   {row['key']}: {_short_hash(row.get('sha256'))} (unchanged)")
        if not has_rows:
            lines.append("   (none)")

    leaf = document.get("leaf_diff") or {}
    lines.append(
        f"Leaf differences: changed={len(leaf.get('changed') or [])} "
        f"added={len(leaf.get('added') or [])} removed={len(leaf.get('removed') or [])}"
    )
    for row in (leaf.get("changed") or [])[:15]:
        lines.append(f"  {row['path']}: {row['a']!r} -> {row['b']!r}")
    return "\n".join(lines)


def format_receipt_diff_markdown(document: Mapping[str, Any]) -> str:
    """Render a receipt diff as Markdown tables matching DVC exp diff --md workflows."""

    id_a = document.get("a", {}).get("receipt_id")
    id_b = document.get("b", {}).get("receipt_id")
    lines = [f"# Receipt Diff: `{id_a}` vs `{id_b}`", ""]
    if not document.get("ok"):
        for err in document.get("errors") or []:
            lines.append(f"- **Error**: {err}")
        return "\n".join(lines)

    def _md_cell(value: str) -> str:
        return value.replace("|", "\\|").replace("\n", " ")

    lines.extend([
        "## Execution Metadata",
        "",
        f"| Field | `{id_a}` | `{id_b}` | Changed |",
        "| --- | --- | --- | --- |",
    ])
    for name, entry in (document.get("fields") or {}).items():
        val_a = _short_hash(entry.get("a")) if name.endswith("sha256") else _fmt_val(entry.get("a"))
        val_b = _short_hash(entry.get("b")) if name.endswith("sha256") else _fmt_val(entry.get("b"))
        changed = "yes" if entry.get("changed") else "no"
        lines.append(f"| `{name}` | `{_md_cell(val_a)}` | `{_md_cell(val_b)}` | {changed} |")

    for heading, section in (
        ("## Output Artifact Digests", document.get("outputs") or {}),
        ("## Input Artifact Digests", document.get("inputs") or {}),
    ):
        lines.extend(["", heading, ""])
        rows: list[tuple[str, str, str, str]] = []
        for row in section.get("changed") or []:
            rows.append((row["key"], _short_hash(row.get("sha256_a")), _short_hash(row.get("sha256_b")), "changed"))
        for row in section.get("added") or []:
            rows.append((row["key"], "—", _short_hash(row.get("sha256")), "added"))
        for row in section.get("removed") or []:
            rows.append((row["key"], _short_hash(row.get("sha256")), "—", "removed"))
        for row in section.get("unchanged") or []:
            rows.append((row["key"], _short_hash(row.get("sha256")), _short_hash(row.get("sha256")), "unchanged"))
        if rows:
            lines.extend([f"| Artifact | `{id_a}` | `{id_b}` | Status |", "| --- | --- | --- | --- |"])
            for key, dig_a, dig_b, status in rows:
                lines.append(f"| `{_md_cell(key)}` | `{_md_cell(dig_a)}` | `{_md_cell(dig_b)}` | {status} |")
        else:
            lines.append("_None recorded._")

    leaf = document.get("leaf_diff") or {}
    lines.extend(["", "## Structured Leaf Differences", ""])
    if leaf.get("changed") or leaf.get("added") or leaf.get("removed"):
        for row in leaf.get("changed") or []:
            lines.append(f"- `{row['path']}`: `{row['a']!r}` -> `{row['b']!r}`")
        for path in leaf.get("added") or []:
            lines.append(f"- `{path}`: added in `{id_b}`")
        for path in leaf.get("removed") or []:
            lines.append(f"- `{path}`: removed in `{id_b}`")
    else:
        lines.append("_No leaf differences._")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_a", nargs="?")
    parser.add_argument("run_b", nargs="?")
    parser.add_argument("--project", default=".", help="project root when comparing two receipts")
    parser.add_argument("--receipts", nargs=2, metavar=("RECEIPT_A", "RECEIPT_B"), help="compare two execution receipts in one project")
    parser.add_argument("--compare", action="store_true", help="also verify each side's checkpoints")
    parser.add_argument("--md", action="store_true", help="format output as Markdown")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.receipts:
        if args.run_a or args.run_b:
            parser.error("--receipts cannot be combined with positional run_a/run_b directories")
        document = diff_receipts(args.project, args.receipts[0], args.receipts[1])
        if args.json:
            print(json.dumps(document, ensure_ascii=False))
        elif args.md:
            print(format_receipt_diff_markdown(document))
        else:
            print(format_receipt_diff_text(document))
        return 0 if document["ok"] else 1
    if not args.run_a or not args.run_b:
        parser.error("provide run_a and run_b, or --receipts RECEIPT_A RECEIPT_B")
    if args.compare:
        document, code = compare_runs(args.run_a, args.run_b)
    else:
        document = diff_runs(args.run_a, args.run_b)
        code = 0 if document["ok"] else 1
    print(json.dumps(document, ensure_ascii=False) if args.json else human_summary(document))
    return code


if __name__ == "__main__":
    raise SystemExit(main())