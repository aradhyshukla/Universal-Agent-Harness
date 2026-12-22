"""Stack-aware sensor selection, safe execution, and failure classification.

Operates on Python standard library only. Never auto-installs missing tools,
never uses shell=True, and never executes untrusted arbitrary shell strings.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

import receipts as receipts_mod
import state as state_mod

_DEFAULT_SENSOR_POLICY = Path(__file__).resolve().parent.parent / "config" / "sensor_policy.json"

FAILURE_CATEGORIES = frozenset(
    {
        "implementation_defect",
        "regression",
        "invalid_acceptance_criterion",
        "test_infrastructure_failure",
        "missing_dependency_or_tool",
        "environment_configuration_problem",
        "governance_denial",
        "timeout",
        "invalid_or_stale_receipt",
        "unsupported_native_capability",
        "user_cancellation",
    }
)
RETRYABLE_FAILURES = frozenset(
    {
        "implementation_defect",
        "regression",
        "invalid_or_stale_receipt",
    }
)


_SENSOR_POLICY_CACHE: dict[Path, tuple[int, dict[str, Any]]] = {}


def load_sensor_policy(policy_path: Path | None = None) -> dict[str, Any]:
    """Load sensor_policy.json configuration (cached by path and mtime_ns)."""
    target = (policy_path or _DEFAULT_SENSOR_POLICY).resolve(strict=False)
    try:
        mtime_ns = target.stat().st_mtime_ns
    except OSError:
        mtime_ns = -1
    cached = _SENSOR_POLICY_CACHE.get(target)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    with target.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("sensor_policy.json must be a JSON object.")
    _SENSOR_POLICY_CACHE[target] = (mtime_ns, data)
    return data


def _find_tool(name: str, workspace_root: Path) -> str | None:
    """Locate an already-installed local or PATH executable without downloading anything."""
    if name in ("python", "python3"):
        return sys.executable

    candidates: list[Path] = []
    if os.name == "nt":
        candidates.extend(
            [
                workspace_root / ".venv" / "Scripts" / f"{name}.exe",
                workspace_root / "venv" / "Scripts" / f"{name}.exe",
                workspace_root / "node_modules" / ".bin" / f"{name}.cmd",
                workspace_root / "node_modules" / ".bin" / f"{name}.exe",
            ]
        )
    else:
        candidates.extend(
            [
                workspace_root / ".venv" / "bin" / name,
                workspace_root / "venv" / "bin" / name,
                workspace_root / "node_modules" / ".bin" / name,
            ]
        )
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return str(cand)

    found = shutil.which(name)
    if found:
        # Guard against WindowsApps python3 stub.
        if os.name == "nt" and "windowsapps" in found.lower() and name == "python3":
            return None
        return found
    return None


def detect_stack(
    workspace_root: Path,
    max_scan_files: int = 500,
    ignored_dirs: frozenset[str] = frozenset(
        {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build", ".next"}
    ),
) -> dict[str, Any]:
    """Inspect workspace manifests and file extensions within max_scan_files budget."""
    root = workspace_root.resolve(strict=False)
    info: dict[str, Any] = {
        "stacks": [],
        "manifests": [],
        "python_tests": False,
        "pytest_configured": False,
        "ruff_configured": False,
        "mypy_configured": False,
        "package_scripts": {},
        "has_node_modules": (root / "node_modules").is_dir(),
        "has_tsconfig": False,
        "ml_indicators": False,
        "db_indicators": False,
        "frontend_indicators": False,
        "docs_only": True,
        "scanned_files": 0,
    }
    if not root.exists() or not root.is_dir():
        return info

    ext_counts: dict[str, int] = {}
    scanned = 0

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ignored_dirs)
        for fname in sorted(filenames):
            if scanned >= max_scan_files:
                break
            scanned += 1
            fpath = Path(dirpath) / fname
            lower = fname.lower()
            ext = fpath.suffix.lower()
            ext_counts[ext] = ext_counts.get(ext, 0) + 1

            if lower in ("pyproject.toml", "pytest.ini", "setup.cfg", "requirements.txt", "package.json", "tsconfig.json", "alembic.ini"):
                try:
                    info["manifests"].append(fpath.relative_to(root).as_posix())
                except ValueError:
                    info["manifests"].append(fname)

            if lower == "tsconfig.json":
                info["has_tsconfig"] = True
            if lower == "pytest.ini":
                info["pytest_configured"] = True
            if lower in ("ruff.toml", ".ruff.toml"):
                info["ruff_configured"] = True
            if lower in ("mypy.ini", ".mypy.ini"):
                info["mypy_configured"] = True
            if lower == "alembic.ini" or ext == ".sql" or lower == "schema.prisma":
                info["db_indicators"] = True
            if ext == ".ipynb" or lower.startswith(("train", "eval", "pipeline")):
                info["ml_indicators"] = True
            if ext in (".tsx", ".jsx", ".html", ".css", ".scss") or lower.startswith(("next.config", "vite.config")):
                info["frontend_indicators"] = True
            if ext in (".py", ".js", ".ts", ".tsx", ".jsx", ".sql", ".ipynb"):
                info["docs_only"] = False
            if lower.startswith("test_") and ext == ".py":
                info["python_tests"] = True
        if scanned >= max_scan_files:
            break

    info["scanned_files"] = scanned

    # Inspect pyproject.toml safely (read-only).
    pyproj = root / "pyproject.toml"
    if pyproj.is_file():
        try:
            txt = pyproj.read_text(encoding="utf-8", errors="ignore")
            if "[tool.pytest" in txt:
                info["pytest_configured"] = True
            if "[tool.ruff" in txt:
                info["ruff_configured"] = True
            if "[tool.mypy" in txt:
                info["mypy_configured"] = True
            if any(dep in txt.lower() for dep in ("torch", "tensorflow", "scikit-learn", "pandas", "numpy", "polars")):
                info["ml_indicators"] = True
        except OSError:
            pass

    # Inspect package.json scripts safely (read-only).
    pkg_json = root / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            if isinstance(pkg, dict) and isinstance(pkg.get("scripts"), dict):
                info["package_scripts"] = {
                    str(k): str(v) for k, v in pkg["scripts"].items() if isinstance(k, str) and isinstance(v, str)
                }
            deps = {}
            if isinstance(pkg, dict):
                deps.update(pkg.get("dependencies") or {})
                deps.update(pkg.get("devDependencies") or {})
            if any(k in deps for k in ("react", "next", "vue", "svelte", "vite")):
                info["frontend_indicators"] = True
        except (OSError, json.JSONDecodeError):
            pass

    stacks: list[str] = []
    if ext_counts.get(".py", 0) > 0 or (root / "pyproject.toml").is_file() or (root / "requirements.txt").is_file():
        stacks.append("python")
    if (root / "package.json").is_file() or any(ext_counts.get(e, 0) > 0 for e in (".js", ".ts", ".tsx", ".jsx")):
        stacks.append("javascript_typescript")
    if info["ml_indicators"]:
        stacks.append("ml_data")
    if info["db_indicators"]:
        stacks.append("database_backend")
    if info["frontend_indicators"]:
        stacks.append("frontend")
    if not stacks and info["docs_only"]:
        stacks.append("docs_or_readonly")

    info["stacks"] = stacks
    return info


def select_sensors(
    workspace_root: Path,
    *,
    task_prompt: str = "",
    changed_files: list[str] | None = None,
    complexity: str = "standard",
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Select proportionate, stack-aware sensors for the task.

    Never auto-installs missing tools. Reports unavailable tools explicitly as BLOCKED.
    """
    pol = policy or load_sensor_policy()
    budgets = pol.get("budgets", {})
    max_checks = int(budgets.get("max_auto_selected_checks", 6))
    default_timeout = int(budgets.get("default_sensor_timeout_s", 60))

    root = workspace_root.resolve(strict=False)
    prompt_lower = (task_prompt or "").lower()
    changed = [str(f) for f in (changed_files or [])]

    # Read-only or docs-only check exemption.
    if complexity == "lightweight" and not changed:
        return {
            "requiresValidation": False,
            "stackInfo": {"stacks": ["readonly_or_lightweight"]},
            "sensors": [],
            "notes": ["Lightweight/read-only task: full code test suites omitted."],
        }

    if changed and all(Path(f).suffix.lower() in (".md", ".txt", ".rst") for f in changed):
        return {
            "requiresValidation": False,
            "stackInfo": {"stacks": ["docs_only"]},
            "sensors": [],
            "notes": ["Documentation-only changes: code test suites omitted."],
        }

    stack_info = detect_stack(root, max_scan_files=int(budgets.get("max_scan_files", 500)))
    stacks = stack_info["stacks"]
    sensors: list[dict[str, Any]] = []
    notes: list[str] = []

    if "python" in stacks:
        # Functional tests
        if stack_info["pytest_configured"]:
            pytest_exe = _find_tool("pytest", root)
            if pytest_exe:
                sensors.append({
                    "sensorId": "py_pytest",
                    "category": "functional",
                    "argv": [pytest_exe, "-q"],
                    "displayCommand": "pytest -q",
                    "timeoutS": default_timeout,
                    "available": True,
                })
            else:
                sensors.append({
                    "sensorId": "py_pytest",
                    "category": "functional",
                    "argv": [],
                    "displayCommand": "pytest -q",
                    "timeoutS": default_timeout,
                    "available": False,
                    "blockedReason": "pytest is configured but not installed locally.",
                })
        elif (root / "tests").is_dir() or stack_info["python_tests"]:
            test_dir = "tests" if (root / "tests").is_dir() else "."
            sensors.append({
                "sensorId": "py_unittest",
                "category": "functional",
                "argv": [sys.executable, "-m", "unittest", "discover", "-s", test_dir, "-v"],
                "displayCommand": f"python -m unittest discover -s {test_dir} -v",
                "timeoutS": default_timeout,
                "available": True,
            })

        # Syntax/Build sensor via stdlib py_compile on changed .py files (or compileall on root).
        py_changed = [f for f in changed if f.lower().endswith(".py") and Path(f).exists()]
        if py_changed:
            sensors.append({
                "sensorId": "py_compile",
                "category": "build",
                "argv": [sys.executable, "-m", "py_compile", *py_changed[:25]],
                "displayCommand": "python -m py_compile <changed_py_files>",
                "timeoutS": 30,
                "available": True,
            })

        # Code quality sensors (only if configured)
        if stack_info["ruff_configured"]:
            ruff_exe = _find_tool("ruff", root)
            sensors.append({
                "sensorId": "py_ruff",
                "category": "code_quality",
                "argv": [ruff_exe, "check", "."] if ruff_exe else [],
                "displayCommand": "ruff check .",
                "timeoutS": 30,
                "available": bool(ruff_exe),
                **({} if ruff_exe else {"blockedReason": "ruff is configured but not installed locally."}),
            })
        if stack_info["mypy_configured"]:
            mypy_exe = _find_tool("mypy", root)
            sensors.append({
                "sensorId": "py_mypy",
                "category": "code_quality",
                "argv": [mypy_exe, "."] if mypy_exe else [],
                "displayCommand": "mypy .",
                "timeoutS": 45,
                "available": bool(mypy_exe),
                **({} if mypy_exe else {"blockedReason": "mypy is configured but not installed locally."}),
            })

    if "javascript_typescript" in stacks:
        scripts = stack_info["package_scripts"]
        npm_exe = _find_tool("npm", root)
        for script_key, sensor_id, cat in (
            ("test", "js_test", "functional"),
            ("typecheck", "js_typecheck", "code_quality"),
            ("lint", "js_lint", "code_quality"),
            ("build", "js_build", "build"),
        ):
            if script_key in scripts:
                if npm_exe and stack_info["has_node_modules"]:
                    sensors.append({
                        "sensorId": sensor_id,
                        "category": cat,
                        "argv": [npm_exe, "run", script_key],
                        "displayCommand": f"npm run {script_key}",
                        "timeoutS": default_timeout,
                        "available": True,
                    })
                else:
                    reason = "npm not found on PATH." if not npm_exe else "node_modules is missing; dependencies are not installed."
                    sensors.append({
                        "sensorId": sensor_id,
                        "category": cat,
                        "argv": [],
                        "displayCommand": f"npm run {script_key}",
                        "timeoutS": default_timeout,
                        "available": False,
                        "blockedReason": reason,
                    })
        if stack_info["has_tsconfig"] and "typecheck" not in scripts:
            tsc_exe = _find_tool("tsc", root)
            sensors.append({
                "sensorId": "ts_tsc",
                "category": "code_quality",
                "argv": [tsc_exe, "--noEmit"] if tsc_exe else [],
                "displayCommand": "tsc --noEmit",
                "timeoutS": 45,
                "available": bool(tsc_exe),
                **({} if tsc_exe else {"blockedReason": "tsconfig.json found but tsc is not installed locally."}),
            })

    if "ml_data" in stacks:
        notes.append("ML/Data indicators detected: lightweight schema/pipeline tests only; heavy training loops are not auto-executed.")
    if "database_backend" in stacks:
        notes.append("Database/backend indicators detected: run non-destructive tests only; irreversible DB operations remain denied.")
    if "frontend" in stacks or any(k in prompt_lower for k in ("ui", "frontend", "browser", "react", "css")):
        notes.append("Frontend visual/browser runtime verification is UNVERIFIED while browser subagents are restricted.")

    if not sensors and ("python" in stacks or "javascript_typescript" in stacks):
        # Fallback syntax check for Python workspace with no test suite yet.
        if "python" in stacks:
            sensors.append({
                "sensorId": "py_compileall",
                "category": "build",
                "argv": [sys.executable, "-m", "compileall", "-q", "."],
                "displayCommand": "python -m compileall -q .",
                "timeoutS": 30,
                "available": True,
            })

    return {
        "requiresValidation": bool(sensors) or any(s in stacks for s in ("python", "javascript_typescript", "ml_data", "database_backend", "frontend")),
        "stackInfo": stack_info,
        "sensors": sensors[:max_checks],
        "notes": notes,
    }


