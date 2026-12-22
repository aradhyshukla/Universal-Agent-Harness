"""Tests for reproducible evaluation runner and isolated Antigravity host adapter."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"
if str(_EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(_EVALS_DIR))

import runner as runner_mod  # noqa: E402
import schema as schema_mod  # noqa: E402


class TestEvalRunner(unittest.TestCase):
    def test_load_and_execute_single_dev_case_without_touching_live_db(self) -> None:
        cases = runner_mod.load_cases("dev")
        self.assertGreaterEqual(len(cases), 16)
        ctx_case = next(c for c in cases if c["caseId"] == "dev-a-trivial-ack")
        rec_a = runner_mod._evaluate_single_case(ctx_case, "native_inactive", "test-rev")
        rec_b = runner_mod._evaluate_single_case(ctx_case, "harness_active", "test-rev")
        self.assertIsNone(rec_a["tokenUsage"])
        self.assertEqual(rec_a["contextBytes"]["totalHarnessBytes"], 0)
        self.assertGreater(rec_b["contextBytes"]["coreBytes"], 0)
        self.assertEqual(rec_b["contextBytes"]["validationBytes"], 0)
        self.assertEqual(rec_b["contextBytes"]["injectedRecordCount"], 0)

    def test_antigravity_transcript_adapter_isolation(self) -> None:
        rec = runner_mod.AntigravityTranscriptAdapter.from_observed_turn(
            case_id="live-ab-sample",
            split="heldout",
            category="C",
            condition="harness_active",
            model_id="Gemini 4 Hydrogen (Low)",
            task_outcome="success",
            required_criteria=1,
            satisfied_criteria=1,
            claimed_success=True,
            valid_evidence=True,
            correction_attempts=1,
            injected_system_message="# Universal Agent Harness — Phase 1 Active Core\n",
            injected_memory_ids=[],
            relevant_memory_ids=[],
            expect_empty_memory=True,
            elapsed_ms=250.0,
        )
        schema_mod.validate_result_record(rec)
        self.assertEqual(rec["evidenceSource"], "LIVE-VERIFIED")
        self.assertIsNone(rec["tokenUsage"])
        self.assertGreater(rec["contextBytes"]["coreBytes"], 0)


if __name__ == "__main__":
    unittest.main()
