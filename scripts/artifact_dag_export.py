"""Read-only artifact DAG projection, graph traversal, and export formatters.

Reads the canonical v2 artifact DAG through ``artifact_dag_projector``, computes
upstream/downstream closures and topological layers, and formats the graph as
ASCII, Mermaid, Markdown, Graphviz DOT, or JSON.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from _common import load_structured, rel_path, require_within, resolve_path
from artifact_dag_projector import project_artifact_dag
from project_layout import StateLayoutError, resolve_control_path


def build_dependents_map(node_by_id: Mapping[str, Mapping[str, Any]]) -> dict[str, set[str]]:
    """Build a reverse-dependency adjacency map: artifact_id -> direct dependent ids."""

    dependents: dict[str, set[str]] = {}
    for node_id, node in node_by_id.items():
        raw_deps = node.get("dependencies", [])
        if not isinstance(raw_deps, list):
            continue
        for dependency in raw_deps:
            if isinstance(dependency, Mapping) and isinstance(dependency.get("artifact_id"), str):
                dep_id = str(dependency["artifact_id"])
                dependents.setdefault(dep_id, set()).add(node_id)
    return dependents


def downstream_closure(roots: set[str], dependents: Mapping[str, set[str]]) -> set[str]:
    """Return all nodes reachable downstream from ``roots`` (including ``roots``)."""

    affected = set(roots)
    stack = list(roots)
    while stack:
        node_id = stack.pop()
        for child in dependents.get(node_id, set()):
            if child not in affected:
                affected.add(child)
                stack.append(child)
    return affected


def upstream_closure(roots: set[str], node_by_id: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Return all nodes reachable upstream from ``roots`` (including ``roots``)."""

    visited = set(roots)
    stack = list(roots)
    while stack:
        node_id = stack.pop()
        node = node_by_id.get(node_id)
        if not isinstance(node, Mapping):
            continue
        raw_deps = node.get("dependencies", [])
        if not isinstance(raw_deps, list):
            continue
        for dependency in raw_deps:
            if isinstance(dependency, Mapping) and isinstance(dependency.get("artifact_id"), str):
                dep_id = str(dependency["artifact_id"])
                if dep_id in node_by_id and dep_id not in visited:
                    visited.add(dep_id)
                    stack.append(dep_id)
    return visited


