"""Deterministic tests for Phase 3 acceptance gate evaluation."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import acceptance_gate as gate_mod  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


class TestAcceptanceGate(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = str(self.root / "repo")
        Path(self.ws).mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _task(self, **overrides: object) -> dict:
        t = task_mod.build_default_task_state("conv-g")
        t.update({
            "taskId": "task-g1",
            "requiresValidation": True,
            "status": "EXECUTING",
            "selectedSensors": ["py_unittest"],
            "sourceFingerprint": "fp:1:aaa",
            "modifiedFiles": [str(Path(self.ws) / "app.py")],
        })
        t.update(overrides)
        return t

    def _rcpt(self, **overrides: object) -> dict:
        kw = dict(
            conversation_id="conv-g",
            task_id="task-g1",
            user_turn_key="user_step:1:x",
            sensor_id="py_unittest",
            sensor_category="functional",
            command="python -m unittest",
            working_directory=self.ws,
            target_scope=["app.py"],
            started_at="2026-12-05T00:00:00Z",
            completed_at="2026-12-05T00:00:01Z",
            duration_ms=50.0,
            exit_code=0,
            status="PASS",
            output_text="Ran 4 tests in 0.01s\n\nOK",
            source_fingerprint="fp:1:aaa",
            attempt_number=0,
            failure_classification=None,
            provenance="post_tool_use_hook",
        )
        kw.update(overrides)
        return receipts_mod.create_receipt(**kw)

    def test_all_pass_and_human_review_distinction(self) -> None:
        t = self._task(
            acceptanceCriteria=[
                {"id": "AC1", "description": "Unit tests pass", "machineVerifiable": True},
                {"id": "AC2", "description": "Visual alignment looks crisp", "machineVerifiable": False},
            ]
        )
        res = gate_mod.evaluate_acceptance(
            task_state=t,
            receipts=[self._rcpt()],
            corrupted_receipts=[],
            conversation_id="conv-g",
            working_directory=self.ws,
            current_source_fingerprint="fp:1:aaa",
        )
        self.assertEqual(res["outcome"], "VERIFIED")
        self.assertEqual(res["humanReviewPending"], ["AC2"])

    def test_failed_missing_skipped_blocked_stale_and_baseline(self) -> None:
        t = self._task()
        # Failed
        r_fail = self._rcpt(exit_code=1, status="FAIL", output_text="AssertionError", failure_classification="implementation_defect")
        self.assertEqual(
            gate_mod.evaluate_acceptance(
                task_state=t, receipts=[r_fail], corrupted_receipts=[], conversation_id="conv-g",
                working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
            )["outcome"],
            "CORRECTION_REQUIRED",
        )

        # Missing
        self.assertEqual(
            gate_mod.evaluate_acceptance(
                task_state=t, receipts=[], corrupted_receipts=[], conversation_id="conv-g",
                working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
            )["outcome"],
            "CORRECTION_REQUIRED",
        )

        # Skipped
        r_skip = self._rcpt(output_text="Ran 2 tests in 0.01s\n\nOK (skipped=2)")
        self.assertEqual(
            gate_mod.evaluate_acceptance(
                task_state=t, receipts=[r_skip], corrupted_receipts=[], conversation_id="conv-g",
                working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
            )["outcome"],
            "CORRECTION_REQUIRED",
        )

        # Blocked
        r_blk = self._rcpt(exit_code=127, status="BLOCKED", output_text="No module named pytest", failure_classification="missing_dependency_or_tool")
        self.assertEqual(
            gate_mod.evaluate_acceptance(
                task_state=t, receipts=[r_blk], corrupted_receipts=[], conversation_id="conv-g",
                working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
            )["outcome"],
            "BLOCKED",
        )

        # Stale
        self.assertEqual(
            gate_mod.evaluate_acceptance(
                task_state=t, receipts=[self._rcpt()], corrupted_receipts=[], conversation_id="conv-g",
                working_directory=self.ws, current_source_fingerprint="fp:1:bbb", allow_correction=False,
            )["outcome"],
            "UNVERIFIED",
        )

        # Baseline failure isolated
        t_base = self._task(baselineFailures=["py_lint"], selectedSensors=["py_unittest", "py_lint"])
        r_lint_base = self._rcpt(
            sensor_id="py_lint", exit_code=1, status="FAIL",
            output_text="pre-existing lint warning", failure_classification="implementation_defect",
        )
        res_base = gate_mod.evaluate_acceptance(
            task_state=t_base, receipts=[self._rcpt(), r_lint_base], corrupted_receipts=[],
            conversation_id="conv-g", working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
        )
        self.assertEqual(res_base["outcome"], "BLOCKED")

    def test_readonly_exemption_and_corrupted_receipts(self) -> None:
        t_ro = self._task(requiresValidation=False, modifiedFiles=[], selectedSensors=[])
        res_ro = gate_mod.evaluate_acceptance(
            task_state=t_ro, receipts=[], corrupted_receipts=[], conversation_id="conv-g",
            working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
        )
        self.assertEqual(res_ro["outcome"], "VERIFIED")

        t = self._task()
        res_corr = gate_mod.evaluate_acceptance(
            task_state=t, receipts=[self._rcpt()], corrupted_receipts=["rcpt-bad.json"],
            conversation_id="conv-g", working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
            allow_correction=False,
        )
        self.assertEqual(res_corr["outcome"], "UNVERIFIED")

    def test_passing_receipt_cannot_verify_unsatisfied_criteria_or_failed_sensor(self) -> None:
        # Failed receipt on a non-validation task still cannot return VERIFIED.
        t_ro = self._task(requiresValidation=False, modifiedFiles=[], selectedSensors=[])
        r_fail = self._rcpt(
            sensor_id="py_unittest",
            exit_code=1,
            status="FAIL",
            output_text="FAILED (failures=1)\nAssertionError",
            failure_classification="implementation_defect",
        )
        res_fail_ro = gate_mod.evaluate_acceptance(
            task_state=t_ro, receipts=[r_fail], corrupted_receipts=[], conversation_id="conv-g",
            working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
        )
        self.assertEqual(res_fail_ro["outcome"], "CORRECTION_REQUIRED")

        # Machine-verifiable criterion requiring py_ruff is NOT verified when only py_unittest passed.
        t_crit_sensor = self._task(
            selectedSensors=[],
            acceptanceCriteria=[
                {"id": "AC1", "description": "Tests pass", "machineVerifiable": True, "sensorId": "py_unittest"},
                {"id": "AC2", "description": "Lint passes", "machineVerifiable": True, "sensorId": "py_ruff"},
            ],
        )
        res_crit = gate_mod.evaluate_acceptance(
            task_state=t_crit_sensor, receipts=[self._rcpt()], corrupted_receipts=[], conversation_id="conv-g",
            working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
        )
        self.assertEqual(res_crit["outcome"], "CORRECTION_REQUIRED")
        self.assertIn("py_ruff", res_crit["missingSensors"])

        # Explicitly unsatisfied machine-verifiable criterion blocks VERIFIED even with passing receipt.
        t_unsat = self._task(
            acceptanceCriteria=[
                {"id": "AC1", "description": "All checks", "machineVerifiable": True, "satisfied": False},
            ],
        )
        res_unsat = gate_mod.evaluate_acceptance(
            task_state=t_unsat, receipts=[self._rcpt()], corrupted_receipts=[], conversation_id="conv-g",
            working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
        )
        self.assertEqual(res_unsat["outcome"], "CORRECTION_REQUIRED")

        # Unsorted older PASS + newer FAIL for same sensor must NOT verify.
        r_old_pass = self._rcpt(attempt_number=0, status="PASS", exit_code=0, output_text="Ran 4 tests in 0.01s\n\nOK")
        r_new_fail = self._rcpt(
            attempt_number=1, status="FAIL", exit_code=1,
            output_text="Ran 4 tests in 0.01s\n\nFAILED (failures=1)\nAssertionError",
            failure_classification="implementation_defect",
        )
        t_att1 = self._task(correctionAttempts=1)
        res_latest = gate_mod.evaluate_acceptance(
            task_state=t_att1, receipts=[r_new_fail, r_old_pass], corrupted_receipts=[],
            conversation_id="conv-g", working_directory=self.ws, current_source_fingerprint="fp:1:aaa",
        )
        self.assertEqual(res_latest["outcome"], "CORRECTION_REQUIRED")


if __name__ == "__main__":
    unittest.main()
