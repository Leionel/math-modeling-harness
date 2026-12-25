"""Shared stdlib helpers for LaTeX template setup, import, and safe builds."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

from _common import rel_path, resolve_path, sha256_file


SOURCE_EXTENSIONS: set[str] = {
    ".tex", ".bib", ".cls", ".sty", ".bst", ".bbx", ".cbx", ".lbx", ".cfg", ".def", ".fd",
    ".png", ".jpg", ".jpeg", ".pdf", ".eps", ".svg", ".tikz", ".pgf", ".pgfplots",
    ".ttf", ".otf", ".ttc", ".otc", ".woff", ".woff2",
    ".csv", ".tsv", ".dat", ".txt", ".json", ".yaml", ".yml", ".xml",
    ".py", ".m", ".r", ".jl", ".c", ".cc", ".cpp", ".h", ".hpp", ".java", ".lua",
}

_LATEX_ESCAPES: dict[str, str] = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def latex_escape(value: str) -> str:
    return "".join(_LATEX_ESCAPES.get(character, character) for character in value)


def write_new(path: Path, text: str, *, force: bool) -> None:
    if path.exists() and not force:
        raise FileExistsError(f"refusing to overwrite existing file: {path}; pass --force")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def copy_new(source: Path, target: Path, *, force: bool) -> None:
    if target.exists() and not force:
        raise FileExistsError(f"refusing to overwrite existing file: {target}; pass --force")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def ensure_safe_path(path: Path, root: Path, *, label: str = "root") -> Path:
    relative = path.relative_to(root)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"path escapes {label}: {path}")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"symlink is not allowed in {label}: {relative.as_posix()}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"path escapes {label}: {relative.as_posix()}")
    return relative


def iter_safe_entries(
    root: Path,
    *,
    ignored_dirs: frozenset[str] = frozenset({".git"}),
    label: str = "root",
) -> list[tuple[Path, Path]]:
    entries: list[tuple[Path, Path]] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        for entry in sorted(directory.iterdir()):
            relative = ensure_safe_path(entry, root, label=label)
            if entry.is_dir():
                if entry.name in ignored_dirs:
                    continue
                entries.append((entry, relative))
                stack.append(entry)
            else:
                entries.append((entry, relative))
    entries.sort(key=lambda item: item[0])
    return entries


def tree_hash(
    root: Path,
    *,
    include: Callable[[Path, Path], bool] | None = None,
    ignored_dirs: frozenset[str] = frozenset({".git"}),
    label: str = "root",
) -> str:
    digest = hashlib.sha256()
    for path, relative in iter_safe_entries(root, ignored_dirs=ignored_dirs, label=label):
        if not path.is_file():
            continue
        if include is not None and not include(path, relative):
            continue
        encoded = relative.as_posix().encode("utf-8")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
        digest.update(bytes.fromhex(sha256_file(path)))
    return digest.hexdigest()


def init_vendor_project(
    *,
    project_root: str | Path,
    destination: str | Path,
    vendor_root: str | Path,
    skeleton_root: Path,
    vendor_name: str,
    class_filename: str,
    pinned_commit: str,
    problem: str,
    files: Mapping[str, str],
    force: bool = False,
    dtx_filename: str | None = None,
) -> int:
    root = Path(project_root).resolve()
    dest_dir = resolve_path(str(destination), root).resolve()
    vendor_dir = resolve_path(str(vendor_root), root).resolve()
    errors: list[str] = []

    try:
        dest_dir.relative_to(root)
    except ValueError:
        errors.append("destination must stay inside project_root")

    cls_file = vendor_dir / class_filename
    if not cls_file.is_file() and dtx_filename:
        dtx_file = vendor_dir / dtx_filename
        if dtx_file.is_file():
            subprocess.run(
                ["xetex", dtx_filename],
                cwd=vendor_dir,
                capture_output=True,
                text=True,
                check=False,
            )

    if not cls_file.is_file():
        errors.append(f"vendor {vendor_name} class is unavailable; run vendor/clone_templates.ps1 first")
    else:
        result = subprocess.run(
            ["git", "-C", str(vendor_dir), "rev-parse", "HEAD"],
            text=True,
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        if result.returncode != 0 or result.stdout.strip() != pinned_commit:
            errors.append(
                f"vendor {vendor_name} must be pinned to {pinned_commit}; got {result.stdout.strip() or 'unverified'}"
            )

    if problem.strip().upper() not in set("ABCDEF"):
        errors.append("problem must be one letter A-F")

    if errors:
        print(json.dumps({"ok": False, "errors": errors}, ensure_ascii=False, indent=2))
        return 1

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in ("main.tex", "template_contract.json"):
            copy_new(skeleton_root / name, dest_dir / name, force=force)
        copy_new(cls_file, dest_dir / class_filename, force=force)
        for relative_path, content in files.items():
            write_new(dest_dir / relative_path, content, force=force)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "errors": [str(exc)]}, ensure_ascii=False, indent=2))
        return 1

    print(json.dumps({
        "ok": True,
        "destination": rel_path(dest_dir, root),
        "entrypoint": rel_path(dest_dir / "main.tex", root),
        "template_contract": rel_path(dest_dir / "template_contract.json", root),
        "source_commit": pinned_commit,
    }, ensure_ascii=False, indent=2))
    return 0