def classify_failure(
    *,
    command: str,
    output: str,
    exit_code: int | None,
    timed_out: bool = False,
    governance_denied: bool = False,
    cancelled: bool = False,
    stale_or_invalid: bool = False,
    unsupported: bool = False,
    is_baseline_failure: bool = False,
) -> str:
    """Classify a non-passing sensor outcome into a canonical failure category."""
    if cancelled:
        return "user_cancellation"
    if governance_denied:
        return "governance_denial"
    if timed_out:
        return "timeout"
    if unsupported:
        return "unsupported_native_capability"
    if stale_or_invalid:
        return "invalid_or_stale_receipt"

    low = (output or "").lower()
    if any(
        tok in low
        for tok in (
            "modulenotfounderror",
            "no module named",
            "command not found",
            "is not recognized as an internal or external command",
            "is not recognized as the name of a cmdlet",
            "commandnotfoundexception",
            "cannot find module",
            "executable not found",
        )
    ):
        return "missing_dependency_or_tool"

    if any(tok in low for tok in ("permission denied", "access is denied", "address already in use", "connection refused")):
        return "environment_configuration_problem"

    if any(tok in low for tok in ("ran 0 tests", "collected 0 items", "no test files found", "invalid test")):
        return "test_infrastructure_failure"

    if is_baseline_failure:
        return "regression" if "new" in low else "implementation_defect"

    if any(tok in low for tok in ("assertionerror", "fail:", "error:", "syntaxerror", "typeerror", "nameerror", "traceback")):
        return "implementation_defect"

    if exit_code not in (None, 0):
        return "implementation_defect"

    return "test_infrastructure_failure"


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Safely terminate a timed-out subprocess and its children."""
    try:
        proc.kill()
    except OSError:
        pass
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=2,
                check=False,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.wait(timeout=2)
    except (OSError, subprocess.SubprocessError):
        pass


def run_sensor_command(
    *,
    sensor_id: str,
    sensor_category: str,
    argv: list[str],
    working_directory: Path,
    allowed_workspaces: list[str],
    conversation_id: str,
    task_id: str,
    user_turn_key: str | None,
    source_fingerprint: str,
    attempt_number: int,
    timeout_s: int = 60,
    policy: dict[str, Any] | None = None,
    criterion_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Execute a validated sensor argv with shell=False, timeout, and bounded sanitized receipt."""
    pol = policy or load_sensor_policy()
    budgets = pol.get("budgets", {})
    max_timeout = int(budgets.get("max_sensor_timeout_s", 300))
    timeout_clamped = max(1, min(int(timeout_s), max_timeout))
    max_out = int(budgets.get("max_captured_output_bytes", 16384))
    redaction_patterns = pol.get("redaction_patterns", [])

    started_at = state_mod.utc_now_iso()
    t0 = time.perf_counter()

    wd_resolved = working_directory.resolve(strict=False)
    allowed_resolved = [Path(w).resolve(strict=False) for w in allowed_workspaces if isinstance(w, str) and w.strip()]
    if allowed_resolved and not any(
        wd_resolved == r or wd_resolved.is_relative_to(r) for r in allowed_resolved
    ):
        completed_at = state_mod.utc_now_iso()
        return receipts_mod.create_receipt(
            conversation_id=conversation_id,
            task_id=task_id,
            user_turn_key=user_turn_key,
            sensor_id=sensor_id,
            sensor_category=sensor_category,
            command=" ".join(argv),
            working_directory=str(wd_resolved),
            target_scope=[],
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            exit_code=None,
            status="BLOCKED",
            output_text="Working directory outside approved workspace boundaries.",
            source_fingerprint=source_fingerprint,
            attempt_number=attempt_number,
            failure_classification="governance_denial",
            provenance="sensor_runner",
            criterion_ids=criterion_ids,
            redaction_patterns=redaction_patterns,
        )

    if not argv or any(not isinstance(a, str) or not a or "\x00" in a for a in argv):
        completed_at = state_mod.utc_now_iso()
        return receipts_mod.create_receipt(
            conversation_id=conversation_id,
            task_id=task_id,
            user_turn_key=user_turn_key,
            sensor_id=sensor_id,
            sensor_category=sensor_category,
            command="",
            working_directory=str(wd_resolved),
            target_scope=[],
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            exit_code=None,
            status="ERROR",
            output_text="Invalid or empty sensor command arguments.",
            source_fingerprint=source_fingerprint,
            attempt_number=attempt_number,
            failure_classification="test_infrastructure_failure",
            provenance="sensor_runner",
            criterion_ids=criterion_ids,
            redaction_patterns=redaction_patterns,
        )

    cmd_display = " ".join(argv)
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(wd_resolved),
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=(os.name != "nt"),
        )
    except FileNotFoundError:
        completed_at = state_mod.utc_now_iso()
        return receipts_mod.create_receipt(
            conversation_id=conversation_id,
            task_id=task_id,
            user_turn_key=user_turn_key,
            sensor_id=sensor_id,
            sensor_category=sensor_category,
            command=cmd_display,
            working_directory=str(wd_resolved),
            target_scope=[],
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            exit_code=127,
            status="BLOCKED",
            output_text=f"Executable not found: {argv[0]}",
            source_fingerprint=source_fingerprint,
            attempt_number=attempt_number,
            failure_classification="missing_dependency_or_tool",
            provenance="sensor_runner",
            criterion_ids=criterion_ids,
            redaction_patterns=redaction_patterns,
        )
    except OSError as exc:
        completed_at = state_mod.utc_now_iso()
        return receipts_mod.create_receipt(
            conversation_id=conversation_id,
            task_id=task_id,
            user_turn_key=user_turn_key,
            sensor_id=sensor_id,
            sensor_category=sensor_category,
            command=cmd_display,
            working_directory=str(wd_resolved),
            target_scope=[],
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            exit_code=None,
            status="ERROR",
            output_text=f"Failed to start sensor process: {type(exc).__name__}",
            source_fingerprint=source_fingerprint,
            attempt_number=attempt_number,
            failure_classification="environment_configuration_problem",
            provenance="sensor_runner",
            criterion_ids=criterion_ids,
            redaction_patterns=redaction_patterns,
        )

    timed_out = False
    try:
        raw_out, _ = proc.communicate(timeout=timeout_clamped)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        _terminate_process_tree(proc)
        partial = exc.output
        if isinstance(partial, bytes):
            raw_out = partial.decode("utf-8", errors="replace")
        else:
            raw_out = partial or f"Sensor exceeded {timeout_clamped}s timeout."

    duration_ms = (time.perf_counter() - t0) * 1000.0
    completed_at = state_mod.utc_now_iso()
    bounded_out = receipts_mod.sanitize_output(raw_out or "", redaction_patterns=redaction_patterns, max_bytes=max_out)

    if timed_out:
        return receipts_mod.create_receipt(
            conversation_id=conversation_id,
            task_id=task_id,
            user_turn_key=user_turn_key,
            sensor_id=sensor_id,
            sensor_category=sensor_category,
            command=cmd_display,
            working_directory=str(wd_resolved),
            target_scope=[],
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            exit_code=None,
            status="TIMEOUT",
            output_text=bounded_out,
            source_fingerprint=source_fingerprint,
            attempt_number=attempt_number,
            failure_classification="timeout",
            provenance="sensor_runner",
            criterion_ids=criterion_ids,
            redaction_patterns=redaction_patterns,
        )

    rc = proc.returncode
    status = "PASS" if rc == 0 else "FAIL"
    fclass = None if status == "PASS" else classify_failure(command=cmd_display, output=bounded_out, exit_code=rc)

    return receipts_mod.create_receipt(
        conversation_id=conversation_id,
        task_id=task_id,
        user_turn_key=user_turn_key,
        sensor_id=sensor_id,
        sensor_category=sensor_category,
        command=cmd_display,
        working_directory=str(wd_resolved),
        target_scope=[],
        started_at=started_at,
        completed_at=completed_at,
        duration_ms=duration_ms,
        exit_code=rc,
        status=status,
        output_text=bounded_out,
        source_fingerprint=source_fingerprint,
        attempt_number=attempt_number,
        failure_classification=fclass,
        provenance="sensor_runner",
        criterion_ids=criterion_ids,
        redaction_patterns=redaction_patterns,
    )


