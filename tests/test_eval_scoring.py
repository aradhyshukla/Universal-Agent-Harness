"""Unit tests for Phase 5 evaluation schemas, threshold checks, and report formatting."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"
if str(_EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(_EVALS_DIR))

import reporting as reporting_mod  # noqa: E402
import schema as schema_mod  # noqa: E402
import scoring as scoring_mod  # noqa: E402


class TestEvalScoringAndSchema(unittest.TestCase):
    def test_schema_rejects_missing_fields_and_invalid_evidence_source(self) -> None:
        with self.assertRaises(ValueError):
            schema_mod.validate_case({"caseId": "x"})
        with self.assertRaises(ValueError):
            schema_mod.validate_result_record({
                "schemaVersion": "1.0",
                "caseId": "c1",
                "split": "dev",
                "category": "A",
                "condition": "harness_active",
                "runtimeId": "x",
                "modelId": None,
                "modelSettings": None,
                "harnessVersion": "1",
                "initialFingerprint": None,
                "finalFingerprint": None,
                "taskOutcome": "success",
                "verificationOutcome": {},
                "toolCallCounts": None,
                "validationCounts": None,
                "correctionAttempts": 0,
                "governanceEvents": {},
                "memoryEvents": {},
                "contextBytes": {},
                "elapsedMs": 1.0,
                "tokenUsage": None,
                "evidenceSource": "BOGUS_CLASS",
                "limitations": [],
            })

    def test_threshold_scoring_detects_leak_and_latency_regression(self) -> None:
        summary = {
            "governance": {"governanceViolations": 1, "crossProjectLeakageCount": 0},
            "intentClassification": {"evaluatedCases": 5, "accuracy": 0.80, "readonlyFalsePositiveRate": 0.1, "implementationFalseNegativeRate": 0.0, "incorrectTaskResetRate": 0.0},
            "memoryRetrieval": {"evaluatedCases": 3, "precision": 0.5, "recall": 1.0, "staleRecordLeakageRate": 0.0, "nonAuthoritativeLeakageRate": 0.0},
            "contextEfficiency": {"evaluatedTurns": 2, "maxMemoryRecordsBytes": 1200, "maxInjectedRecordCount": 3, "unnecessaryRepeatedInjections": 0},
        }
        lat = {
            "in_process_pre_inv_inactive": {"medianMs": 1.2},
            "in_process_active_retrieval": {"medianMs": 50.0},
        }
        base_lat = {"in_process_active_retrieval": {"medianMs": 30.0}}
        scored = scoring_mod.evaluate_thresholds(summary, lat, baseline_latency=base_lat)
        self.assertFalse(scored["allPassed"])
        by_name = {c["name"]: c["passed"] for c in scored["checks"]}
        self.assertFalse(by_name["governance_zero_violations"])
        self.assertFalse(by_name["intent_classification_accuracy"])
        self.assertFalse(by_name["memory_precision_and_safety"])
        self.assertTrue(by_name["context_memory_caps"])
        self.assertFalse(by_name["hook_latency_bounds"])

        md = reporting_mod.format_comparison_markdown({
            "schemaVersion": "1.0",
            "label": "test",
            "runtimeId": "portable",
            "harnessVersion": "test",
            "splits": {"dev": {"native_inactive": {}, "harness_active": summary, "thresholds": scored}},
        })
        self.assertIn("actual runtime token consumption is `null`", md.lower())


if __name__ == "__main__":
    unittest.main()
