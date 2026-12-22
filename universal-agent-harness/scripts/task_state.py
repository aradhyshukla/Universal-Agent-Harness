"""Conversation- and task-scoped lifecycle state for Phase 3 validation.

Stored separately from activation session.json at:
    <artifactDirectoryPath>/harness/task_state.json

Reuses state.py's path validation, advisory file locking, and atomic writes.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import state as state_mod

TASK_SCHEMA_VERSION = 1
DEFAULT_MAX_CORRECTIONS = 3

VALID_TASK_STATUSES = frozenset(
    {
        "IDLE",
        "PLANNING",
        "EXECUTING",
        "VALIDATING",
        "CORRECTING",
        "VERIFIED",
        "ESCALATED",
        "BLOCKED",
        "CANCELLED",
    }
)
TERMINAL_TASK_STATUSES = frozenset({"VERIFIED", "ESCALATED", "BLOCKED", "CANCELLED"})
VALID_TURN_INTENTS = frozenset(
    {"readonly", "ambiguous", "validation", "implementation", "explicit_validation", "continuation", "control"}
)
NON_VALIDATION_INTENTS = frozenset({"readonly", "ambiguous"})
UNFINISHED_VALIDATION_STATUSES = frozenset({"PLANNING", "EXECUTING", "VALIDATING", "CORRECTING"})
_DEFAULT_IGNORED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".next",
    }
)


class TaskStateError(state_mod.StateError):
    """Base error for task-state failures."""


class TaskStateCorruptedError(TaskStateError):
    """Raised when task_state.json is malformed or inconsistent."""


def _resolve_task_paths(artifact_directory_path: Any, conversation_id: Any) -> tuple[Path, Path, Path]:
    """Resolve and validate task_state.json and task_state.lock inside harness_dir."""
    paths = state_mod.resolve_state_paths(artifact_directory_path, conversation_id)
    task_file = paths.harness_dir / "task_state.json"
    lock_file = paths.harness_dir / "task_state.lock"
    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    for cand in (task_file, lock_file):
        if cand.is_symlink() or is_junction(cand):
            raise state_mod.StatePathError(f"Refusing symlinked or junctioned task path: {cand.name}")
    return paths.harness_dir, task_file, lock_file


def compute_workspace_fingerprint(
    workspace_paths: Any,
    extra_files: list[str] | None = None,
    max_files: int = 250,
    ignored_dirs: frozenset[str] = _DEFAULT_IGNORED_DIRS,
) -> str:
    """Compute a fast, bounded stat-based fingerprint of workspace source files.

    Avoids hashing entire repositories on every tool call while reliably
    detecting source additions, deletions, size changes, and mtime_ns updates.
    """
    if not isinstance(workspace_paths, list) or not workspace_paths:
        return "no-workspace"

    entries: list[str] = []
    seen: set[str] = set()
    root_raw = workspace_paths[0]
    if not isinstance(root_raw, str) or not root_raw.strip():
        return "no-workspace"

    root = Path(root_raw).resolve(strict=False)
    if not root.exists():
        return "missing-workspace"

    # Include explicitly mutated files first so large repos always catch targeted edits.
    if extra_files:
        for raw_f in extra_files[:50]:
            try:
                raw_p = Path(raw_f)
                p = (raw_p if raw_p.is_absolute() else (root / raw_p)).resolve(strict=False)
                rel = p.relative_to(root).as_posix() if p.is_relative_to(root) else p.name
                if rel in seen:
                    continue
                seen.add(rel)
                if p.exists() and p.is_file():
                    st = p.stat()
                    entries.append(f"{rel}:{st.st_size}:{st.st_mtime_ns}")
                else:
                    entries.append(f"{rel}:missing")
            except OSError:
                continue

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ignored_dirs)
        for fname in sorted(filenames):
            if len(entries) >= max_files:
                break
            fpath = Path(dirpath) / fname
            try:
                rel = fpath.relative_to(root).as_posix()
                if rel in seen:
                    continue
                seen.add(rel)
                st = fpath.stat()
                entries.append(f"{rel}:{st.st_size}:{st.st_mtime_ns}")
            except OSError:
                continue
        if len(entries) >= max_files:
            break

    entries.sort()
    digest = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()[:16]
    return f"fp:{len(entries)}:{digest}"


def build_default_task_state(conversation_id: str, max_corrections: int = DEFAULT_MAX_CORRECTIONS) -> dict[str, Any]:
    """Construct default IDLE task state for a conversation."""
    return {
        "schemaVersion": TASK_SCHEMA_VERSION,
        "conversationId": conversation_id,
        "taskId": None,
        "userTurnKey": None,
        "taskInputDigest": None,
        "currentTurnIntent": "readonly",
        "currentTurnKey": None,
        "currentTurnInputDigest": None,
        "currentTurnMutated": False,
        "currentTurnExplicitValidation": False,
        "currentTurnValidationRan": False,
        "intentConfidence": "high",
        "complexity": "lightweight",
        "requiresValidation": False,
        "status": "IDLE",
        "acceptanceCriteria": [],
        "selectedSensors": [],
        "baselineFailures": [],
        "correctionAttempts": 0,
        "maxCorrectionAttempts": max_corrections,
        "sourceFingerprint": None,
        "modifiedFiles": [],
        "editSummaries": [],
        "lastMutationStepIdx": None,
        "lastFailureSignature": None,
        "repeatedFailureCount": 0,
        "receiptIds": [],
        "terminalOutcome": None,
        "lastCompletedTaskSummary": None,
        "userPromptSummary": None,
        "memoryAdmittedTaskId": None,
        "updatedAt": state_mod.utc_now_iso(),
    }


def validate_task_state(data: Any, expected_conversation_id: str) -> dict[str, Any]:
    """Validate task_state.json schema and conversation binding."""
    if not isinstance(data, dict):
        raise TaskStateCorruptedError("Task state JSON must be an object.")
    if data.get("schemaVersion") != TASK_SCHEMA_VERSION:
        raise TaskStateCorruptedError("Unsupported or missing task schemaVersion.")
    if data.get("conversationId") != expected_conversation_id:
        raise TaskStateCorruptedError("Task state conversationId mismatch.")
    if data.get("status") not in VALID_TASK_STATUSES:
        raise TaskStateCorruptedError("Invalid task status in task_state.json.")
    if not isinstance(data.get("requiresValidation"), bool):
        raise TaskStateCorruptedError("requiresValidation must be a boolean.")
    attempts = data.get("correctionAttempts")
    max_attempts = data.get("maxCorrectionAttempts")
    if type(attempts) is not int or attempts < 0:
        raise TaskStateCorruptedError("correctionAttempts must be a non-negative integer.")
    if type(max_attempts) is not int or max_attempts < 1:
        raise TaskStateCorruptedError("maxCorrectionAttempts must be a positive integer.")
    for list_field in ("acceptanceCriteria", "selectedSensors", "baselineFailures", "modifiedFiles", "receiptIds"):
        if not isinstance(data.get(list_field), list):
            raise TaskStateCorruptedError(f"Task state '{list_field}' must be a list.")
    return data


def _read_existing_task_state(task_file: Path, conversation_id: str) -> dict[str, Any] | None:
    if not task_file.exists():
        return None
    if task_file.is_symlink():
        raise state_mod.StatePathError("Refusing symlinked task_state.json.")
    try:
        raw = task_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise state_mod.StateAccessError(f"Failed reading task_state.json: {exc}") from exc
    if not raw.strip():
        raise TaskStateCorruptedError("task_state.json is empty.")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskStateCorruptedError(f"Malformed JSON in task_state.json: {exc}") from exc
    return validate_task_state(parsed, conversation_id)


def load_task_state(artifact_directory_path: Any, conversation_id: Any) -> tuple[dict[str, Any], bool]:
    """Load task state for conversationId, returning (state, exists_on_disk)."""
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, _ = _resolve_task_paths(artifact_directory_path, cid)
    existing = _read_existing_task_state(task_file, cid)
    if existing is None:
        return build_default_task_state(cid), False
    return existing, True


def _summarize_completed_task(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """Capture bounded terminal verification evidence of the most recently completed task."""
    if not isinstance(record, dict):
        return None
    if record.get("status") in TERMINAL_TASK_STATUSES and record.get("taskId"):
        return {
            "taskId": record.get("taskId"),
            "status": record.get("status"),
            "terminalOutcome": record.get("terminalOutcome"),
            "requiresValidation": bool(record.get("requiresValidation")),
            "correctionAttempts": int(record.get("correctionAttempts", 0)),
            "sourceFingerprint": record.get("sourceFingerprint"),
            "modifiedFiles": list(record.get("modifiedFiles") or [])[-20:],
            "receiptIds": list(record.get("receiptIds") or [])[-10:],
            "completedAt": record.get("updatedAt"),
        }
    prev = record.get("lastCompletedTaskSummary")
    return dict(prev) if isinstance(prev, dict) else None


def begin_or_continue_task(
    artifact_directory_path: Any,
    conversation_id: Any,
    user_turn_key: str | None,
    complexity: str,
    requires_validation: bool,
    workspace_paths: Any,
    is_continuation_phrase: bool = False,
    turn_intent: str | None = None,
    input_digest: str | None = None,
    explicit_validation: bool | None = None,
    intent_confidence: str = "high",
    selected_sensors: list[str] | None = None,
    acceptance_criteria: list[dict[str, Any]] | None = None,
    user_prompt_summary: str | None = None,
    max_corrections: int = DEFAULT_MAX_CORRECTIONS,
) -> dict[str, Any]:
    """Start a new task or preserve existing/completed task state across read-only, ambiguous, and continuation turns."""
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)
    resolved_intent = turn_intent or (
        "continuation" if is_continuation_phrase else ("validation" if requires_validation else "readonly")
    )
    if resolved_intent not in VALID_TURN_INTENTS:
        resolved_intent = "validation" if requires_validation else "readonly"
    is_explicit_val = bool(explicit_validation) if explicit_validation is not None else (resolved_intent == "explicit_validation")

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        now = state_mod.utc_now_iso()

        # 1. Same user turn (tool loop or Stop-hook continuation): preserve taskId & retry counter.
        #    When user_turn_key is None due to transcript lag, match on input_digest so the active
        #    task and its correctionAttempts are never silently reset to 0 mid-turn.
        same_turn_by_key = (
            user_turn_key is not None
            and (existing.get("userTurnKey") == user_turn_key or existing.get("currentTurnKey") == user_turn_key)
        ) if existing is not None else False
        same_turn_by_digest = (
            user_turn_key is None
            and existing is not None
            and existing.get("taskId") is not None
            and (
                input_digest is None
                or existing.get("currentTurnInputDigest") == input_digest
                or existing.get("taskInputDigest") == input_digest
            )
        )
        if existing is not None and existing.get("taskId") is not None and (same_turn_by_key or same_turn_by_digest):
            if existing.get("status") not in TERMINAL_TASK_STATUSES or same_turn_by_digest or existing.get("currentTurnKey") == user_turn_key:
                return existing

        has_unfinished = (
            existing is not None
            and existing.get("taskId") is not None
            and existing.get("status") in UNFINISHED_VALIDATION_STATUSES
            and bool(existing.get("requiresValidation"))
        )

        # 2. Follow-up continuation phrase OR explicit validation request belonging to an unfinished task:
        #    preserve taskId, modifiedFiles, receipts, and retry budget without resetting correctionAttempts.
        if has_unfinished and (is_continuation_phrase or resolved_intent == "explicit_validation"):
            assert existing is not None
            existing["userTurnKey"] = user_turn_key
            existing["currentTurnKey"] = user_turn_key
            existing["currentTurnIntent"] = resolved_intent
            existing["currentTurnInputDigest"] = input_digest
            existing["currentTurnMutated"] = False
            existing["currentTurnExplicitValidation"] = bool(is_explicit_val)
            existing["currentTurnValidationRan"] = False
            existing["intentConfidence"] = intent_confidence
            existing["updatedAt"] = now
            state_mod._atomic_write_json(task_file, existing)
            return existing

        # 3. Read-only inspection OR ambiguous non-mutating turn: NEVER overwrite an existing
        #    unfinished OR completed task record; only update turn-level tracking metadata.
        if not requires_validation and resolved_intent in (NON_VALIDATION_INTENTS | {"continuation"}):
            if existing is not None and existing.get("taskId") is not None:
                existing["currentTurnIntent"] = resolved_intent
                existing["currentTurnKey"] = user_turn_key
                existing["currentTurnInputDigest"] = input_digest
                existing["currentTurnMutated"] = False
                existing["currentTurnExplicitValidation"] = False
                existing["currentTurnValidationRan"] = False
                existing["intentConfidence"] = intent_confidence
                existing["updatedAt"] = now
                state_mod._atomic_write_json(task_file, existing)
                return existing

        # 4. New implementation or explicit-validation task turn (or first IDLE baseline):
        #    archive any completed prior task's terminal summary before initializing fresh budget.
        last_summary = _summarize_completed_task(existing)
        seed = f"{cid}:{user_turn_key or now}:{now}"
        task_id = "task-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
        fp = compute_workspace_fingerprint(workspace_paths)
        new_state = build_default_task_state(cid, max_corrections=max_corrections)
        new_state["taskId"] = task_id
        new_state["userTurnKey"] = user_turn_key
        new_state["taskInputDigest"] = input_digest
        new_state["currentTurnIntent"] = resolved_intent
        new_state["currentTurnKey"] = user_turn_key
        new_state["currentTurnInputDigest"] = input_digest
        new_state["currentTurnMutated"] = False
        new_state["currentTurnExplicitValidation"] = is_explicit_val
        new_state["currentTurnValidationRan"] = False
        new_state["intentConfidence"] = intent_confidence
        new_state["complexity"] = complexity
        effective_requires_val = bool(requires_validation or is_explicit_val)
        new_state["requiresValidation"] = effective_requires_val
        new_state["status"] = "EXECUTING" if effective_requires_val else "IDLE"
        new_state["selectedSensors"] = list(selected_sensors or [])
        new_state["acceptanceCriteria"] = list(acceptance_criteria or [])
        new_state["sourceFingerprint"] = fp
        new_state["lastCompletedTaskSummary"] = last_summary
        new_state["userPromptSummary"] = user_prompt_summary
        new_state["editSummaries"] = []
        new_state["updatedAt"] = now
        state_mod._atomic_write_json(task_file, new_state)
        return new_state


def _apply_mutation_to_record(
    existing: dict[str, Any] | None,
    cid: str,
    file_path: str | None,
    workspace_paths: Any,
    new_fp: str,
    step_idx: int | None,
    now: str,
    edit_summary: str | None = None,
) -> dict[str, Any]:
    """Promote IDLE/readonly/ambiguous or spawn post-terminal task cleanly on real mutation."""
    if existing is None:
        existing = build_default_task_state(cid)
        existing["taskId"] = "task-implicit"

    # Mutation during a new read-only/ambiguous/continuation turn AFTER a previous task already reached
    # a terminal status: preserve previous task in lastCompletedTaskSummary and start a new task.
    if (
        existing.get("status") in TERMINAL_TASK_STATUSES
        and existing.get("currentTurnIntent") in (NON_VALIDATION_INTENTS | {"continuation"})
    ):
        last_summary = _summarize_completed_task(existing)
        turn_key = existing.get("currentTurnKey")
        seed = f"{cid}:{turn_key or now}:mut:{now}"
        new_state = build_default_task_state(cid, max_corrections=int(existing.get("maxCorrectionAttempts", DEFAULT_MAX_CORRECTIONS)))
        new_state["taskId"] = "task-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
        new_state["userTurnKey"] = turn_key
        new_state["taskInputDigest"] = existing.get("currentTurnInputDigest")
        new_state["currentTurnIntent"] = "implementation"
        new_state["currentTurnKey"] = turn_key
        new_state["currentTurnInputDigest"] = existing.get("currentTurnInputDigest")
        new_state["currentTurnMutated"] = True
        new_state["complexity"] = "standard"
        new_state["requiresValidation"] = True
        new_state["status"] = "EXECUTING"
        new_state["modifiedFiles"] = [file_path] if file_path else []
        new_state["editSummaries"] = [edit_summary] if edit_summary else []
        if isinstance(step_idx, int):
            new_state["lastMutationStepIdx"] = step_idx
        new_state["sourceFingerprint"] = compute_workspace_fingerprint(
            workspace_paths,
            extra_files=new_state["modifiedFiles"] or None,
        )
        new_state["lastCompletedTaskSummary"] = last_summary
        new_state["updatedAt"] = now
        return new_state

    modified = list(existing.get("modifiedFiles", []))
    if file_path and file_path not in modified:
        modified.append(file_path)
        if len(modified) > 100:
            modified = modified[-100:]
    existing["modifiedFiles"] = modified
    edits = list(existing.get("editSummaries") or [])
    if edit_summary and edit_summary not in edits:
        edits.append(edit_summary)
        if len(edits) > 5:
            edits = edits[-5:]
    existing["editSummaries"] = edits
    existing["requiresValidation"] = True
    existing["currentTurnMutated"] = True
    if existing.get("currentTurnIntent") in NON_VALIDATION_INTENTS:
        existing["currentTurnIntent"] = "implementation"
    existing["repeatedFailureCount"] = 0
    if existing.get("status") in ("IDLE", "VERIFIED"):
        existing["status"] = "EXECUTING"
    if isinstance(step_idx, int):
        existing["lastMutationStepIdx"] = step_idx
    existing["sourceFingerprint"] = compute_workspace_fingerprint(workspace_paths, extra_files=modified) if file_path else new_fp
    existing["updatedAt"] = now
    return existing


def record_mutation(
    artifact_directory_path: Any,
    conversation_id: Any,
    file_path: str | None,
    workspace_paths: Any,
    step_idx: int | None = None,
    edit_summary: str | None = None,
) -> dict[str, Any]:
    """Record a workspace file mutation and refresh sourceFingerprint (staling old receipts)."""
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        extra = ([file_path] if file_path else []) + list(existing.get("modifiedFiles", []) if existing else [])
        new_fp = compute_workspace_fingerprint(workspace_paths, extra_files=extra or None)
        updated = _apply_mutation_to_record(
            existing,
            cid,
            file_path,
            workspace_paths,
            new_fp,
            step_idx,
            state_mod.utc_now_iso(),
            edit_summary=edit_summary,
        )
        state_mod._atomic_write_json(task_file, updated)
        return updated


def record_command_if_mutated(
    artifact_directory_path: Any,
    conversation_id: Any,
    workspace_paths: Any,
    step_idx: int | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Upgrade validation state after an unclassified run_command ONLY if workspace fingerprint changed."""
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        if existing is None:
            return None, False
        modified = list(existing.get("modifiedFiles", []))
        new_fp = compute_workspace_fingerprint(workspace_paths, extra_files=modified or None)
        old_fp = existing.get("sourceFingerprint")
        if old_fp is None or new_fp == old_fp:
            return existing, False
        updated = _apply_mutation_to_record(existing, cid, None, workspace_paths, new_fp, step_idx, state_mod.utc_now_iso())
        state_mod._atomic_write_json(task_file, updated)
        return updated, True