def infer_sensor_from_command(command: str) -> tuple[str, str] | None:
    """Identify a project validation command executed directly via run_command."""
    low = (command or "").strip().lower()
    if not low:
        return None
    if "sensor_runner.py" in low and ("--detect" in low or "--help" in low or "-h" in low):
        return None
    patterns = (
        (r"\bunittest\b", ("py_unittest", "functional")),
        (r"\bpytest\b", ("py_pytest", "functional")),
        (r"\bpy_compile\b|\bcompileall\b", ("py_compile", "build")),
        (r"\bruff\s+check\b", ("py_ruff", "code_quality")),
        (r"\bflake8\b", ("py_flake8", "code_quality")),
        (r"\bmypy\b", ("py_mypy", "code_quality")),
        (r"\bnpm\s+(test|run\s+test)\b|\bvitest\b|\bjest\b", ("js_test", "functional")),
        (r"\bnpm\s+run\s+typecheck\b|\btsc\b", ("js_typecheck", "code_quality")),
        (r"\bnpm\s+run\s+lint\b|\beslint\b", ("js_lint", "code_quality")),
        (r"\bnpm\s+run\s+build\b", ("js_build", "build")),
        (r"\bsensor_runner\.py\b", ("sensor_runner", "functional")),
    )
    for pat, result in patterns:
        if re.search(pat, low):
            return result
    return None


def main(argv_cli: list[str] | None = None) -> int:
    """Read-only CLI helper for stack/sensor discovery via governed run_command."""
    import argparse

    parser = argparse.ArgumentParser(description="Universal Agent Harness stack-aware sensor helper.")
    parser.add_argument("--workspace", required=True, help="Workspace root directory.")
    parser.add_argument("--detect", action="store_true", help="Detect stack and print selected sensors JSON.")
    parser.add_argument("--task", default="", help="Optional task description for context.")
    parser.add_argument("--complexity", default="standard", choices=("lightweight", "standard", "complex"))
    args = parser.parse_args(argv_cli)

    plan = select_sensors(Path(args.workspace), task_prompt=args.task, complexity=args.complexity)
    sys.stdout.write(json.dumps(plan, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
