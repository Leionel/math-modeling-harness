"""Deterministic fingerprint for the Harness rule surface.

The ruleset is a read-only view of the files an upstream agent needs in order
to understand the Harness contract.  It intentionally does not include
project state, generated views, precedent material, or method cards.  A
fingerprint is therefore a cache hint for rule understanding, not a Gate,
artifact, or replacement for contract freshness checks.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import unicodedata
from pathlib import Path
from typing import Any

RULESET_VERSION = "1"

# Keep this list explicit.  Schemas and competition seeds describe executable
# contracts; these references describe the policy, validation, research,
# review, visualization, and authoring boundaries.  Cards and precedent
# material are loaded progressively and do not silently become this cache key.
CORE_REFERENCE_ROOTS = (
    "references/contracts",
    "references/research",
    "references/review",
    "references/safety",
    "references/submission",
    "references/validation",
    "references/visualization",
    "references/workflow",
    "references/writing",
)
CORE_REFERENCE_FILES = ("references/router.md",)

# These names are documented in the scope so callers can explain why changing
# a quarantined/local/generated file does not invalidate an upstream ruleset
# understanding.  The allow-list above already keeps them out of the scan.
EXCLUDED_SCOPE = (
    "references/precedents",
    "references/cards",
    "references/local-sources",
    "generated views",
    "run artifacts",
)

def _normalise_path(path: Path, root: Path) -> str:
    """Return a checkout-independent, slash-separated relative path."""

    relative = path.relative_to(root).as_posix()
    return unicodedata.normalize("NFC", relative)


def _normalise_text(raw: bytes) -> str:
    """Decode UTF-8 text and make line endings/BOM independent of checkout."""

    text = raw.decode("utf-8-sig")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _normalise_file_bytes(path: Path) -> bytes:
    """Normalize UTF-8 BOM and line endings without hiding source edits."""

    return _normalise_text(path.read_bytes()).encode("utf-8")


def _scan_directory(
    directory: Path,
    relative_prefix: str,
    entries: dict[str, tuple[Path, os.stat_result]],
) -> None:
    with os.scandir(directory) as it:
        for entry in it:
            relative = f"{relative_prefix}/{entry.name}" if relative_prefix else entry.name
            if entry.is_dir(follow_symlinks=False):
                _scan_directory(Path(entry.path), relative, entries)
            elif entry.is_file(follow_symlinks=True):
                norm_path = unicodedata.normalize("NFC", relative)
                entries[norm_path] = (Path(entry.path), entry.stat(follow_symlinks=True))


def _collect_ruleset_entries(base: Path) -> list[tuple[str, Path, os.stat_result]]:
    """Collect sorted (normalized_path, path, stat_result) tuples for all ruleset files."""

    entries: dict[str, tuple[Path, os.stat_result]] = {}
    roots = (
        "SKILL.md",
        "schemas",
        "competition_profiles",
        *CORE_REFERENCE_FILES,
        *CORE_REFERENCE_ROOTS,
    )
    for relative_root in roots:
        target = base / relative_root
        try:
            st = target.stat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            norm_path = unicodedata.normalize("NFC", relative_root)
            entries[norm_path] = (target, st)
        elif stat.S_ISDIR(st.st_mode):
            _scan_directory(target, relative_root, entries)

    # A file should never be counted twice if a future root overlaps.  Sort on
    # normalized relative paths, not platform-specific absolute paths.
    return [(name, entries[name][0], entries[name][1]) for name in sorted(entries)]


def ruleset_paths(root: str | Path) -> list[Path]:
    """Return the sorted source paths that participate in the ruleset."""

    base = Path(root).resolve()
    return [path for _, path, _ in _collect_ruleset_entries(base)]


def _scope(root: Path, file_count: int) -> dict[str, Any]:
    matched_roots = ["SKILL.md", "schemas", "competition_profiles", *CORE_REFERENCE_FILES, *CORE_REFERENCE_ROOTS]
    return {
        "version": RULESET_VERSION,
        "matched_roots": matched_roots,
        "file_count": file_count,
        "excluded": list(EXCLUDED_SCOPE),
    }


_StatSignature = tuple[tuple[str, int, int, int, int], ...]
_FINGERPRINT_CACHE_LOCK = threading.Lock()
_FINGERPRINT_CACHE: dict[tuple[Path, str], tuple[_StatSignature, dict[str, Any]]] = {}


def _stat_signature(entries: list[tuple[str, Path, os.stat_result]]) -> _StatSignature:
    """Return a deterministic stat signature for all ruleset files."""

    return tuple(
        (norm_path, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
        for norm_path, _, st in entries
    )


def _copy_fingerprint(result: dict[str, Any]) -> dict[str, Any]:
    """Return a defensive copy of a cached ruleset fingerprint payload."""

    scope = result["ruleset_scope"]
    return {
        "ruleset_id": result["ruleset_id"],
        "ruleset_scope": {
            "version": scope["version"],
            "matched_roots": list(scope["matched_roots"]),
            "file_count": scope["file_count"],
            "excluded": list(scope["excluded"]),
        },
        "ruleset_files": list(result["ruleset_files"]),
    }


def ruleset_fingerprint(root: str | Path) -> dict[str, Any]:
    """Compute a stable ruleset ID and its human/agent-readable scope.

    The top-level ``ruleset_id`` is a SHA-256 digest of the ruleset version,
    normalized relative paths, and normalized file bytes.  No timestamps,
    absolute paths, generated files, or self-referential metadata are used.
    """

    base = Path(root).resolve()
    scanned = _collect_ruleset_entries(base)
    signature = _stat_signature(scanned)
    cache_key = (base, RULESET_VERSION)
    with _FINGERPRINT_CACHE_LOCK:
        cached = _FINGERPRINT_CACHE.get(cache_key)
        if cached is not None and cached[0] == signature:
            return _copy_fingerprint(cached[1])

    entries: list[dict[str, Any]] = []
    for norm_path, path, _ in scanned:
        normalized = _normalise_file_bytes(path)
        entries.append({
            "path": norm_path,
            "sha256": hashlib.sha256(normalized).hexdigest(),
            "bytes": len(normalized),
        })
    payload = {"version": RULESET_VERSION, "files": entries}
    digest = hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
    scope = _scope(base, len(scanned))
    result = {
        "ruleset_id": digest,
        "ruleset_scope": scope,
        "ruleset_files": [entry["path"] for entry in entries],
    }
    with _FINGERPRINT_CACHE_LOCK:
        _FINGERPRINT_CACHE[cache_key] = (signature, result)
    return _copy_fingerprint(result)


__all__ = [
    "CORE_REFERENCE_FILES",
    "CORE_REFERENCE_ROOTS",
    "EXCLUDED_SCOPE",
    "RULESET_VERSION",
    "ruleset_fingerprint",
    "ruleset_paths",
]
