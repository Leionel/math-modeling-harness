"""Shared, read-only capability probes for both doctor entry points.

The evaluator reports facts about the current machine and repository.  It does
not install tools, alter a project, or decide a Gate.  ``harness doctor`` uses
the broad compatibility view while the legacy ``scripts/doctor.py`` can ask
for the historical strict command set.
"""

from __future__ import annotations

import importlib
from importlib import metadata
import shutil
import subprocess
import sys
import shlex
from pathlib import Path
from typing import Any, Mapping


STAGES = ("S0", "M1", "P1", "P2", "W1", "W2", "S1", "F1")
PYTHON_DEPENDENCIES = ("yaml", "jsonschema", "numpy", "pandas", "scipy", "matplotlib", "networkx")
PIP_PACKAGES: Mapping[str, str] = {
    "yaml": "PyYAML",
    "jsonschema": "jsonschema",
    "numpy": "numpy",
    "pandas": "pandas",
    "scipy": "scipy",
    "matplotlib": "matplotlib",
    "networkx": "networkx",
}
COMMANDS = ("git", "latexmk", "xelatex", "lualatex", "pdflatex", "pdfinfo", "pdffonts", "pdftoppm", "drawio")
LEGACY_STRICT_COMMANDS = ("git", "latexmk", "xelatex", "lualatex", "pdfinfo", "pdffonts", "pdftoppm")
COMMAND_ALIASES: Mapping[str, tuple[str, ...]] = {
    "drawio": ("drawio", "draw.io"),
}
STAGE_REQUIREMENTS: Mapping[str, tuple[str, ...]] = {
    "S0": ("git", "yaml", "jsonschema"),
    "M1": ("yaml", "jsonschema"),
    "P1": ("yaml", "jsonschema"),
    "P2": ("yaml", "jsonschema"),
    "W1": ("yaml", "jsonschema"),
    "W2": ("yaml", "jsonschema", "latexmk", "pdfinfo", "pdffonts", "pdftoppm"),
    "S1": ("yaml", "jsonschema", "pdfinfo", "pdffonts", "pdftoppm"),
    "F1": ("yaml", "jsonschema", "pdfinfo", "pdffonts", "pdftoppm"),
}
STAGE_ALTERNATIVES: Mapping[str, tuple[tuple[str, ...], ...]] = {
    "W2": (("xelatex", "lualatex", "pdflatex"),),
}
COMMAND_REQUIRED_STAGES: Mapping[str, tuple[str, ...]] = {
    "git": ("S0",),
    "latexmk": ("W2",),
    "xelatex": ("W2",),
    "lualatex": ("W2",),
    "pdflatex": ("W2",),
    "pdfinfo": ("W2", "S1", "F1"),
    "pdffonts": ("W2", "S1", "F1"),
    "pdftoppm": ("W2", "S1", "F1"),
    "drawio": (),
}
DEPENDENCY_REQUIRED_STAGES: Mapping[str, tuple[str, ...]] = {
    name: tuple(stage for stage in STAGES if name in STAGE_REQUIREMENTS[stage])
    for name in ("yaml", "jsonschema")
}
DEPENDENCY_REQUIRED_STAGES = {
    **DEPENDENCY_REQUIRED_STAGES,
    "numpy": (),
    "pandas": (),
    "scipy": (),
    "matplotlib": (),
    "networkx": (),
}
GUIDANCE: Mapping[str, str] = {
    "yaml": "Install the development dependencies before authoring contracts: python -m pip install -r requirements-dev.txt",
    "jsonschema": "Install the development dependencies before running contract checks: python -m pip install -r requirements-dev.txt",
    "git": "Install Git and make it available on PATH before the S0 safety snapshot.",
    "latexmk": "Install the competition-approved TeX distribution and expose latexmk on PATH before W2.",
    "xelatex": "Install XeLaTeX and expose xelatex on PATH before W2.",
    "lualatex": "Install LuaLaTeX and expose lualatex on PATH when the selected template needs it.",
    "pdflatex": "Install pdfLaTeX and expose pdflatex on PATH when the selected template needs it.",
    "pdfinfo": "Install Poppler and expose pdfinfo on PATH before W2/S1/F1.",
    "pdffonts": "Install Poppler and expose pdffonts on PATH before W2/S1/F1.",
    "pdftoppm": "Install Poppler and expose pdftoppm on PATH before W2/S1/F1.",
    "drawio": "Install Draw.io Desktop or expose its executable on PATH when the selected figure route requires it.",
}
OS_INSTALL_HINTS: Mapping[str, Mapping[str, str]] = {
    "darwin": {
        "git": "brew install git",
        "latexmk": "brew install --cask mactex",
        "xelatex": "brew install --cask mactex",
        "lualatex": "brew install --cask mactex",
        "pdflatex": "brew install --cask mactex",
        "pdfinfo": "brew install poppler",
        "pdffonts": "brew install poppler",
        "pdftoppm": "brew install poppler",
        "drawio": "brew install --cask drawio",
    },
    "win32": {
        "git": "winget install Git.Git",
        "latexmk": "winget install TeXLive.TeXLive",
        "xelatex": "winget install TeXLive.TeXLive",
        "lualatex": "winget install TeXLive.TeXLive",
        "pdflatex": "winget install TeXLive.TeXLive",
        "pdfinfo": "winget install oschwartz10612.Poppler",
        "pdffonts": "winget install oschwartz10612.Poppler",
        "pdftoppm": "winget install oschwartz10612.Poppler",
        "drawio": "winget install JGraph.Draw",
    },
    "linux": {
        "git": "sudo apt-get install git",
        "latexmk": "sudo apt-get install latexmk texlive-xetex texlive-latex-extra",
        "xelatex": "sudo apt-get install texlive-xetex",
        "lualatex": "sudo apt-get install texlive-luatex",
        "pdflatex": "sudo apt-get install texlive-latex-base",
        "pdfinfo": "sudo apt-get install poppler-utils",
        "pdffonts": "sudo apt-get install poppler-utils",
        "pdftoppm": "sudo apt-get install poppler-utils",
        "drawio": "Install Draw.io Desktop from https://github.com/jgraph/drawio-desktop/releases",
    },
}
_LABELS: Mapping[str, Mapping[str, str]] = {
    "zh": {
        "stage_prefix": "检查阶段",
        "stage_unspecified": "未指定（基础能力检查）",
        "not_a_gate": "；不是 Gate 判定",
        "error": "错误",
        "missing_for_stage": "当前阶段缺项",
        "none": "无",
        "no_stage_selected": "未选择阶段",
        "required": "必需",
        "optional": "后续/可选",
        "action": "处理",
        "tex_alternative": "按当前论文模板安装一种 TeX 引擎",
        "optional_summary": "后续/可选缺项: {count}；使用 --verbose 查看",
        "recheck": "复查",
    },
    "en": {
        "stage_prefix": "Stage",
        "stage_unspecified": "unspecified (base capability check)",
        "not_a_gate": "; not a Gate verdict",
        "error": "Error",
        "missing_for_stage": "Missing for stage",
        "none": "none",
        "no_stage_selected": "no stage selected",
        "required": "Required",
        "optional": "Later/Optional",
        "action": "Action",
        "tex_alternative": "Install one TeX engine for your paper template",
        "optional_summary": "Later/Optional missing: {count}; use --verbose to inspect",
        "recheck": "Recheck",
    },
}


