"""Task-scoped verification receipt creation, sanitization, and integrity checks.

Receipts are stored under:
    <artifactDirectoryPath>/harness/receipts/<receiptId>.json

Note on provenance: PreToolUse denies direct agent writes to <artifactDirectoryPath>/harness/,
so receipts produced by PostToolUse (`provenance: "post_tool_use_hook"`) carry trusted
Antigravity runtime tool-result provenance. Receipts written outside hook provenance
are explicitly classified as untrusted/unverified.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any

import state as state_mod

RECEIPT_SCHEMA_VERSION = 1
VALID_RECEIPT_STATUSES = frozenset(
    {"PASS", "FAIL", "ERROR", "TIMEOUT", "BLOCKED", "SKIPPED", "UNVERIFIED", "STALE"}
)
TRUSTED_PROVENANCE = frozenset({"post_tool_use_hook", "sensor_runner"})

_DEFAULT_REDACTION_PATTERNS = (
    r"AIza[0-9A-Za-z_-]{20,}",
    r"sk-[0-9A-Za-z]{16,}",
    r"ghp_[0-9A-Za-z]{20,}",
    r"xox[baprs]-[0-9A-Za-z-]{10,}",
    r"(?i)bearer\s+[0-9A-Za-z._-]{16,}",
    r"(?i)(?:api[_-]?key|token|secret|password|csrf)\s*[=:]\s*['\"]?[^\s'\"]{6,}",
)


class ReceiptError(state_mod.StateError):
    """Raised when receipt paths or records fail validation."""


def _resolve_receipts_dir(artifact_directory_path: Any, conversation_id: Any) -> Path:
    paths = state_mod.resolve_state_paths(artifact_directory_path, conversation_id)
    receipts_dir = paths.harness_dir / "receipts"
    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    if receipts_dir.is_symlink() or is_junction(receipts_dir):
        raise state_mod.StatePathError("Refusing symlinked or junctioned receipts directory.")
    return receipts_dir


_COMPILED_REDACTION_CACHE: dict[tuple[str, ...], list[re.Pattern[str]]] = {}


def sanitize_output(
    text: str,
    redaction_patterns: list[str] | tuple[str, ...] = _DEFAULT_REDACTION_PATTERNS,
    max_bytes: int = 2048,
) -> str:
    """Redact potential credentials and bound output excerpt length."""
    cleaned = text or ""
    key = tuple(redaction_patterns)
    compiled = _COMPILED_REDACTION_CACHE.get(key)
    if compiled is None:
        compiled = []
        for pat in key:
            try:
                compiled.append(re.compile(pat))
            except re.error:
                continue
        _COMPILED_REDACTION_CACHE[key] = compiled
    for rx in compiled:
        cleaned = rx.sub("[REDACTED]", cleaned)
    encoded = cleaned.encode("utf-8", errors="replace")
    if len(encoded) > max_bytes:
        truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
        return truncated + "\n...[TRUNCATED]"
    return cleaned


def parse_test_counts(output: str) -> dict[str, int | None]:
    """Extract structured test counts from unittest, pytest, or JS test output when present."""
    counts: dict[str, int | None] = {
        "passed": None,
        "failed": None,
        "errors": None,
        "skipped": None,
        "total": None,
    }
    if not output:
        return counts

    # Python unittest: "Ran 44 tests in 8.643s"
    m_ut = re.search(r"Ran\s+(\d+)\s+tests?\s+in\s+", output)
    if m_ut:
        total = int(m_ut.group(1))
        failed = 0
        errors = 0
        skipped = 0
        m_fail = re.search(r"failures=(\d+)", output)
        m_err = re.search(r"errors=(\d+)", output)
        m_skip = re.search(r"skipped=(\d+)", output)
        if m_fail:
            failed = int(m_fail.group(1))
        if m_err:
            errors = int(m_err.group(1))
        if m_skip:
            skipped = int(m_skip.group(1))
        counts["total"] = total
        counts["failed"] = failed
        counts["errors"] = errors
        counts["skipped"] = skipped
        counts["passed"] = max(0, total - failed - errors - skipped)
        return counts

    # pytest summary: "5 passed, 1 failed, 2 skipped"
    m_pt_passed = re.search(r"(\d+)\s+passed", output)
    m_pt_failed = re.search(r"(\d+)\s+failed", output)
    m_pt_error = re.search(r"(\d+)\s+errors?", output)
    m_pt_skipped = re.search(r"(\d+)\s+skipped", output)
    if any((m_pt_passed, m_pt_failed, m_pt_error, m_pt_skipped)):
        p = int(m_pt_passed.group(1)) if m_pt_passed else 0
        f = int(m_pt_failed.group(1)) if m_pt_failed else 0
        e = int(m_pt_error.group(1)) if m_pt_error else 0
        s = int(m_pt_skipped.group(1)) if m_pt_skipped else 0
        counts["passed"] = p
        counts["failed"] = f
        counts["errors"] = e
        counts["skipped"] = s
        counts["total"] = p + f + e + s
        return counts

    # Jest/Vitest: "Tests:  3 failed, 12 passed, 15 total" or "Tests  12 passed (12)"
    m_js = re.search(r"Tests:\s+(?:(\d+)\s+failed,\s*)?(?:(\d+)\s+skipped,\s*)?(\d+)\s+passed,\s*(\d+)\s+total", output)
    if m_js:
        f = int(m_js.group(1) or 0)
        s = int(m_js.group(2) or 0)
        p = int(m_js.group(3))
        t = int(m_js.group(4))
        counts["passed"] = p
        counts["failed"] = f
        counts["errors"] = 0
        counts["skipped"] = s
        counts["total"] = t
        return counts

    return counts


def detect_incomplete_validation(status: str, output: str, test_counts: dict[str, int | None]) -> tuple[str, str | None]:
    """Detect zero-test or all-skipped runs that must not be treated as PASS."""
    if status not in ("PASS", "FAIL"):
        return status, None

    total = test_counts.get("total")
    passed = test_counts.get("passed")
    skipped = test_counts.get("skipped")
    failed = test_counts.get("failed") or 0
    errors = test_counts.get("errors") or 0

    if total == 0 and failed == 0 and errors == 0:
        return "UNVERIFIED", "Zero tests executed (total=0)."

    for pat in (r"Ran 0 tests", r"collected 0 items", r"no tests ran", r"No test files found"):
        if failed == 0 and errors == 0 and re.search(pat, output, flags=re.IGNORECASE):
            return "UNVERIFIED", "Test runner reported zero executed tests."

    if status == "PASS" and total is not None and passed == 0 and isinstance(skipped, int) and skipped > 0:
        return "SKIPPED", f"All {skipped} tests were skipped."

    return status, None


def create_receipt(
    *,
    conversation_id: str,
    task_id: str,
    user_turn_key: str | None,
    sensor_id: str,
    sensor_category: str,
    command: str,
    working_directory: str,
    target_scope: list[str],
    started_at: str,
    completed_at: str,
    duration_ms: float,
    exit_code: int | None,
    status: str,
    output_text: str,
    source_fingerprint: str,
    attempt_number: int,
    failure_classification: str | None,
    provenance: str,
    criterion_ids: list[str] | None = None,
    redaction_patterns: list[str] | tuple[str, ...] = _DEFAULT_REDACTION_PATTERNS,
) -> dict[str, Any]:
    """Create a validated, sanitized, bounded verification receipt dictionary."""
    state_mod.validate_conversation_id(conversation_id)
    if status not in VALID_RECEIPT_STATUSES:
        raise ReceiptError(f"Invalid receipt status: {status}")

    sanitized = sanitize_output(output_text, redaction_patterns=redaction_patterns, max_bytes=2048)
    counts = parse_test_counts(output_text)
    effective_status, incomplete_note = detect_incomplete_validation(status, output_text, counts)
    if incomplete_note and not failure_classification:
        failure_classification = "test_infrastructure_failure"

    completed_ns = time.time_ns()
    digest = hashlib.sha256((output_text or "").encode("utf-8", errors="replace")).hexdigest()
    rid_seed = f"{conversation_id}:{task_id}:{sensor_id}:{completed_ns}:{digest[:12]}"
    receipt_id = "rcpt-" + hashlib.sha256(rid_seed.encode("utf-8")).hexdigest()[:14]

    canonical_wd = str(Path(working_directory).resolve(strict=False)) if working_directory else ""
    summary = sanitized if not incomplete_note else f"{incomplete_note}\n{sanitized}".strip()

    return {
        "schemaVersion": RECEIPT_SCHEMA_VERSION,
        "receiptId": receipt_id,
        "conversationId": conversation_id,
        "taskId": task_id,
        "userTurnKey": user_turn_key,
        "sensorId": sensor_id,
        "sensorCategory": sensor_category,
        "command": command,
        "workingDirectory": canonical_wd,
        "targetScope": list(target_scope),
        "startedAt": started_at,
        "completedAt": completed_at,
        "completedAtNs": completed_ns,
        "durationMs": round(float(duration_ms), 2),
        "exitCode": exit_code,
        "status": effective_status,
        "testCounts": counts,
        "outputSummary": summary,
        "outputDigest": digest,
        "sourceFingerprint": source_fingerprint,
        "attemptNumber": attempt_number,
        "failureClassification": failure_classification,
        "provenance": provenance,
        "criterionIds": list(criterion_ids or []),
    }


def save_receipt(
    artifact_directory_path: Any,
    conversation_id: Any,
    receipt: dict[str, Any],
    max_receipts_per_task: int = 50,
    max_receipt_bytes: int = 8192,
) -> Path:
    """Atomically persist a verification receipt under harness/receipts/."""
    cid = state_mod.validate_conversation_id(conversation_id)
    receipts_dir = _resolve_receipts_dir(artifact_directory_path, cid)
    receipt_id = receipt.get("receiptId")
    if not isinstance(receipt_id, str) or not re.fullmatch(r"rcpt-[0-9a-f]{14}", receipt_id):
        raise ReceiptError("Invalid receiptId format.")

    target = receipts_dir / f"{receipt_id}.json"
    serialized = json.dumps(receipt, indent=2, sort_keys=True)
    if len(serialized.encode("utf-8")) > max_receipt_bytes:
        trimmed = dict(receipt)
        trimmed["outputSummary"] = sanitize_output(str(receipt.get("outputSummary", "")), max_bytes=512)
        receipt = trimmed

    receipts_dir.mkdir(parents=True, exist_ok=True)
    # Enforce per-task storage cap by pruning oldest receipts for the same taskId if needed.
    task_id = receipt.get("taskId")
    existing_for_task: list[tuple[float, Path]] = []
    for p in receipts_dir.glob("rcpt-*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("taskId") == task_id:
                existing_for_task.append((p.stat().st_mtime, p))
        except (OSError, json.JSONDecodeError):
            continue
    if len(existing_for_task) >= max_receipts_per_task:
        existing_for_task.sort(key=lambda item: item[0])
        for _, old_p in existing_for_task[: len(existing_for_task) - max_receipts_per_task + 1]:
            try:
                old_p.unlink()
            except OSError:
                pass

    state_mod._atomic_write_json(target, receipt)
    return target


def load_task_receipts(
    artifact_directory_path: Any,
    conversation_id: Any,
    task_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Load receipts from harness/receipts/, returning (valid_records, corrupted_filenames)."""
    cid = state_mod.validate_conversation_id(conversation_id)
    receipts_dir = _resolve_receipts_dir(artifact_directory_path, cid)
    if not receipts_dir.exists():
        return [], []

    records: list[dict[str, Any]] = []
    corrupted: list[str] = []
    for p in sorted(receipts_dir.glob("rcpt-*.json")):
        if p.is_symlink():
            corrupted.append(p.name)
            continue
        try:
            parsed = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            corrupted.append(p.name)
            continue
        if not isinstance(parsed, dict):
            corrupted.append(p.name)
            continue
        if task_id is not None and parsed.get("taskId") != task_id:
            continue
        records.append(parsed)

    records.sort(
        key=lambda r: (
            int(r.get("attemptNumber", 0)) if isinstance(r.get("attemptNumber"), int) else 0,
            int(r.get("completedAtNs", 0)) if isinstance(r.get("completedAtNs"), int) else 0,
            str(r.get("completedAt", "")),
        )
    )
    return records, corrupted


