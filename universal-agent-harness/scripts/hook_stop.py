"""Stop hook implementing the Phase 3 acceptance gate and bounded 3-retry loop.

When inactive, returns {"decision": "allow"} immediately without loading
sensor policy or scanning task receipts.
When active:
  - Respects user cancellation, runtime limits, control commands, and read-only exemptions.
  - Evaluates fresh receipts against task requirements via acceptance_gate.py.
  - Authorizes at most 3 automatic correction attempts via task_state.py.
  - Allows honest terminal reporting on VERIFIED, BLOCKED, or ESCALATED.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import acceptance_gate as gate_mod  # noqa: E402
import hook_pre_invocation as pre_inv_mod  # noqa: E402
import memory_admission as admission_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import sensor_runner as sensor_mod  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402

_TERMINAL_RUNTIME_REASONS = frozenset(
    {
        "USER_CANCELED",
        "MAX_INVOCATIONS",
        "MAX_FORCED_INVOCATIONS",
        "MAX_TOKEN_BUDGET_EXCEEDED",
        "ERROR",
        "TERMINAL_CUSTOM_HOOK",
    }
)


def _log_diag(message: str) -> None:
    sys.stderr.write(f"[uah:stop] {message}\n")


def _admit_terminal_learning(
    *,
    artifact_dir: Any,
    conversation_id: Any,
    workspace_paths: list[Any],
    terminal_state: dict[str, Any],
    receipts: list[dict[str, Any]],
    memory_root: Path | str | None = None,
) -> None:
    """Idempotently learn verified or observed-failure records on non-cancelled terminal tasks."""
    task_id = terminal_state.get("taskId")
    if not task_id or terminal_state.get("memoryAdmittedTaskId") == task_id:
        return
    try:
        identity = store_mod.resolve_project_identity(workspace_paths)
        if identity is None:
            return
        ws_root = Path(identity.canonical_roots[0]) if identity.canonical_roots else None
        ws_stack = sensor_mod.detect_stack(ws_root) if ws_root else {}
        admission_mod.learn_from_task_completion(
            identity,
            is_active=True,
            conversation_id=str(conversation_id),
            task_state=terminal_state,
            receipts=receipts,
            workspace_stack=ws_stack,
            memory_root=memory_root,
        )
        task_mod.mark_memory_admitted(artifact_dir, conversation_id, str(task_id))
    except Exception as exc:
        _log_diag(f"Memory learning skipped in Stop: {type(exc).__name__}")


def handle_stop(payload: dict[str, Any], memory_root: Path | str | None = None) -> dict[str, Any]:
    """Evaluate Stop hook payload and return documented Antigravity Stop JSON."""
    conversation_id = payload.get("conversationId")
    artifact_dir = payload.get("artifactDirectoryPath")
    workspace_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else (workspace_paths[0] if workspace_paths else None)
    term_reason = str(payload.get("terminationReason", "") or "").strip()

    try:
        session_state, _ = state_mod.load_state(artifact_dir, conversation_id, workspace_paths)
    except state_mod.StateError as exc:
        _log_diag(f"State check failed in Stop: {type(exc).__name__}")
        return {"decision": "allow"}

    if not session_state.get("active"):
        return {"decision": "allow"}

    # Never loop on user cancellation or runtime limits.
    if term_reason in _TERMINAL_RUNTIME_REASONS:
        try:
            t_cur, t_cur_exists = task_mod.load_task_state(artifact_dir, conversation_id)
            if t_cur_exists and t_cur.get("status") not in task_mod.TERMINAL_TASK_STATUSES:
                if term_reason == "USER_CANCELED":
                    task_mod.set_task_terminal(artifact_dir, conversation_id, "CANCELLED", "USER_CANCELED")
                elif t_cur.get("currentTurnIntent") not in task_mod.NON_VALIDATION_INTENTS or t_cur.get("currentTurnMutated"):
                    task_mod.set_task_terminal(artifact_dir, conversation_id, "ESCALATED", term_reason)
        except state_mod.StateError:
            pass
        return {"decision": "allow"}

    # Exempt /activate-harness (bare) and /stop-harness control turns.
    action, trailing = pre_inv_mod.parse_harness_command(payload.get("lastUserInput"))
    if action == "deactivate" or (action == "activate" and not trailing):
        return {"decision": "allow"}

    try:
        t_state, exists = task_mod.load_task_state(artifact_dir, conversation_id)
    except state_mod.StateError as exc:
        _log_diag(f"Task state check failed in Stop: {type(exc).__name__}")
        return {"decision": "allow"}

    if not exists or t_state.get("status") in task_mod.TERMINAL_TASK_STATUSES:
        return {"decision": "allow"}

    has_validation_activity = bool(
        t_state.get("requiresValidation")
        or t_state.get("currentTurnMutated")
        or t_state.get("currentTurnExplicitValidation")
        or t_state.get("currentTurnValidationRan")
        or t_state.get("receiptIds")
    )
    if t_state.get("status") == "IDLE" and not has_validation_activity:
        return {"decision": "allow"}

    # Read-only or non-mutating ambiguous turns do not trigger implementation validation or correction
    # unless an actual workspace mutation, explicit validation demand, or validation run occurred during the turn.
    if (
        t_state.get("currentTurnIntent") in task_mod.NON_VALIDATION_INTENTS
        and not t_state.get("currentTurnMutated")
        and not t_state.get("currentTurnExplicitValidation")
        and not t_state.get("currentTurnValidationRan")
    ):
        return {"decision": "allow"}

    # Provisional NL intent alone with zero mutations, zero explicit validation, zero validation runs,
    # and no pending modified files/receipts allows honest reporting rather than automatic correction loops.
    if (
        t_state.get("intentConfidence") == "provisional"
        and not t_state.get("currentTurnMutated")
        and not t_state.get("currentTurnExplicitValidation")
        and not t_state.get("currentTurnValidationRan")
        and not t_state.get("modifiedFiles")
        and not t_state.get("receiptIds")
        and t_state.get("status") not in ("CORRECTING", "VALIDATING")
    ):
        return {"decision": "allow"}

    try:
        rcpts, corrupted = receipts_mod.load_task_receipts(
            artifact_dir,
            conversation_id,
            task_id=t_state.get("taskId"),
        )
    except state_mod.StateError as exc:
        _log_diag(f"Receipt load failed in Stop: {type(exc).__name__}")
        return {"decision": "allow"}

    current_fp = task_mod.compute_workspace_fingerprint(
        workspace_paths,
        extra_files=t_state.get("modifiedFiles") or None,
    )
    gate = gate_mod.evaluate_acceptance(
        task_state=t_state,
        receipts=rcpts,
        corrupted_receipts=corrupted,
        conversation_id=str(conversation_id),
        working_directory=cwd,
        current_source_fingerprint=current_fp,
        allow_correction=True,
    )

    outcome = gate["outcome"]
    if outcome == "VERIFIED":
        term_state = task_mod.set_task_terminal(artifact_dir, conversation_id, "VERIFIED", "ALL_CRITERIA_VERIFIED")
        _admit_terminal_learning(
            artifact_dir=artifact_dir,
            conversation_id=conversation_id,
            workspace_paths=workspace_paths,
            terminal_state=term_state,
            receipts=rcpts,
            memory_root=memory_root,
        )
        return {"decision": "allow"}

    if outcome == "BLOCKED":
        term_state = task_mod.set_task_terminal(artifact_dir, conversation_id, "BLOCKED", "VALIDATION_BLOCKED")
        _admit_terminal_learning(
            artifact_dir=artifact_dir,
            conversation_id=conversation_id,
            workspace_paths=workspace_paths,
            terminal_state=term_state,
            receipts=rcpts,
            memory_root=memory_root,
        )
        return {"decision": "allow"}

    if outcome == "ESCALATED":
        term_state = task_mod.set_task_terminal(artifact_dir, conversation_id, "ESCALATED", "CORRECTION_BUDGET_EXHAUSTED")
        _admit_terminal_learning(
            artifact_dir=artifact_dir,
            conversation_id=conversation_id,
            workspace_paths=workspace_paths,
            terminal_state=term_state,
            receipts=rcpts,
            memory_root=memory_root,
        )
        return {"decision": "allow"}

    if outcome == "CORRECTION_REQUIRED":
        sig = gate.get("failureSignature") or "validation_failed"
        updated, authorized, auth_msg = task_mod.authorize_correction_attempt(
            artifact_dir,
            conversation_id,
            sig,
        )
        if not authorized:
            if updated.get("status") == "ESCALATED":
                _admit_terminal_learning(
                    artifact_dir=artifact_dir,
                    conversation_id=conversation_id,
                    workspace_paths=workspace_paths,
                    terminal_state=updated,
                    receipts=rcpts,
                    memory_root=memory_root,
                )
            return {"decision": "allow"}

        attempts = updated.get("correctionAttempts", 1)
        max_attempts = updated.get("maxCorrectionAttempts", 3)
        return {
            "decision": "continue",
            "reason": (
                f"[Universal Agent Harness — Acceptance Gate: Correction Attempt {attempts}/{max_attempts}] "
                f"{gate['reason']} "
                "Diagnose the root cause, apply the smallest justified fix (without weakening tests or bypassing governance), "
                "re-run the relevant validation command via run_command so a fresh receipt is recorded, and verify the result."
            ),
        }

    return {"decision": "allow"}


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("Hook stdin JSON must be an object.")
    except (json.JSONDecodeError, ValueError) as exc:
        _log_diag(f"Malformed Stop stdin: {type(exc).__name__}")
        sys.stdout.write(json.dumps({"decision": "allow"}))
        return 0

    try:
        resp = handle_stop(payload)
    except Exception as exc:  # pragma: no cover - defensive boundary
        _log_diag(f"Unexpected Stop error: {type(exc).__name__}")
        resp = {"decision": "allow"}

    sys.stdout.write(json.dumps(resp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