def os_install_hint(name: str, platform: str | None = None) -> str | None:
    """Return an OS-specific install hint for a missing external command."""

    target = platform or sys.platform
    if target == "darwin":
        key = "darwin"
    elif target == "win32":
        key = "win32"
    else:
        key = "linux"
    return OS_INSTALL_HINTS[key].get(name)


def _format_command(argv: list[str]) -> str:
    if sys.platform == "win32":
        # PowerShell needs the invocation operator when the executable is quoted.
        return "& " + " ".join("'" + value.replace("'", "''") + "'" for value in argv)
    return shlex.join(argv)


def _version_line(value: str | None) -> str | None:
    if not value:
        return None
    return next((line.strip() for line in value.splitlines() if line.strip()), None)


def probe_command(name: str) -> dict[str, Any]:
    """Probe one executable without invoking a shell or changing state."""

    aliases = COMMAND_ALIASES.get(name, (name,))
    path: str | None = None
    for alias in aliases:
        path = shutil.which(alias)
        if path:
            break
    result: dict[str, Any] = {
        "name": name,
        "kind": "command",
        "status": "missing" if path is None else "available",
        "source": "PATH",
        "version": None,
        "path": path,
        "required_for_stages": list(COMMAND_REQUIRED_STAGES.get(name, ())),
        "guidance": GUIDANCE.get(name, ""),
    }
    if path is None:
        return result
    # Draw.io Desktop may open a GUI for a version probe. Doctor only records
    # discovery; the selected figure route uses the black-box export check.
    if name == "drawio":
        return result
    for flag in ("--version", "-version"):
        try:
            completed = subprocess.run(
                [path, flag], text=True, capture_output=True, encoding="utf-8",
                errors="replace", check=False, timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if completed.returncode == 0:
            result["version"] = _version_line(completed.stdout or completed.stderr)
            break
    if result["version"] is None:
        result["guidance"] = f"{name} is on PATH but did not return a version; verify it can run non-interactively."
    return result


def probe_dependency(name: str) -> dict[str, Any]:
    """Probe one Python import and expose its path/version for diagnostics."""

    result: dict[str, Any] = {
        "name": name,
        "kind": "python_dependency",
        "status": "missing",
        "source": "python import",
        "version": None,
        "path": None,
        "required_for_stages": list(DEPENDENCY_REQUIRED_STAGES.get(name, ())),
        "guidance": GUIDANCE.get(name, "Install the dependency used by the selected stage."),
    }
    try:
        module = importlib.import_module(name)
    except (ImportError, ModuleNotFoundError) as exc:
        result["error"] = str(exc)
        return result
    result["status"] = "available"
    try:
        result["version"] = metadata.version(name)
    except metadata.PackageNotFoundError:
        result["version"] = getattr(module, "__version__", None)
    module_path = getattr(module, "__file__", None)
    result["path"] = str(module_path) if module_path else None
    return result


def _python_capability() -> dict[str, Any]:
    return {
        "name": "python",
        "kind": "runtime",
        "status": "available",
        "source": "sys.executable",
        "version": sys.version.split()[0],
        "path": sys.executable,
        "required_for_stages": list(STAGES),
        "guidance": "",
    }


def _repository_report(repo_root: Path) -> tuple[list[str], list[str], dict[str, Any]]:
    errors: list[str] = []
    schemas: list[str] = []
    schema_dir = repo_root / "schemas"
    for path in sorted(schema_dir.glob("*.schema.json")):
        try:
            import json

            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, Mapping):
                raise ValueError("schema root is not an object")
            schemas.append(path.name)
        except (OSError, ValueError, TypeError):
            errors.append(f"schema parse failed: {path.name}")
    if not schemas:
        errors.append("no schemas found")
    critical = [
        "scripts/harness.py", "scripts/harness_status.py", "scripts/run_and_record.py",
        "scripts/qa/check_gates.py", "scripts/qa/run_deterministic_qa.py",
    ]
    missing = [item for item in critical if not (repo_root / item).is_file()]
    errors.extend(f"critical file missing: {item}" for item in missing)
    return errors, schemas, {"checked": critical, "missing": missing}


