"""Deterministic acceptance gate evaluating receipts against task criteria.

Outcomes:
  - VERIFIED: All required machine-verifiable checks have fresh passing receipts.
  - CORRECTION_REQUIRED: A retryable failure or missing/stale validation can be corrected within budget.
  - BLOCKED: Missing tool, governance denial, or non-retryable environmental blocker.
  - ESCALATED: Correction budget exhausted or repeated identical failure with no progress.
  - UNVERIFIED: Missing, stale, incomplete, or corrupted evidence when continuation is disallowed.
"""

from __future__ import annotations

from typing import Any

import receipts as receipts_mod
import sensor_runner as sensor_mod


def evaluate_acceptance(
    *,
    task_state: dict[str, Any],
    receipts: list[dict[str, Any]],
    corrupted_receipts: list[str],
    conversation_id: str,
    working_directory: str | None,
    current_source_fingerprint: str | None,
    allow_correction: bool = True,
) -> dict[str, Any]:
    """Evaluate task completion readiness from structured receipts and task state."""
    task_id = task_state.get("taskId") or "task-implicit"
    requires_validation = bool(task_state.get("requiresValidation"))
    modified_files = task_state.get("modifiedFiles") or []
    criteria = task_state.get("acceptanceCriteria") or []
    selected_sensors = task_state.get("selectedSensors") or []
    baseline_failures = set(task_state.get("baselineFailures") or [])
    attempts = int(task_state.get("correctionAttempts", 0))
    max_attempts = int(task_state.get("maxCorrectionAttempts", 3))

    human_review_pending = [
        c.get("id") or c.get("description", "human-review")
        for c in criteria
        if isinstance(c, dict) and not c.get("machineVerifiable", True)
    ]

    # Exempt non-mutating, read-only tasks ONLY when no validation, edits, or receipts exist.
    explicit_validation = bool(task_state.get("currentTurnExplicitValidation"))
    validation_ran = bool(task_state.get("currentTurnValidationRan"))
    if (
        not requires_validation
        and not modified_files
        and not explicit_validation
        and not validation_ran
        and not receipts
        and not corrupted_receipts
    ):
        return {
            "outcome": "VERIFIED",
            "reason": "Read-only or non-validation task requires no automated sensor receipts.",
            "humanReviewPending": human_review_pending,
            "passedSensors": [],
            "failedSensors": [],
            "missingSensors": [],
            "staleSensors": [],
            "blockedSensors": [],
            "failureSignature": None,
        }

    if corrupted_receipts:
        return {
            "outcome": "ESCALATED" if attempts >= max_attempts else ("CORRECTION_REQUIRED" if allow_correction else "UNVERIFIED"),
            "reason": f"Corrupted receipt file(s) detected: {', '.join(corrupted_receipts[:5])}.",
            "humanReviewPending": human_review_pending,
            "passedSensors": [],
            "failedSensors": [],
            "missingSensors": list(selected_sensors),
            "staleSensors": [],
            "blockedSensors": [],
            "failureSignature": "corrupted_receipts",
        }

    # Index latest receipt per sensorId in deterministic chronological order.
    ordered_receipts = sorted(
        receipts,
        key=lambda r: (
            int(r.get("attemptNumber", 0)) if isinstance(r.get("attemptNumber"), int) else 0,
            int(r.get("completedAtNs", 0)) if isinstance(r.get("completedAtNs"), int) else 0,
            str(r.get("completedAt", "")),
        ),
    )
    latest_by_sensor: dict[str, tuple[dict[str, Any], str, str]] = {}
    for rcpt in ordered_receipts:
        sid = str(rcpt.get("sensorId", "unknown"))
        eff_status, eff_reason = receipts_mod.validate_receipt(
            rcpt,
            expected_conversation_id=conversation_id,
            expected_task_id=task_id,
            expected_working_directory=working_directory,
            current_source_fingerprint=current_source_fingerprint,
            expected_attempt=attempts,
            require_trusted_provenance=True,
        )
        latest_by_sensor[sid] = (rcpt, eff_status, eff_reason)

    passed_sensors: list[str] = []
    failed_sensors: list[dict[str, Any]] = []
    stale_sensors: list[str] = []
    blocked_sensors: list[dict[str, Any]] = []
    missing_sensors: list[str] = []

    for sid, (rcpt, eff_status, eff_reason) in latest_by_sensor.items():
        if eff_status == "PASS":
            passed_sensors.append(sid)
        elif eff_status == "STALE":
            stale_sensors.append(sid)
        elif eff_status == "BLOCKED":
            blocked_sensors.append({"sensorId": sid, "reason": eff_reason, "output": rcpt.get("outputSummary", "")})
        elif eff_status in ("FAIL", "ERROR", "TIMEOUT", "SKIPPED", "UNVERIFIED"):
            fclass = rcpt.get("failureClassification") or "implementation_defect"
            if sid in baseline_failures and fclass == "implementation_defect":
                # Pre-existing failure tracked in baseline; still report, don't misattribute as regression.
                blocked_sensors.append({"sensorId": sid, "reason": "Pre-existing baseline failure.", "output": rcpt.get("outputSummary", "")})
            elif eff_status in ("SKIPPED", "UNVERIFIED"):
                failed_sensors.append({
                    "sensorId": sid,
                    "status": eff_status,
                    "classification": fclass,
                    "reason": eff_reason,
                    "output": rcpt.get("outputSummary", ""),
                    "digest": str(rcpt.get("outputDigest", ""))[:8],
                })
            elif fclass not in sensor_mod.RETRYABLE_FAILURES:
                blocked_sensors.append({"sensorId": sid, "reason": f"{fclass}: {rcpt.get('outputSummary', '')}", "classification": fclass})
            else:
                failed_sensors.append({
                    "sensorId": sid,
                    "status": eff_status,
                    "classification": fclass,
                    "reason": eff_reason,
                    "output": rcpt.get("outputSummary", ""),
                    "digest": str(rcpt.get("outputDigest", ""))[:8],
                })

    required_sensors = list(selected_sensors)
    unsatisfied_criteria: list[str] = []
    for crit in criteria:
        if not isinstance(crit, dict) or not crit.get("machineVerifiable", True):
            continue
        if crit.get("satisfied") is False:
            unsatisfied_criteria.append(str(crit.get("id") or crit.get("description") or "unsatisfied-criterion"))
        crit_sid = crit.get("sensorId")
        if isinstance(crit_sid, str) and crit_sid.strip() and crit_sid not in required_sensors:
            required_sensors.append(crit_sid)
        for req_s in crit.get("requiredSensors") or []:
            if isinstance(req_s, str) and req_s.strip() and req_s not in required_sensors:
                required_sensors.append(req_s)

    for req_sid in required_sensors:
        if req_sid not in latest_by_sensor:
            missing_sensors.append(req_sid)

    # If no specific required_sensors list was populated yet, require at least one fresh PASS receipt.
    if not required_sensors and not passed_sensors and not failed_sensors and not blocked_sensors and not unsatisfied_criteria:
        if stale_sensors:
            missing_desc = f"Validation receipts became STALE after edits ({', '.join(stale_sensors)})."
            sig = f"stale:{','.join(sorted(stale_sensors))}"
        elif modified_files:
            missing_desc = "Workspace files were modified without a fresh passing validation receipt."
            sig = "missing:any_validation"
        else:
            missing_desc = "Task requires validation evidence but no fresh passing sensor receipt was recorded."
            sig = "missing:required_validation"

        if attempts >= max_attempts:
            return {
                "outcome": "ESCALATED",
                "reason": f"{missing_desc} Correction budget exhausted ({attempts}/{max_attempts}).",
                "humanReviewPending": human_review_pending,
                "passedSensors": passed_sensors,
                "failedSensors": failed_sensors,
                "missingSensors": missing_sensors,
                "staleSensors": stale_sensors,
                "blockedSensors": blocked_sensors,
                "failureSignature": sig,
            }
        return {
            "outcome": "CORRECTION_REQUIRED" if allow_correction else "UNVERIFIED",
            "reason": missing_desc,
            "humanReviewPending": human_review_pending,
            "passedSensors": passed_sensors,
            "failedSensors": failed_sensors,
            "missingSensors": missing_sensors,
            "staleSensors": stale_sensors,
            "blockedSensors": blocked_sensors,
            "failureSignature": sig,
        }

    # Non-retryable blockers take precedence over blind retries.
    if blocked_sensors and not failed_sensors:
        reasons = "; ".join(f"{b['sensorId']}: {b['reason']}" for b in blocked_sensors[:3])
        return {
            "outcome": "BLOCKED",
            "reason": f"Required validation blocked or unavailable: {reasons}",
            "humanReviewPending": human_review_pending,
            "passedSensors": passed_sensors,
            "failedSensors": failed_sensors,
            "missingSensors": missing_sensors,
            "staleSensors": stale_sensors,
            "blockedSensors": blocked_sensors,
            "failureSignature": "blocked",
        }

    # Any failed, missing, stale required sensors, or unsatisfied machine-verifiable criteria?
    if failed_sensors or missing_sensors or stale_sensors or unsatisfied_criteria:
        parts: list[str] = []
        sig_items: list[str] = []
        if failed_sensors:
            for f in failed_sensors[:3]:
                parts.append(f"{f['sensorId']} ({f['status']}/{f['classification']}): {f['output'][:240]}")
                sig_items.append(f"{f['sensorId']}:{f['status']}:{f['classification']}:{f.get('digest', '')}")
        if missing_sensors:
            parts.append(f"Missing receipts: {', '.join(missing_sensors)}")
            sig_items.append(f"missing:{','.join(sorted(missing_sensors))}")
        if stale_sensors:
            parts.append(f"Stale receipts after source edit: {', '.join(stale_sensors)}")
            sig_items.append(f"stale:{','.join(sorted(stale_sensors))}")
        if unsatisfied_criteria:
            parts.append(f"Unsatisfied acceptance criteria: {', '.join(unsatisfied_criteria)}")
            sig_items.append(f"criteria:{','.join(sorted(unsatisfied_criteria))}")

        summary = " | ".join(parts)
        sig = "|".join(sig_items)

        if attempts >= max_attempts:
            return {
                "outcome": "ESCALATED",
                "reason": f"Validation failed and correction budget is exhausted ({attempts}/{max_attempts}): {summary}",
                "humanReviewPending": human_review_pending,
                "passedSensors": passed_sensors,
                "failedSensors": failed_sensors,
                "missingSensors": missing_sensors,
                "staleSensors": stale_sensors,
                "blockedSensors": blocked_sensors,
                "failureSignature": sig,
            }

        return {
            "outcome": "CORRECTION_REQUIRED" if allow_correction else "UNVERIFIED",
            "reason": summary,
            "humanReviewPending": human_review_pending,
            "passedSensors": passed_sensors,
            "failedSensors": failed_sensors,
            "missingSensors": missing_sensors,
            "staleSensors": stale_sensors,
            "blockedSensors": blocked_sensors,
            "failureSignature": sig,
        }

    # All required machine-verifiable checks have fresh passing receipts.
    if passed_sensors:
        note = (
            f" Human-review items remain outstanding: {', '.join(human_review_pending)}."
            if human_review_pending
            else ""
        )
        return {
            "outcome": "VERIFIED",
            "reason": f"Verified fresh passing receipts for: {', '.join(passed_sensors)}.{note}",
            "humanReviewPending": human_review_pending,
            "passedSensors": passed_sensors,
            "failedSensors": failed_sensors,
            "missingSensors": [],
            "staleSensors": [],
            "blockedSensors": [],
            "failureSignature": None,
        }

    return {
        "outcome": "UNVERIFIED",
        "reason": "No passing verification receipts found.",
        "humanReviewPending": human_review_pending,
        "passedSensors": [],
        "failedSensors": [],
        "missingSensors": missing_sensors,
        "staleSensors": stale_sensors,
        "blockedSensors": blocked_sensors,
        "failureSignature": "unverified:empty",
    }
