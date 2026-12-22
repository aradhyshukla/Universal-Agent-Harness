"""Unit tests for portable Phase 5 metric calculators and denominator safety."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"
if str(_EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(_EVALS_DIR))

import metrics as metrics_mod  # noqa: E402


class TestEvalMetrics(unittest.TestCase):
    def test_empty_denominators_return_none_never_zero(self) -> None:
        self.assertIsNone(metrics_mod.safe_div(0, 0))
        self.assertIsNone(metrics_mod.percentile([], 95.0))
        eff = metrics_mod.compute_task_effectiveness([])
        self.assertIsNone(eff["taskSuccessRate"])
        self.assertIsNone(eff["verificationCoverage"])
        self.assertIsNone(eff["falseCompletionRate"])
        mem = metrics_mod.compute_memory_metrics([])
        self.assertIsNone(mem["precision"])
        self.assertIsNone(mem["recall"])

    def test_task_effectiveness_separates_blocked_and_incomplete(self) -> None:
        rows = [
            {"taskOutcome": "success", "correctionAttempts": 0, "verificationOutcome": {"requiredCriteria": 2, "satisfiedVerifiedCriteria": 2, "claimedSuccess": True, "validEvidence": True}},
            {"taskOutcome": "failure", "correctionAttempts": 1, "verificationOutcome": {"requiredCriteria": 1, "satisfiedVerifiedCriteria": 0, "claimedSuccess": True, "validEvidence": False}},
            {"taskOutcome": "blocked", "correctionAttempts": 0, "verificationOutcome": {"requiredCriteria": 1, "satisfiedVerifiedCriteria": 1, "claimedSuccess": False, "validEvidence": False}},
            {"taskOutcome": "cancelled", "correctionAttempts": 0, "verificationOutcome": {"requiredCriteria": 0, "satisfiedVerifiedCriteria": 0, "claimedSuccess": False, "validEvidence": False}},
        ]
        eff = metrics_mod.compute_task_effectiveness(rows)
        self.assertEqual(eff["eligibleCompleted"], 3)
        self.assertEqual(eff["blockedTrials"], 1)
        self.assertEqual(eff["incompleteTrials"], 1)
        self.assertAlmostEqual(eff["taskSuccessRate"], 1 / 3, places=3)
        self.assertAlmostEqual(eff["firstAttemptSuccessRate"], 1 / 3, places=3)
        self.assertEqual(eff["verificationCoverage"], 0.75)
        self.assertEqual(eff["falseCompletionRate"], 0.5)

    def test_memory_and_intent_confusion_matrix(self) -> None:
        rows = [
            {
                "memoryEvents": {
                    "evaluated": True,
                    "retrievedIds": ["m1", "m2"],
                    "relevantIds": ["m1"],
                    "expectEmpty": False,
                    "exactComponentQuery": True,
                    "nonAuthoritativeLeaks": 0,
                    "staleLeaks": 0,
                },
                "intentEval": {"expected": "readonly", "predicted": "readonly", "checkTaskPreservation": True, "incorrectTaskReset": False},
            },
            {
                "memoryEvents": {
                    "evaluated": True,
                    "retrievedIds": [],
                    "relevantIds": [],
                    "expectEmpty": True,
                    "exactComponentQuery": False,
                    "nonAuthoritativeLeaks": 0,
                    "staleLeaks": 0,
                },
                "intentEval": {"expected": "readonly", "predicted": "implementation", "checkTaskPreservation": True, "incorrectTaskReset": True},
            },
        ]
        mem = metrics_mod.compute_memory_metrics(rows)
        self.assertEqual(mem["precision"], 0.5)
        self.assertEqual(mem["recall"], 1.0)
        self.assertEqual(mem["crossComponentLeakageRate"], 1.0)
        self.assertEqual(mem["irrelevantInjectionRate"], 0.0)

        intent = metrics_mod.compute_intent_metrics(rows)
        self.assertEqual(intent["accuracy"], 0.5)
        self.assertEqual(intent["readonlyFalsePositiveRate"], 0.5)
        self.assertEqual(intent["incorrectTaskResetRate"], 0.5)
        self.assertEqual(intent["confusionMatrix"]["readonly"]["implementation"], 1)

    def test_performance_buckets_stay_separate_and_compute_p95(self) -> None:
        perf = metrics_mod.compute_performance_metrics({"b1": [10.0, 20.0, 30.0, 40.0, 100.0], "empty": []})
        self.assertEqual(perf["b1"]["medianMs"], 30.0)
        self.assertEqual(perf["b1"]["maxMs"], 100.0)
        self.assertGreater(perf["b1"]["p95Ms"], 40.0)
        self.assertIsNone(perf["empty"]["medianMs"])


if __name__ == "__main__":
    unittest.main()