def _normalize_stage(stage: str | None) -> str | None:
    if stage is None:
        return None
    normalized = str(stage).upper()
    if normalized not in STAGES:
        raise ValueError(f"stage must be one of {', '.join(STAGES)}")
    return normalized


def evaluate_capabilities(
    root: Path,
    *,
    stage: str | None = None,
    repo_root: Path | None = None,
    strict_commands: bool = False,
) -> dict[str, Any]:
    """Return one normalized capability report for a project and stage."""

    project_root = root.resolve()
    repository_root = (repo_root or Path(__file__).resolve().parents[1]).resolve()
    selected_stage = _normalize_stage(stage)
    dependency_rows = [probe_dependency(name) for name in PYTHON_DEPENDENCIES]
    command_rows = [probe_command(name) for name in COMMANDS]
    capabilities = [_python_capability(), *dependency_rows, *command_rows]
    by_name = {str(row["name"]): row for row in capabilities}
    errors, schemas, critical_files = _repository_report(repository_root)
    warnings: list[str] = []
    for row in dependency_rows:
        if row["status"] != "available":
            message = f"Python dependency unavailable: {row['name']}"
            (errors if row["name"] in {"yaml", "jsonschema"} else warnings).append(message)
    stage_views: dict[str, dict[str, Any]] = {}
    for name in STAGES:
        missing = [
            requirement for requirement in STAGE_REQUIREMENTS[name]
            if by_name.get(requirement, {}).get("status") != "available"
        ]
        missing_alternatives = [
            list(group) for group in STAGE_ALTERNATIVES.get(name, ())
            if not any(by_name.get(candidate, {}).get("status") == "available" for candidate in group)
        ]
        missing.extend("one of: " + ", ".join(group) for group in missing_alternatives)
        stage_views[name] = {
            "status": "ready" if not missing else "blocked",
            "required_capabilities": list(STAGE_REQUIREMENTS[name]),
            "alternative_capabilities": [list(group) for group in STAGE_ALTERNATIVES.get(name, ())],
            "missing": missing,
            "guidance": [
                str(by_name[item].get("guidance", ""))
                for item in missing if item in by_name
            ] + [
                "Install the TeX engine selected by the competition template: " + ", ".join(group)
                for group in missing_alternatives
            ],
        }
    if strict_commands:
        missing = [name for name in LEGACY_STRICT_COMMANDS if by_name[name]["status"] != "available"]
        errors.extend(f"required command missing: {name}" for name in missing)
    if selected_stage:
        errors.extend(
            f"{selected_stage} capability missing: {name}"
            for name in stage_views[selected_stage]["missing"]
            if name not in {"yaml", "jsonschema"} or not any(f"{name}" in error for error in errors)
        )
    return {
        "ok": not errors,
        "project_root": str(project_root),
        "stage": selected_stage,
        "python": {"path": sys.executable, "version": sys.version.split()[0]},
        "capabilities": capabilities,
        "stages": stage_views,
        "dependencies": {
            row["name"]: {
                "available": row["status"] == "available",
                "status": row["status"],
                "version": row["version"],
                "path": row["path"],
                **({"error": row["error"]} if "error" in row else {}),
            }
            for row in dependency_rows
        },
        "commands": {
            row["name"]: {
                "available": row["status"] == "available",
                "status": row["status"],
                "version": row["version"],
                "path": row["path"],
            }
            for row in command_rows
        },
        "schema_count": len(schemas),
        "schemas": schemas,
        "critical_files": critical_files,
        "warnings": warnings,
        "errors": errors,
    }