def attach_receipt_to_task(
    artifact_directory_path: Any,
    conversation_id: Any,
    receipt_id: str,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Record receipt_id in task_state.json and advance active lifecycle to VALIDATING."""
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        if existing is None:
            existing = build_default_task_state(cid)
            existing["taskId"] = task_id or "task-implicit"
            existing["requiresValidation"] = True
            existing["status"] = "VALIDATING"
        elif existing.get("status") not in TERMINAL_TASK_STATUSES:
            if existing.get("status") in ("IDLE", "PLANNING", "EXECUTING"):
                existing["status"] = "VALIDATING"
            existing["requiresValidation"] = True
        existing["currentTurnValidationRan"] = True
        receipts = list(existing.get("receiptIds", []))
        if receipt_id not in receipts:
            receipts.append(receipt_id)
            if len(receipts) > 50:
                receipts = receipts[-50:]
        existing["receiptIds"] = receipts
        existing["updatedAt"] = state_mod.utc_now_iso()
        state_mod._atomic_write_json(task_file, existing)
        return existing


def authorize_correction_attempt(
    artifact_directory_path: Any,
    conversation_id: Any,
    failure_signature: str,
) -> tuple[dict[str, Any], bool, str]:
    """Atomically check retry budget & progress and authorize one correction attempt.

    Returns (updated_state, authorized, reason).
    """
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        if existing is None:
            existing = build_default_task_state(cid)
            existing["taskId"] = "task-implicit"
            existing["requiresValidation"] = True

        if existing.get("status") in TERMINAL_TASK_STATUSES:
            return existing, False, f"Task already in terminal status {existing.get('status')}."

        attempts = int(existing.get("correctionAttempts", 0))
        max_attempts = int(existing.get("maxCorrectionAttempts", DEFAULT_MAX_CORRECTIONS))
        if attempts >= max_attempts:
            existing["status"] = "ESCALATED"
            existing["terminalOutcome"] = "RETRY_BUDGET_EXHAUSTED"
            existing["updatedAt"] = state_mod.utc_now_iso()
            state_mod._atomic_write_json(task_file, existing)
            return existing, False, f"Correction budget exhausted ({attempts}/{max_attempts})."

        # Detect repeated identical failure without meaningful change.
        last_sig = existing.get("lastFailureSignature")
        rep_count = int(existing.get("repeatedFailureCount", 0))
        if last_sig and last_sig == failure_signature:
            rep_count += 1
        else:
            rep_count = 1

        if rep_count >= 3 and attempts >= 2:
            existing["repeatedFailureCount"] = rep_count
            existing["status"] = "ESCALATED"
            existing["terminalOutcome"] = "NO_PROGRESS_REPEATED_FAILURE"
            existing["updatedAt"] = state_mod.utc_now_iso()
            state_mod._atomic_write_json(task_file, existing)
            return existing, False, "Same failure persisted repeatedly without meaningful progress."

        existing["correctionAttempts"] = attempts + 1
        existing["lastFailureSignature"] = failure_signature
        existing["repeatedFailureCount"] = rep_count
        existing["status"] = "CORRECTING"
        existing["updatedAt"] = state_mod.utc_now_iso()
        state_mod._atomic_write_json(task_file, existing)
        return existing, True, f"Authorized correction attempt {attempts + 1} of {max_attempts}."


def cancel_unfinished_task(
    artifact_directory_path: Any,
    conversation_id: Any,
    outcome: str = "HARNESS_DEACTIVATED",
) -> dict[str, Any] | None:
    """Cancel ONLY an unfinished task on deactivation; preserve completed terminal or plain IDLE tasks."""
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        if existing is None:
            return None
        status = existing.get("status")
        if status in TERMINAL_TASK_STATUSES:
            return existing
        has_pending_obligation = bool(
            status in UNFINISHED_VALIDATION_STATUSES
            or existing.get("requiresValidation")
            or existing.get("currentTurnMutated")
            or existing.get("receiptIds")
        )
        if not has_pending_obligation:
            return existing
        existing["status"] = "CANCELLED"
        existing["terminalOutcome"] = outcome
        existing["updatedAt"] = state_mod.utc_now_iso()
        state_mod._atomic_write_json(task_file, existing)
        return existing


def set_task_terminal(
    artifact_directory_path: Any,
    conversation_id: Any,
    status: str,
    outcome: str,
) -> dict[str, Any]:
    """Transition task_state.json to a terminal status atomically."""
    if status not in VALID_TASK_STATUSES:
        raise ValueError(f"Unsupported task status: {status}")
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        if existing is None:
            existing = build_default_task_state(cid)
        existing["status"] = status
        existing["terminalOutcome"] = outcome
        existing["updatedAt"] = state_mod.utc_now_iso()
        state_mod._atomic_write_json(task_file, existing)
        return existing


def mark_memory_admitted(
    artifact_directory_path: Any,
    conversation_id: Any,
    task_id: str | None,
) -> bool:
    """Record idempotent Phase 4 memory admission completion for task_id."""
    if not task_id:
        return False
    cid = state_mod.validate_conversation_id(conversation_id)
    _, task_file, lock_file = _resolve_task_paths(artifact_directory_path, cid)

    with state_mod._state_lock(lock_file):
        existing = _read_existing_task_state(task_file, cid)
        if existing is None or existing.get("taskId") != task_id:
            return False
        if existing.get("memoryAdmittedTaskId") == task_id:
            return False
        existing["memoryAdmittedTaskId"] = task_id
        existing["updatedAt"] = state_mod.utc_now_iso()
        state_mod._atomic_write_json(task_file, existing)
        return True
