"""In-process dispatcher for internal Python QA and gate checker scripts.

Routes registered internal checker invocations to cached Python module imports
with isolated stdout/stderr capture and SystemExit normalization, avoiding the
per-checker Python interpreter startup waterfall while preserving exact CLI
contracts and automatic subprocess fallback for non-registered commands.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import os
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

SCRIPTS_DIR = Path(__file__).resolve().parent
SUBPROCESS_MODE_ENV = "HARNESS_CHECKER_SUBPROCESS"
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})

_REGISTERED_RELATIVE_MODULES: tuple[tuple[str, str], ...] = (
    ("qa/validate_contracts.py", "qa.validate_contracts"),
    ("qa/check_contest_safety.py", "qa.check_contest_safety"),
    ("qa/check_modeling_plan.py", "qa.check_modeling_plan"),
    ("qa/check_units.py", "qa.check_units"),
    ("qa/check_artifact_dag.py", "qa.check_artifact_dag"),
    ("qa/check_implementation_map.py", "qa.check_implementation_map"),
    ("qa/check_paper_readiness.py", "qa.check_paper_readiness"),
    ("qa/run_deterministic_qa.py", "qa.run_deterministic_qa"),
    ("qa/check_submission.py", "qa.check_submission"),
    ("qa/check_submission_manifest.py", "qa.check_submission_manifest"),
    ("qa/check_scope_consistency.py", "qa.check_scope_consistency"),
    ("qa/check_formula_replay.py", "qa.check_formula_replay"),
    ("qa/check_math_semantics.py", "qa.check_math_semantics"),
    ("qa/check_consistency.py", "qa.check_consistency"),
    ("qa/check_presentation_safety.py", "qa.check_presentation_safety"),
    ("qa/check_derivation_integrity.py", "qa.check_derivation_integrity"),
    ("qa/check_problem_coverage.py", "qa.check_problem_coverage"),
    ("qa/check_data_contract.py", "qa.check_data_contract"),
    ("qa/check_sensitivity_experiment.py", "qa.check_sensitivity_experiment"),
    ("qa/check_extremum_certificate.py", "qa.check_extremum_certificate"),
    ("qa/check_oos_artifact.py", "qa.check_oos_artifact"),
    ("qa/check_failure_evidence.py", "qa.check_failure_evidence"),
    ("qa/check_writer_package.py", "qa.check_writer_package"),
    ("qa/check_reverse_outline.py", "qa.check_reverse_outline"),
    ("qa/check_math_writing.py", "qa.check_math_writing"),
    ("qa/check_paper_style.py", "qa.check_paper_style"),
    ("qa/check_citations.py", "qa.check_citations"),
    ("pdf/check_math_pdf_consistency.py", "pdf.check_math_pdf_consistency"),
    ("figures/check_diagram_spec.py", "figures.check_diagram_spec"),
    ("claims/inventory_claims.py", "claims.inventory_claims"),
)

REGISTERED_CHECKERS: dict[Path, str] = {
    (SCRIPTS_DIR / relative_path).resolve(): module_name
    for relative_path, module_name in _REGISTERED_RELATIVE_MODULES
}

# Reentrant lock: serializes concurrent threads so redirect_stdout/redirect_stderr
# never interleave streams, while allowing nested same-thread dispatch (e.g.
# v2_gate_runtime -> run_deterministic_qa -> individual QA checkers).
_DISPATCH_LOCK = threading.RLock()
_MODULE_CACHE: dict[Path, ModuleType] = {}


@dataclass(frozen=True)
class DispatchResult:
    """Normalized execution result matching subprocess.CompletedProcess fields."""

    returncode: int
    stdout: str
    stderr: str
    in_process: bool


def is_subprocess_forced(env: Mapping[str, str] | None = None) -> bool:
    """Return True when the debug environment flag forces subprocess execution."""

    source = os.environ if env is None else env
    raw = source.get(SUBPROCESS_MODE_ENV, "")
    return raw.strip().lower() in _TRUTHY_ENV_VALUES


def resolve_registered_module(
    script_path: str | Path,
    *,
    cwd: str | Path | None = None,
) -> tuple[Path, str] | None:
    """Resolve *script_path* to ``(resolved_path, module_name)`` if registered."""

    candidate = Path(script_path)
    if cwd is not None and not candidate.is_absolute():
        candidate = Path(cwd) / candidate
    resolved = candidate.resolve()
    module_name = REGISTERED_CHECKERS.get(resolved)
    if module_name is None:
        return None
    return resolved, module_name


def _is_current_python(executable: str) -> bool:
    if executable == sys.executable:
        return True
    try:
        return Path(executable).resolve() == Path(sys.executable).resolve()
    except OSError:
        return False


def _load_checker_module(resolved_path: Path, module_name: str) -> ModuleType:
    cached = _MODULE_CACHE.get(resolved_path)
    if cached is not None:
        return cached
    scripts_str = str(SCRIPTS_DIR)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    module = importlib.import_module(module_name)
    _MODULE_CACHE[resolved_path] = module
    return module


def _normalize_return_code(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return int(value)
    return 1


def _run_in_process(resolved_path: Path, module_name: str, argv: Sequence[str]) -> DispatchResult:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    argv_list = list(argv)

    with _DISPATCH_LOCK:
        module = _load_checker_module(resolved_path, module_name)
        previous_argv = sys.argv
        sys.argv = [str(resolved_path), *argv_list]
        try:
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                try:
                    raw_code = module.main(argv_list)
                except SystemExit as exc:
                    code = exc.code
                    if code is None:
                        returncode = 0
                    elif isinstance(code, int):
                        returncode = int(code)
                    else:
                        stderr_buf.write(f"{code}\n")
                        returncode = 1
                else:
                    returncode = _normalize_return_code(raw_code)
        finally:
            sys.argv = previous_argv

    return DispatchResult(
        returncode=returncode,
        stdout=stdout_buf.getvalue(),
        stderr=stderr_buf.getvalue(),
        in_process=True,
    )


def _run_subprocess(
    command: Sequence[str],
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> DispatchResult:
    result = subprocess.run(
        list(command),
        cwd=None if cwd is None else str(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=None if env is None else dict(env),
        check=False,
    )
    return DispatchResult(
        returncode=result.returncode,
        stdout=result.stdout or "",
        stderr=result.stderr or "",
        in_process=False,
    )


def run_checker_command(
    command: Sequence[str],
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> DispatchResult:
    """Run a checker command in-process when registered, else via subprocess.

    *command* is expected in ``[executable, script_path, *args]`` form.
    """

    if not is_subprocess_forced(env) and len(command) >= 2 and _is_current_python(command[0]):
        resolved = resolve_registered_module(command[1], cwd=cwd)
        if resolved is not None:
            resolved_path, module_name = resolved
            return _run_in_process(resolved_path, module_name, command[2:])
    return _run_subprocess(command, cwd=cwd, env=env)
