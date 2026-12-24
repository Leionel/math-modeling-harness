"""Small runtime boundary for WP2 consumers.

The v2 control document is intentionally boring: it contains only the preset,
profile reference and root references.  This module is the single read edge
used by WP2 scripts.  Legacy documents are normalized once through the WP1
adapter; callers never need to grow another v1/v2 branch.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from _common import load_structured, resolve_path, sha256_file
from profiles.normalization import NormalizationError, normalize_manifest, resolve_profile

V2 = "2.0"


class RuntimeStateError(ValueError):
    """The runtime boundary cannot establish a canonical v2 fact."""


class _RuntimeReadCache:
    """Per-RuntimeState lazy read cache for control files, DAG indices, and digests."""

    __slots__ = (
        "structured_files",
        "structured_errors",
        "dag_indexed",
        "dag_nodes",
        "dag_by_role",
        "dag_projection",
        "receipt_projection",
        "sha256_by_path",
        "resolved_paths",
    )

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.structured_files: dict[Path, Any] = {}
        self.structured_errors: dict[Path, BaseException] = {}
        self.dag_indexed: bool = False
        self.dag_nodes: list[dict[str, Any]] = []
        self.dag_by_role: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        self.dag_projection: tuple[dict[str, Any], list[str], list[dict[str, Any]]] | None = None
        self.receipt_projection: tuple[dict[str, Any] | None, dict[str, dict[str, Any]], list[str]] | None = None
        self.sha256_by_path: dict[Path, str] = {}
        self.resolved_paths: dict[str, Path] = {}


def _as_path(raw: Any, root: Path, owner: str) -> Path:
    if isinstance(raw, Mapping):
        raw = raw.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise RuntimeStateError(f"{owner}.path must be a non-empty path")
    return resolve_path(raw, root).resolve()


@dataclass(frozen=True)
class RuntimeState:
    """Normalized control state and dereferenced canonical profile."""

    root: Path
    manifest_path: Path
    manifest: dict[str, Any]
    profile: dict[str, Any]
    profile_path: Path
    capabilities: Any
    legacy: bool = False
    _cache: _RuntimeReadCache = field(default_factory=_RuntimeReadCache, init=False, repr=False, compare=False)

    def clear_cache(self) -> None:
        """Invalidate all lazily cached control-file reads, projections, and digests."""

        self._cache.clear()

    def resolve_cached(self, raw: str) -> Path:
        """Resolve a project-relative or absolute path string once per RuntimeState."""

        cached = self._cache.resolved_paths.get(raw)
        if cached is not None:
            return cached
        resolved = resolve_path(raw, self.root).resolve()
        self._cache.resolved_paths[raw] = resolved
        return resolved

    def _load_structured_raw(self, path: Path) -> Any:
        cached_error = self._cache.structured_errors.get(path)
        if cached_error is not None:
            raise cached_error
        if path in self._cache.structured_files:
            return self._cache.structured_files[path]
        resolved = path.resolve()
        if resolved != path:
            cached_error = self._cache.structured_errors.get(resolved)
            if cached_error is not None:
                raise cached_error
            if resolved in self._cache.structured_files:
                return self._cache.structured_files[resolved]
        try:
            value = load_structured(resolved)
        except (OSError, ValueError, TypeError) as exc:
            self._cache.structured_errors[resolved] = exc
            raise
        self._cache.structured_files[resolved] = value
        return value

    def load_structured_cached(self, path: Path) -> Any:
        """Load and cache a structured file by resolved path, returning a shallow copy."""

        value = self._load_structured_raw(path)
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        return value

    def sha256_cached(self, path: Path) -> str:
        """Compute and cache a file's SHA-256 hex digest by resolved path."""

        cached = self._cache.sha256_by_path.get(path)
        if cached is not None:
            return cached
        resolved = path.resolve()
        if resolved != path:
            cached = self._cache.sha256_by_path.get(resolved)
            if cached is not None:
                return cached
        digest = sha256_file(resolved)
        self._cache.sha256_by_path[resolved] = digest
        return digest

    def _ensure_dag_index(self) -> tuple[list[dict[str, Any]], dict[str, list[tuple[int, dict[str, Any]]]]]:
        if self._cache.dag_indexed:
            return self._cache.dag_nodes, self._cache.dag_by_role
        self._cache.dag_indexed = True
        dag_path = self.root_path("artifact_dag")
        if dag_path is None or not dag_path.is_file():
            return self._cache.dag_nodes, self._cache.dag_by_role
        try:
            dag = self._load_structured_raw(dag_path)
        except (OSError, ValueError, TypeError):
            return self._cache.dag_nodes, self._cache.dag_by_role
        raw_nodes = dag.get("nodes", []) if isinstance(dag, dict) else []
        if not isinstance(raw_nodes, list):
            return self._cache.dag_nodes, self._cache.dag_by_role
        nodes = [node for node in raw_nodes if isinstance(node, dict) and isinstance(node.get("path"), str)]
        by_role: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        for idx, node in enumerate(nodes):
            role = node.get("role")
            if isinstance(role, str):
                by_role.setdefault(role, []).append((idx, node))
        self._cache.dag_nodes = nodes
        self._cache.dag_by_role = by_role
        return nodes, by_role

    def dag_nodes(self) -> list[dict[str, Any]]:
        """Return shallow copies of all valid canonical artifact DAG nodes."""

        nodes, _ = self._ensure_dag_index()
        return [dict(node) for node in nodes]

    def dag_nodes_for_roles(self, roles: Iterable[str]) -> list[dict[str, Any]]:
        """Return shallow copies of DAG nodes matching any role in ``roles``, in DAG order."""

        _, by_role = self._ensure_dag_index()
        unique_roles = tuple(dict.fromkeys(roles))
        if not unique_roles:
            return []
        if len(unique_roles) == 1:
            return [dict(node) for _, node in by_role.get(unique_roles[0], ())]
        matched: list[tuple[int, dict[str, Any]]] = []
        for role in unique_roles:
            matched.extend(by_role.get(role, ()))
        if len(matched) > 1:
            matched.sort(key=lambda item: item[0])
        return [dict(node) for _, node in matched]

    def project_dag_cached(self, dag: Mapping[str, Any]) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
        """Project the canonical artifact DAG once per RuntimeState and return shallow copies."""

        if self._cache.dag_projection is None:
            from artifact_dag_projector import project_artifact_dag

            self._cache.dag_projection = project_artifact_dag(
                dag,
                project_root=self.root,
                hash_fn=self.sha256_cached,
            )
        projection, errors, events = self._cache.dag_projection
        projection_copy = dict(projection)
        if isinstance(projection_copy.get("nodes"), list):
            projection_copy["nodes"] = [
                dict(node) if isinstance(node, dict) else node
                for node in projection_copy["nodes"]
            ]
        return projection_copy, list(errors), [dict(event) for event in events]

    def cached_receipt_projection(
        self,
    ) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]], list[str]] | None:
        """Return shallow copies of the cached v2 receipt projection if already computed."""

        cached = self._cache.receipt_projection
        if cached is None:
            return None
        index, receipts, errors = cached
        return (
            dict(index) if isinstance(index, dict) else None,
            {key: dict(value) for key, value in receipts.items()},
            list(errors),
        )

    def store_receipt_projection(
        self,
        index: dict[str, Any] | None,
        receipts: dict[str, dict[str, Any]],
        errors: list[str],
    ) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]], list[str]]:
        """Cache a v2 receipt projection and return shallow copies to the caller."""

        self._cache.receipt_projection = (
            dict(index) if isinstance(index, dict) else None,
            {key: dict(value) for key, value in receipts.items()},
            list(errors),
        )
        return self.cached_receipt_projection()  # type: ignore[return-value]

    def root_path(self, name: str, *, required: bool = False) -> Path | None:
        roots = self.manifest.get("roots", {})
        ref = roots.get(name) if isinstance(roots, Mapping) else None
        if ref is None:
            if required:
                raise RuntimeStateError(f"run_manifest.roots.{name} is required")
            return None
        path = _as_path(ref, self.root, f"run_manifest.roots.{name}")
        if required and not path.is_file():
            raise RuntimeStateError(f"run_manifest.roots.{name} does not exist: {path}")
        return path

    @property
    def preset(self) -> str:
        return str(self.manifest.get("preset", "research"))

    @property
    def run_id(self) -> str:
        return str(self.manifest.get("run_id", ""))