def format_capability_report(
    report: Mapping[str, Any],
    *,
    verbose: bool = False,
    lang: str = "zh",
    repo_root: Path | None = None,
) -> str:
    """Render existing probe facts without changing their verdict or stage."""
    if lang not in _LABELS:
        raise ValueError(f"unsupported lang {lang!r}; expected 'zh' or 'en'")
    labels = _LABELS[lang]
    stage = report.get("stage")
    python = report["python"]
    lines = [
        f"doctor: {'OK' if report['ok'] else 'BLOCKED'}",
        f"Python: {python['path']} ({python['version']})",
        f"{labels['stage_prefix']}: {stage or labels['stage_unspecified']}{labels['not_a_gate']}",
    ]
    for error in report.get("errors", []):
        lines.append(f"{labels['error']}: {error}")
    missing = (report["stages"].get(stage) or {}).get("missing", [])
    missing_text = ", ".join(missing) if missing else labels["none"] if stage else labels["no_stage_selected"]
    lines.append(f"{labels['missing_for_stage']}: {missing_text}")
    for row in report["capabilities"]:
        if row["status"] == "available":
            continue
        required = row["name"] in missing or row["name"] in {"yaml", "jsonschema"}
        if required or verbose:
            kind_label = labels["required"] if required else labels["optional"]
            lines.append(f"{kind_label}: {row['name']} ({row.get('source', '')})")
            guidance = str(row.get("guidance") or "")
            if row.get("kind") == "python_dependency" and row["name"] in PIP_PACKAGES:
                package = PIP_PACKAGES[row["name"]]
                guidance = _format_command([str(python["path"]), "-m", "pip", "install", package])
            elif row.get("kind") == "command":
                hint = os_install_hint(str(row["name"]))
                if hint:
                    guidance = f"{guidance} ({hint})" if guidance else hint
            if guidance:
                lines.append(f"  {labels['action']}: {guidance}")
    if stage:
        for group in report["stages"][stage].get("alternative_capabilities", []):
            if "one of: " + ", ".join(group) in missing:
                lines.append(f"{labels['action']}: {labels['tex_alternative']}: " + ", ".join(group))
    optional = [
        row for row in report["capabilities"]
        if row["status"] != "available" and row["name"] not in missing and row["name"] not in {"yaml", "jsonschema"}
    ]
    if not verbose:
        lines.append(labels["optional_summary"].format(count=len(optional)))
    if shutil.which("harness"):
        base_argv = ["harness"]
    else:
        resolved_repo_root = (repo_root or Path(__file__).resolve().parents[1]).resolve()
        base_argv = [sys.executable, str(resolved_repo_root / "scripts" / "harness.py")]
    argv = [*base_argv, "doctor", "--project", str(report["project_root"]), "--offline"]
    if stage:
        argv.extend(["--stage", str(stage)])
    if lang != "zh":
        argv.extend(["--lang", lang])
    lines.append(f"{labels['recheck']}: {_format_command(argv)}")
    return "\n".join(lines)


__all__ = [
    "COMMANDS", "LEGACY_STRICT_COMMANDS", "PIP_PACKAGES", "PYTHON_DEPENDENCIES",
    "STAGES", "STAGE_REQUIREMENTS", "evaluate_capabilities", "format_capability_report",
    "os_install_hint", "probe_command", "probe_dependency",
]