def validate_receipt(
    receipt: Any,
    *,
    expected_conversation_id: str,
    expected_task_id: str,
    expected_working_directory: str | None,
    current_source_fingerprint: str | None,
    expected_attempt: int | None = None,
    require_trusted_provenance: bool = True,
) -> tuple[str, str]:
    """Validate receipt binding, freshness, and provenance.

    Returns (effective_status, reason). Never collapses invalid/stale/missing into PASS.
    """
    if not isinstance(receipt, dict):
        return "UNVERIFIED", "Receipt is not a JSON object."

    required = (
        "schemaVersion",
        "receiptId",
        "conversationId",
        "taskId",
        "sensorId",
        "status",
        "workingDirectory",
        "sourceFingerprint",
        "attemptNumber",
        "provenance",
    )
    for field in required:
        if field not in receipt:
            return "UNVERIFIED", f"Receipt missing required field '{field}'."

    if receipt.get("schemaVersion") != RECEIPT_SCHEMA_VERSION:
        return "UNVERIFIED", "Unsupported receipt schemaVersion."

    status = receipt.get("status")
    if status not in VALID_RECEIPT_STATUSES:
        return "UNVERIFIED", f"Invalid receipt status '{status}'."

    if receipt.get("conversationId") != expected_conversation_id:
        return "UNVERIFIED", "Receipt belongs to a different conversationId."

    if receipt.get("taskId") != expected_task_id:
        return "UNVERIFIED", "Receipt belongs to a different taskId."

    if expected_working_directory:
        exp_wd = os.path.normcase(str(Path(expected_working_directory).resolve(strict=False)))
        got_wd = os.path.normcase(str(Path(str(receipt.get("workingDirectory", ""))).resolve(strict=False)))
        if exp_wd != got_wd:
            return "UNVERIFIED", "Receipt workingDirectory does not match current workspace."

    if require_trusted_provenance and receipt.get("provenance") not in TRUSTED_PROVENANCE:
        return "UNVERIFIED", f"Untrusted receipt provenance '{receipt.get('provenance')}'."

    if expected_attempt is not None:
        att = receipt.get("attemptNumber")
        if type(att) is not int or att < expected_attempt:
            return "STALE", f"Receipt is from attempt {att} (current attempt {expected_attempt})."

    if current_source_fingerprint and receipt.get("sourceFingerprint") != current_source_fingerprint:
        return "STALE", "Source files changed after this verification receipt was generated."

    return str(status), "Receipt validated."
