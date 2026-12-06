"""PostToolUse hook for trusted verification receipts and mutation tracking.

When inactive, returns {} immediately without loading sensor config or writing
task state. When active:
  - Tracks file edits/writes to refresh sourceFingerprint (staling old receipts).
  - Observes governed run_command validation results directly from runtime
    payload (`result`, `error`) and stores trusted receipts in harness/receipts/.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import receipts as receipts_mod  # noqa: E402
import sensor_runner as sensor_mod  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402

_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "delete_file",
    }
)
_PATH_ARG_KEYS = ("Path", "path", "TargetFile", "AbsolutePath", "file_path")
_CMD_ARG_KEYS = ("CommandLine", "command", "cmd")
_READONLY_CMD_PREFIXES = (
    "ls",
    "dir",
    "pwd",
    "echo",
    "write-output",
    "get-childitem",
    "get-content",
    "get-item",
    "select-string",
    "test-path",
    "findstr",
    "where",
    "cat ",
    "type ",
    "git status",
    "git diff",
    "git log",
    "git show",
    "git branch",
    "git rev-parse",
    "python --version",
    "node --version",
)


def _log_diag(message: str) -> None:
    sys.stderr.write(f"[uah:post_tool] {message}\n")


def _extract_exit_code(result_text: str, error_text: str) -> int | None:
    m = re.search(r"Command exited with code (-?\d+)", result_text or "")
    if m:
        return int(m.group(1))
    m_err = re.search(r"exit status (-?\d+)", error_text or "", flags=re.IGNORECASE)
    if m_err:
        return int(m_err.group(1))
    if not error_text and result_text:
        return 0
    return None


def _extract_target_path(args: dict[str, Any]) -> str | None:
    for key in _PATH_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_command(args: dict[str, Any]) -> str:
    for key in _CMD_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str):
            return val
    return ""


def _extract_bounded_edit_summary(args: dict[str, Any]) -> str | None:
    """Extract a sanitized single-line changed-snippet summary from structured edit args."""
    pairs: list[tuple[str, str]] = []
    if isinstance(args.get("Target"), str) and isinstance(args.get("Replacement"), str):
        pairs.append((args["Target"], args["Replacement"]))
    elif isinstance(args.get("TargetContent"), str) and isinstance(args.get("ReplacementContent"), str):
        pairs.append((args["TargetContent"], args["ReplacementContent"]))
    elif isinstance(args.get("Edits"), list) and args["Edits"]:
        first = args["Edits"][0]
        if isinstance(first, dict) and isinstance(first.get("Target"), str) and isinstance(first.get("Replacement"), str):
            pairs.append((first["Target"], first["Replacement"]))
    elif isinstance(args.get("ReplacementChunks"), list) and args["ReplacementChunks"]:
        first = args["ReplacementChunks"][0]
        if isinstance(first, dict) and isinstance(first.get("TargetContent"), str) and isinstance(first.get("ReplacementContent"), str):
            pairs.append((first["TargetContent"], first["ReplacementContent"]))

    if not pairs:
        return None
    old_raw, new_raw = pairs[0]
    old_lines = [line.strip() for line in old_raw.splitlines() if line.strip()]
    new_lines = [line.strip() for line in new_raw.splitlines() if line.strip()]
    changed_old = [line for line in old_lines if line not in new_lines]
    changed_new = [line for line in new_lines if line not in old_lines]
    if not changed_old and not changed_new:
        return None
    code_old = [line for line in changed_old if not line.startswith(("#", "//"))] or changed_old
    code_new = [line for line in changed_new if not line.startswith(("#", "//"))] or changed_new
    left = " ".join(code_old[:2]) if code_old else "<insert>"
    right = " ".join(code_new[:2]) if code_new else "<delete>"
    candidate = f"{left} -> {right}"
    if len(changed_old) > 4 or len(changed_new) > 4 or len(candidate) > 140:
        return None
    sanitized = receipts_mod.sanitize_output(candidate, max_bytes=140)
    if "[REDACTED" in sanitized:
        return None
    return sanitized


def handle_post_tool(payload: dict[str, Any]) -> dict[str, Any]:
    """Process PostToolUse payload and return {} as documented."""
    conversation_id = payload.get("conversationId")
    artifact_dir = payload.get("artifactDirectoryPath")
    workspace_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else (workspace_paths[0] if workspace_paths else "")

    try:
        session_state, _ = state_mod.load_state(artifact_dir, conversation_id, workspace_paths)
    except state_mod.StateError as exc:
        _log_diag(f"State check failed in PostToolUse: {type(exc).__name__}")
        return {}

    if not session_state.get("active"):
        return {}

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name", "")).strip().lower()
    raw_args = tool_call.get("args")
    if not isinstance(raw_args, dict):
        raw_args = tool_call.get("arguments")
    args = raw_args if isinstance(raw_args, dict) else {}
    step_idx = payload.get("stepIdx") if isinstance(payload.get("stepIdx"), int) else None
    error_text = payload.get("error") if isinstance(payload.get("error"), str) else ""
    result_raw = payload.get("result")
    result_text = result_raw if isinstance(result_raw, str) else (json.dumps(result_raw) if result_raw is not None else "")

    try:
        if tool_name in _WRITE_TOOLS and not error_text:
            target = _extract_target_path(args)
            edit_summary = _extract_bounded_edit_summary(args)
            task_mod.record_mutation(
                artifact_dir,
                conversation_id,
                target,
                workspace_paths,
                step_idx=step_idx,
                edit_summary=edit_summary,
            )
            return {}

        if tool_name == "run_command":
            cmd = _extract_command(args)
            inferred = sensor_mod.infer_sensor_from_command(cmd)
            if inferred is None:
                low_cmd = cmd.strip().lower()
                is_detect_cmd = "sensor_runner.py" in low_cmd and ("--detect" in low_cmd or "--help" in low_cmd)
                if not error_text and low_cmd and not is_detect_cmd and not low_cmd.startswith(_READONLY_CMD_PREFIXES):
                    # Upgrade validation requirement ONLY if workspace sourceFingerprint actually changed.
                    task_mod.record_command_if_mutated(artifact_dir, conversation_id, workspace_paths, step_idx=step_idx)
                return {}

            sensor_id, sensor_cat = inferred
            t_state, _ = task_mod.load_task_state(artifact_dir, conversation_id)
            if (
                t_state.get("currentTurnIntent") in ("readonly", "ambiguous")
                and not t_state.get("currentTurnMutated")
                and t_state.get("status") in task_mod.TERMINAL_TASK_STATUSES
            ):
                # Do not attach unsolicited test runs during a read-only inspection to a preserved completed task.
                return {}
            task_id = t_state.get("taskId") or "task-implicit"
            attempts = int(t_state.get("correctionAttempts", 0))
            fp = task_mod.compute_workspace_fingerprint(
                workspace_paths,
                extra_files=t_state.get("modifiedFiles") or None,
            )

            exit_code = _extract_exit_code(result_text, error_text)
            combined_out = "\n".join(part for part in (result_text, error_text) if part).strip()
            low_out = combined_out.lower()

            timed_out = "timed out" in low_out or "timeout" in error_text.lower()
            gov_denied = "denied by pre-tool hook" in low_out
            ps_missing_cmd = (
                "is not recognized as the name of a cmdlet" in low_out
                or "commandnotfoundexception" in low_out
                or "is not recognized as an internal or external command" in low_out
                or "command not found" in low_out
            )
            if gov_denied:
                status = "BLOCKED"
                fclass = "governance_denial"
            elif timed_out:
                status = "TIMEOUT"
                fclass = "timeout"
            elif ps_missing_cmd:
                status = "BLOCKED"
                fclass = "missing_dependency_or_tool"
            elif exit_code == 0 and not error_text:
                status = "PASS"
                fclass = None
            else:
                fclass = sensor_mod.classify_failure(
                    command=cmd,
                    output=combined_out,
                    exit_code=exit_code,
                    timed_out=timed_out,
                    governance_denied=gov_denied,
                )
                status = "BLOCKED" if fclass == "missing_dependency_or_tool" else "FAIL"

            now = state_mod.utc_now_iso()
            rcpt = receipts_mod.create_receipt(
                conversation_id=str(conversation_id),
                task_id=task_id,
                user_turn_key=t_state.get("userTurnKey"),
                sensor_id=sensor_id,
                sensor_category=sensor_cat,
                command=cmd,
                working_directory=cwd,
                target_scope=t_state.get("modifiedFiles") or [],
                started_at=now,
                completed_at=now,
                duration_ms=0.0,
                exit_code=exit_code,
                status=status,
                output_text=combined_out,
                source_fingerprint=fp,
                attempt_number=attempts,
                failure_classification=fclass,
                provenance="post_tool_use_hook",
            )
            receipts_mod.save_receipt(artifact_dir, conversation_id, rcpt)
            task_mod.attach_receipt_to_task(artifact_dir, conversation_id, rcpt["receiptId"], task_id=task_id)
    except (state_mod.StateError, receipts_mod.ReceiptError, OSError, ValueError) as exc:
        _log_diag(f"Failed recording PostToolUse state/receipt: {type(exc).__name__}")

    return {}


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("Hook stdin JSON must be an object.")
    except (json.JSONDecodeError, ValueError) as exc:
        _log_diag(f"Malformed PostToolUse stdin: {type(exc).__name__}")
        sys.stdout.write("{}")
        return 0

    try:
        resp = handle_post_tool(payload)
    except Exception as exc:  # pragma: no cover - defensive boundary
        _log_diag(f"Unexpected PostToolUse error: {type(exc).__name__}")
        resp = {}

    sys.stdout.write(json.dumps(resp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