def topological_layers(
    node_ids: set[str],
    node_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[list[list[str]], list[str]]:
    """Partition ``node_ids`` into topological layers and return any cycle remainders."""

    dependencies = {
        node_id: {
            str(dep.get("artifact_id"))
            for dep in (node_by_id.get(node_id, {}).get("dependencies") or [])
            if isinstance(dep, Mapping) and str(dep.get("artifact_id")) in node_ids
        }
        for node_id in node_ids
    }
    layers: list[list[str]] = []
    remaining = {node_id: set(deps) for node_id, deps in dependencies.items()}
    while remaining:
        ready = sorted(node_id for node_id, deps in remaining.items() if not deps)
        if not ready:
            break
        layers.append(ready)
        for node_id in ready:
            remaining.pop(node_id)
        ready_set = set(ready)
        for deps in remaining.values():
            deps.difference_update(ready_set)
    cycle_nodes = sorted(remaining)
    if cycle_nodes:
        layers.append(cycle_nodes)
    return layers, cycle_nodes


def topological_order(
    affected: set[str],
    node_by_id: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Return ``affected`` in deterministic topological order (cycle remainders appended)."""

    dependencies = {
        node_id: {
            str(dep.get("artifact_id"))
            for dep in (node_by_id.get(node_id, {}).get("dependencies") or [])
            if isinstance(dep, Mapping) and str(dep.get("artifact_id")) in affected
        }
        for node_id in affected
    }
    ordered: list[str] = []
    ready = sorted(node_id for node_id, deps in dependencies.items() if not deps)
    remaining = {node_id: set(deps) for node_id, deps in dependencies.items() if deps}
    while ready:
        node_id = ready.pop(0)
        ordered.append(node_id)
        for _dependent, deps in sorted(remaining.items()):
            deps.discard(node_id)
        newly_ready = sorted(node_id for node_id, deps in remaining.items() if not deps)
        for node_id in newly_ready:
            remaining.pop(node_id)
        ready.extend(newly_ready)
    ordered.extend(sorted(remaining))
    return ordered


def _resolve_target(
    raw_target: str,
    node_by_id: Mapping[str, Mapping[str, Any]],
    root: Path,
) -> str | None:
    if raw_target in node_by_id:
        return raw_target
    target_path = resolve_path(raw_target, root).resolve()
    for node_id, node in node_by_id.items():
        node_raw = node.get("path")
        if isinstance(node_raw, str) and node_raw and resolve_path(node_raw, root).resolve() == target_path:
            return node_id
    return None


def export_artifact_dag(
    project_root: Path | str,
    *,
    dag: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """Project the canonical artifact DAG and return a structured graph export."""

    root = Path(project_root).resolve()
    errors: list[str] = []
    warnings: list[str] = []
    if dag is not None:
        dag_path = require_within(resolve_path(dag, root), root, label="--dag")
    else:
        try:
            dag_path = resolve_control_path(root, "artifact_dag.json")
        except StateLayoutError as exc:
            return {
                "ok": False,
                "schema_version": "1.0",
                "run_id": None,
                "dag": None,
                "target": target,
                "nodes": [],
                "edges": [],
                "layers": [],
                "upstream_ids": [],
                "downstream_ids": [],
                "cycle_nodes": [],
                "errors": [str(exc)],
                "warnings": [],
            }
    if not dag_path.is_file():
        return {
            "ok": False,
            "schema_version": "1.0",
            "run_id": None,
            "dag": rel_path(dag_path, root),
            "target": target,
            "nodes": [],
            "edges": [],
            "layers": [],
            "upstream_ids": [],
            "downstream_ids": [],
            "cycle_nodes": [],
            "errors": [f"artifact DAG does not exist: {rel_path(dag_path, root)}"],
            "warnings": [],
        }

    document = load_structured(dag_path)
    if not isinstance(document, dict):
        return {
            "ok": False,
            "schema_version": "1.0",
            "run_id": None,
            "dag": rel_path(dag_path, root),
            "target": target,
            "nodes": [],
            "edges": [],
            "layers": [],
            "upstream_ids": [],
            "downstream_ids": [],
            "cycle_nodes": [],
            "errors": ["artifact DAG must be a JSON object"],
            "warnings": [],
        }

    projection, projection_errors, events = project_artifact_dag(document, project_root=root)
    errors.extend(projection_errors)
    drifted = {str(event.get("artifact_id")): str(event.get("reason")) for event in events}

    raw_nodes = [row for row in projection.get("nodes", []) if isinstance(row, dict)]
    node_by_id: dict[str, dict[str, Any]] = {}
    for row in raw_nodes:
        artifact_id = row.get("artifact_id")
        if isinstance(artifact_id, str) and artifact_id:
            node_by_id[artifact_id] = row

    dependents_map = build_dependents_map(node_by_id)
    resolved_target: str | None = None
    upstream_ids: list[str] = []
    downstream_ids: list[str] = []

    if target is not None:
        resolved_target = _resolve_target(target, node_by_id, root)
        if resolved_target is None:
            errors.append(f"target artifact is not a node of the artifact DAG: {target}")
            selected_ids: set[str] = set()
        else:
            up = upstream_closure({resolved_target}, node_by_id) - {resolved_target}
            down = downstream_closure({resolved_target}, dependents_map) - {resolved_target}
            upstream_ids = sorted(up)
            downstream_ids = sorted(down)
            selected_ids = {resolved_target} | up | down
    else:
        selected_ids = set(node_by_id)

    if not node_by_id and not errors:
        warnings.append("artifact DAG is empty (no registered artifacts)")

    layers, cycle_nodes = topological_layers(selected_ids, node_by_id)
    if cycle_nodes and not any("cycle" in err.lower() for err in errors):
        errors.append(f"artifact DAG contains a cycle involving: {', '.join(cycle_nodes)}")

    ordered_ids = [node_id for layer in layers for node_id in layer]
    exported_nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    for node_id in ordered_ids:
        node = node_by_id[node_id]
        deps = sorted(
            {
                str(dep.get("artifact_id"))
                for dep in (node.get("dependencies") or [])
                if isinstance(dep, Mapping) and str(dep.get("artifact_id")) in selected_ids
            }
        )
        direct_dependents = sorted(dep_id for dep_id in dependents_map.get(node_id, set()) if dep_id in selected_ids)
        exported_nodes.append(
            {
                "artifact_id": node_id,
                "role": node.get("role"),
                "path": node.get("path"),
                "lifecycle": node.get("lifecycle"),
                "freshness": node.get("freshness"),
                "producer_id": node.get("producer_id"),
                "producer_receipt_id": node.get("producer_receipt_id"),
                "drift_reason": drifted.get(node_id),
                "dependencies": deps,
                "dependents": direct_dependents,
            }
        )
        for dep_id in deps:
            edges.append({"source": dep_id, "target": node_id})

    has_fatal_error = bool(cycle_nodes) or (target is not None and resolved_target is None)
    return {
        "ok": not has_fatal_error,
        "schema_version": "1.0",
        "run_id": document.get("run_id"),
        "dag": rel_path(dag_path, root),
        "target": resolved_target if resolved_target is not None else target,
        "nodes": exported_nodes,
        "edges": edges,
        "layers": layers,
        "upstream_ids": upstream_ids,
        "downstream_ids": downstream_ids,
        "cycle_nodes": cycle_nodes,
        "errors": errors,
        "warnings": warnings,
    }


def _mermaid_id(artifact_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", artifact_id)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"n_{cleaned}"
    return cleaned


def _escape_mermaid_label(text: str) -> str:
    return text.replace('"', "'").replace("\n", " ")


def _escape_dot(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def render_ascii(graph: Mapping[str, Any]) -> str:
    """Render an exported artifact DAG as a human-readable ASCII tree."""

    nodes = graph.get("nodes") or []
    cycle_nodes = graph.get("cycle_nodes") or []
    errors = graph.get("errors") or []
    target = graph.get("target")
    downstream = set(graph.get("downstream_ids") or [])

    lines: list[str] = []
    if cycle_nodes:
        lines.append(f"Cycle detected involving: {', '.join(cycle_nodes)}")
    if not nodes:
        if errors:
            lines.extend(f"Error: {err}" for err in errors)
        else:
            lines.append("Artifact DAG is empty (no registered artifacts).")
        return "\n".join(lines)

    by_id = {str(node["artifact_id"]): node for node in nodes}
    children_map: dict[str, list[str]] = {
        str(node["artifact_id"]): list(node.get("dependents") or [])
        for node in nodes
    }
    roots = [str(node["artifact_id"]) for node in nodes if not node.get("dependencies")]
    if not roots:
        roots = [str(nodes[0]["artifact_id"])]

    if target:
        lines.append(
            f"Target: {target} (upstream: {len(graph.get('upstream_ids') or [])}, "
            f"downstream: {len(downstream)})"
        )

    def _label(node_id: str) -> str:
        node = by_id[node_id]
        freshness = node.get("freshness") or "unknown"
        role = node.get("role") or ""
        tags: list[str] = [str(freshness)]
        if node_id == target:
            tags.append("target")
        elif node_id in downstream:
            tags.append("downstream")
        if node_id in cycle_nodes:
            tags.append("cycle")
        role_suffix = f" ({role})" if role else ""
        return f"{node_id}{role_suffix} [{', '.join(tags)}]"

    printed: set[str] = set()

    def _walk(node_id: str, prefix: str, is_last: bool, is_root: bool, trail: set[str]) -> None:
        connector = "" if is_root else ("└── " if is_last else "├── ")
        cycle_note = " (cycle)" if node_id in trail else ""
        lines.append(f"{prefix}{connector}{_label(node_id)}{cycle_note}")
        if node_id in trail:
            return
        printed.add(node_id)
        kids = [kid for kid in children_map.get(node_id, []) if kid in by_id]
        next_prefix = prefix + ("" if is_root else ("    " if is_last else "│   "))
        next_trail = trail | {node_id}
        for idx, kid in enumerate(kids):
            _walk(kid, next_prefix, idx == len(kids) - 1, False, next_trail)

    for idx, root_id in enumerate(roots):
        _walk(root_id, "", idx == len(roots) - 1, True, set())

    # Surface any disconnected cycle component not reached from roots.
    for node in nodes:
        nid = str(node["artifact_id"])
        if nid not in printed:
            _walk(nid, "", True, True, set())

    return "\n".join(lines)


def render_mermaid(graph: Mapping[str, Any]) -> str:
    """Render an exported artifact DAG as a Mermaid flowchart."""

    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    cycle_nodes = graph.get("cycle_nodes") or []
    target = graph.get("target")
    downstream = set(graph.get("downstream_ids") or [])

    lines = ["flowchart LR"]
    if cycle_nodes:
        lines.append(f"  %% Cycle detected: {', '.join(cycle_nodes)}")
    if not nodes:
        lines.append('  empty["Artifact DAG is empty"]')
        return "\n".join(lines)

    id_map: dict[str, str] = {}
    used: set[str] = set()
    for node in nodes:
        raw_id = str(node["artifact_id"])
        mid = _mermaid_id(raw_id)
        suffix = 1
        while mid in used:
            suffix += 1
            mid = f"{_mermaid_id(raw_id)}_{suffix}"
        used.add(mid)
        id_map[raw_id] = mid
        freshness = node.get("freshness") or "unknown"
        path = node.get("path") or ""
        label = _escape_mermaid_label(f"{raw_id}<br/>{path}<br/>[{freshness}]")
        lines.append(f'  {mid}["{label}"]')

    for edge in edges:
        src = id_map.get(str(edge["source"]))
        dst = id_map.get(str(edge["target"]))
        if src and dst:
            lines.append(f"  {src} --> {dst}")

    lines.append("  classDef current fill:#f0fdf4,stroke:#16a34a,color:#14532d;")
    lines.append("  classDef stale fill:#fef2f2,stroke:#dc2626,color:#7f1d1d;")
    lines.append("  classDef not_run fill:#f8fafc,stroke:#94a3b8,color:#334155;")
    lines.append("  classDef target stroke:#2563eb,stroke-width:3px;")
    lines.append("  classDef downstream stroke:#dc2626,stroke-width:2px;")

    for node in nodes:
        raw_id = str(node["artifact_id"])
        mid = id_map[raw_id]
        freshness = str(node.get("freshness") or "not_run")
        if freshness in {"current", "stale", "not_run"}:
            lines.append(f"  class {mid} {freshness};")
        if raw_id == target:
            lines.append(f"  class {mid} target;")
        elif raw_id in downstream:
            lines.append(f"  class {mid} downstream;")

    return "\n".join(lines)


def render_markdown(graph: Mapping[str, Any]) -> str:
    """Render an exported artifact DAG as Markdown with a fenced Mermaid block."""

    nodes = graph.get("nodes") or []
    cycle_nodes = graph.get("cycle_nodes") or []
    target = graph.get("target")
    downstream = graph.get("downstream_ids") or []
    upstream = graph.get("upstream_ids") or []

    lines = ["# Artifact DAG", ""]
    if graph.get("run_id"):
        lines.append(f"- Run: `{graph['run_id']}`")
    lines.append(f"- Nodes: {len(nodes)}")
    lines.append(f"- Edges: {len(graph.get('edges') or [])}")
    if target:
        lines.append(f"- Target: `{target}`")
        lines.append(f"- Upstream ancestors ({len(upstream)}): {', '.join(f'`{x}`' for x in upstream) or 'none'}")
        lines.append(f"- Downstream dependents ({len(downstream)}): {', '.join(f'`{x}`' for x in downstream) or 'none'}")
    if cycle_nodes:
        lines.append(f"- **Cycle detected**: {', '.join(f'`{x}`' for x in cycle_nodes)}")
    lines.extend(["", "```mermaid", render_mermaid(graph), "```"])
    return "\n".join(lines)


def render_dot(graph: Mapping[str, Any]) -> str:
    """Render an exported artifact DAG as Graphviz DOT."""

    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    cycle_nodes = graph.get("cycle_nodes") or []
    target = graph.get("target")
    downstream = set(graph.get("downstream_ids") or [])

    colors = {"current": "#16a34a", "stale": "#dc2626", "not_run": "#64748b"}
    lines = ["digraph artifact_dag {", "  rankdir=LR;", '  node [shape=box, style="rounded"];']
    if cycle_nodes:
        lines.append(f"  // Cycle detected: {', '.join(cycle_nodes)}")
    if not nodes:
        lines.append('  empty [label="Artifact DAG is empty"];')
        lines.append("}")
        return "\n".join(lines)

    for node in nodes:
        nid = str(node["artifact_id"])
        freshness = str(node.get("freshness") or "unknown")
        path = str(node.get("path") or "")
        color = colors.get(freshness, "#64748b")
        penwidth = "2.5" if nid == target else ("2" if nid in downstream else "1")
        if nid == target:
            color = "#2563eb"
        label = _escape_dot(f"{nid}\\n{path}\\n[{freshness}]")
        lines.append(f'  "{_escape_dot(nid)}" [label="{label}", color="{color}", penwidth={penwidth}];')

    for edge in edges:
        src = str(edge["source"])
        dst = str(edge["target"])
        edge_color = "#dc2626" if (src == target or src in downstream) and dst in downstream else "#64748b"
        lines.append(f'  "{_escape_dot(src)}" -> "{_escape_dot(dst)}" [color="{edge_color}"];')

    lines.append("}")
    return "\n".join(lines)


__all__ = [
    "build_dependents_map",
    "downstream_closure",
    "export_artifact_dag",
    "render_ascii",
    "render_dot",
    "render_markdown",
    "render_mermaid",
    "topological_layers",
    "topological_order",
    "upstream_closure",
]