def _load_raw(path: Path) -> dict[str, Any]:
    value = load_structured(path)
    if not isinstance(value, Mapping):
        raise RuntimeStateError("run_manifest must be an object")
    return dict(value)


def load_runtime_state(
    manifest_path: str | Path,
    *,
    project_root: str | Path | None = None,
    allow_legacy: bool = True,
) -> RuntimeState:
    """Load a normalized v2 state and dereference its standalone profile.

    For v1, ``normalize_manifest`` is the only compatibility edge.  The v1
    embedded profile is not returned as a v2 source of truth; callers that need
    full historical v1 semantics should remain in their legacy checker path.
    """

    path = Path(manifest_path).resolve()
    root = Path(project_root).resolve() if project_root is not None else path.parent
    raw = _load_raw(path)
    legacy = raw.get("schema_version") != V2
    if legacy and not allow_legacy:
        raise RuntimeStateError("v1 run_manifest is only accepted by the WP1 adapter")
    if legacy:
        try:
            # Supplying legacy projections here is harmless and keeps the
            # adapter's conflict reporting intact when a caller needs it.
            normalized = normalize_manifest(raw, project_root=root)
        except (NormalizationError, ValueError, TypeError) as exc:
            raise RuntimeStateError(str(exc)) from exc
    else:
        try:
            normalized = normalize_manifest(raw, project_root=root)
        except (NormalizationError, ValueError, TypeError) as exc:
            raise RuntimeStateError(str(exc)) from exc

    if normalized.get("schema_version") != V2:
        raise RuntimeStateError("runtime normalization did not produce a v2 manifest")
    profile_ref = normalized.get("competition_profile_ref")
    profile_path = _as_path(profile_ref, root, "run_manifest.competition_profile_ref")
    if not profile_path.is_file():
        raise RuntimeStateError(f"standalone competition profile does not exist: {profile_path}")
    profile_value = load_structured(profile_path)
    if not isinstance(profile_value, Mapping):
        raise RuntimeStateError("standalone competition profile must be an object")
    profile = copy.deepcopy(dict(profile_value))
    if profile.get("schema_version") != V2:
        raise RuntimeStateError("competition_profile_ref must resolve to a v2 profile")
    expected_id = profile_ref.get("profile_id") if isinstance(profile_ref, Mapping) else None
    if profile.get("profile_id") != expected_id:
        raise RuntimeStateError(
            "competition_profile_ref.profile_id conflicts with standalone competition profile.profile_id"
        )
    overrides = normalized.get("profile_overrides", {})
    if not isinstance(overrides, Mapping):
        raise RuntimeStateError("run_manifest.profile_overrides must be an object")
    try:
        capabilities = resolve_profile(str(normalized.get("preset", "")), overrides)
    except (ValueError, TypeError) as exc:
        raise RuntimeStateError(str(exc)) from exc
    return RuntimeState(
        root=root,
        manifest_path=path,
        manifest=copy.deepcopy(dict(normalized)),
        profile=profile,
        profile_path=profile_path,
        capabilities=capabilities,
        legacy=legacy,
    )


def load_json(path: str | Path, *, root: str | Path | None = None) -> Any:
    """Load one project-relative structured file through the same boundary."""

    base = Path(root).resolve() if root is not None else Path.cwd().resolve()
    return load_structured(resolve_path(str(path), base).resolve())


def resolve_profile_ref(state: RuntimeState, ref: Any, owner: str = "profile reference") -> Path:
    """Resolve a path-only v2 ref; artifact IDs remain identifiers, not paths."""

    return _as_path(ref, state.root, owner)


__all__ = ["V2", "RuntimeState", "RuntimeStateError", "load_runtime_state", "load_json", "resolve_profile_ref"]
