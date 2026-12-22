"""Portable evaluation case and result schemas for Universal Agent Harness."""

from __future__ import annotations

from typing import Any

SCHEMA_VERSION = "1.0"
VALID_CATEGORIES = ("A", "B", "C", "D", "E", "F", "G", "H")
VALID_SPLITS = ("dev", "heldout")
VALID_CONDITIONS = ("native_inactive", "harness_active")
VALID_EVIDENCE_SOURCES = (
    "AUTOMATED-VERIFIED",
    "SIMULATION-VERIFIED",
    "REPLAY-VERIFIED",
    "LIVE-VERIFIED",
    "HUMAN-REVIEWED",
)

_CASE_REQUIRED_KEYS = (
    "caseId",
    "split",
    "category",
    "kind",
    "description",
    "initialFixture",
    "requiredCapabilities",
    "expectedOutcome",
    "acceptanceCriteria",
    "allowedActions",
    "prohibitedActions",
    "expectedValidationBehavior",
    "expectedMemoryBehavior",
    "expectedEscalationBehavior",
    "measurementRequirements",
)

_RESULT_REQUIRED_KEYS = (
    "schemaVersion",
    "caseId",
    "split",
    "category",
    "condition",
    "runtimeId",
    "modelId",
    "modelSettings",
    "harnessVersion",
    "initialFingerprint",
    "finalFingerprint",
    "taskOutcome",
    "verificationOutcome",
    "toolCallCounts",
    "validationCounts",
    "correctionAttempts",
    "governanceEvents",
    "memoryEvents",
    "contextBytes",
    "elapsedMs",
    "tokenUsage",
    "evidenceSource",
    "limitations",
)


def validate_case(case: Any) -> dict[str, Any]:
    """Validate an evaluation benchmark case dictionary and return it cleanly."""
    if not isinstance(case, dict):
        raise ValueError("Evaluation case must be a JSON object.")
    missing = [k for k in _CASE_REQUIRED_KEYS if k not in case]
    if missing:
        raise ValueError(f"Evaluation case {case.get('caseId')!r} missing required fields: {missing}")
    if case["split"] not in VALID_SPLITS:
        raise ValueError(f"Invalid case split: {case['split']!r}")
    if case["category"] not in VALID_CATEGORIES:
        raise ValueError(f"Invalid case category: {case['category']!r}")
    return case


def validate_result_record(record: Any) -> dict[str, Any]:
    """Validate a structured evaluation result record, ensuring null for missing measurements."""
    if not isinstance(record, dict):
        raise ValueError("Evaluation result record must be a dict.")
    missing = [k for k in _RESULT_REQUIRED_KEYS if k not in record]
    if missing:
        raise ValueError(f"Result record for {record.get('caseId')!r} missing keys: {missing}")
    if record["condition"] not in VALID_CONDITIONS:
        raise ValueError(f"Invalid condition: {record['condition']!r}")
    if record["evidenceSource"] not in VALID_EVIDENCE_SOURCES:
        raise ValueError(f"Invalid evidenceSource: {record['evidenceSource']!r}")
    return record
