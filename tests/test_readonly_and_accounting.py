"""Regression tests for Phase 3.2 read-only exemptions and correction accounting."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_post_tool as post_tool  # noqa: E402
import hook_pre_invocation as pre_inv  # noqa: E402
import hook_stop as stop_hook  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


class TestReadOnlyExemptionAndAccounting(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / "repo"
        self.ws.mkdir()
        (self.ws / "app.py").write_text("def add(a, b): return a - b\n", encoding="utf-8")
        (self.ws / "tests").mkdir()
        (self.ws / "tests" / "test_app.py").write_text(
            "import unittest\nfrom app import add\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
        )
        self.art = str(self.root / "brain" / "conv-ro")
        self.tr = self.root / "brain" / "conv-ro" / "transcript.jsonl"
        self.tr.parent.mkdir(parents=True, exist_ok=True)
        self._step = 0

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _next_turn(self, text: str) -> tuple[dict, int]:
        step = self._step
        with self.tr.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"step_index": step, "type": "USER_INPUT", "content": text}) + "\n")
        self._step += 3
        payload = {
            "conversationId": "conv-ro",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "transcriptPath": str(self.tr),
            "lastUserInput": text,
            "initialNumSteps": step + 1,
            "invocationNum": step,
        }
        return payload, step

    def _stop(self, text: str, term_reason: str = "NO_TOOL_CALL", exec_num: int = 0) -> dict:
        return stop_hook.handle_stop(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "transcriptPath": str(self.tr),
                "lastUserInput": text,
                "terminationReason": term_reason,
                "executionNum": exec_num,
                "continuationActive": False,
            }
        )

    def test_readonly_engineering_questions_and_harness_inspection_with_full_profile(self) -> None:
        pi_act, _ = self._next_turn("/activate-harness")
        pre_inv.handle_pre_invocation(pi_act)

        prompts = (
            "Explain how Python test failure classification and validation gates work in sensor_runner.py.",
            "Inspect universal-agent-harness/scripts/acceptance_gate.py and summarize what outcomes it returns without editing any files.",
            "Audit universal-agent-harness/scripts/hook_pre_tool.py for security boundaries without changing code or running tests.",
            "What caused the SQL schema migration error in the docs? Do not validate or modify anything.",
        )
        for p in prompts:
            pl, _ = self._next_turn(p)
            resp = pre_inv.handle_pre_invocation(pl)
            msg = resp["injectSteps"][0]["systemMessage"]["systemMessage"]
            # Full context profile (skill-routing included), WITHOUT validation.md demands.
            self.assertIn("Native Skill Routing", msg, f"Expected full context for {p!r}")
            self.assertNotIn("Phase 3 Validation & Bounded Correction Rules", msg, f"Unexpected validation prompt for {p!r}")

            t_state, exists = task_mod.load_task_state(self.art, "conv-ro")
            self.assertTrue(exists)
            self.assertFalse(t_state["requiresValidation"], p)
            self.assertEqual(t_state["status"], "IDLE", p)
            self.assertEqual(t_state["currentTurnIntent"], "readonly", p)

            # Non-mutating run_command diagnostics (including sensor_runner --detect) must NOT flip requiresValidation.
            post_tool.handle_post_tool(
                {
                    "conversationId": "conv-ro",
                    "artifactDirectoryPath": self.art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "stepIdx": self._step,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "python -S scripts/sensor_runner.py --workspace . --detect"},
                    },
                    "result": "Command exited with code 0\n{}",
                    "error": "",
                }
            )
            self.assertEqual(self._stop(p), {"decision": "allow"})
            after, _ = task_mod.load_task_state(self.art, "conv-ro")
            self.assertEqual(after["correctionAttempts"], 0)
            self.assertEqual(after["status"], "IDLE")

    def test_activation_with_trailing_readonly_task_exempt_and_preserves_full_context(self) -> None:
        prompt = (
            "/activate-harness Inspect universal-agent-harness/scripts/acceptance_gate.py "
            "and in two sentences summarize what outcomes it can return without editing any files."
        )
        pl, _ = self._next_turn(prompt)
        resp = pre_inv.handle_pre_invocation(pl)
        msg = resp["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Native Skill Routing", msg)
        self.assertNotIn("Phase 3 Validation & Bounded Correction Rules", msg)

        t_state, exists = task_mod.load_task_state(self.art, "conv-ro")
        self.assertTrue(exists)
        self.assertFalse(t_state["requiresValidation"])
        self.assertEqual(t_state["status"], "IDLE")
        self.assertEqual(t_state["currentTurnIntent"], "readonly")
        self.assertEqual(self._stop(prompt), {"decision": "allow"})

    def test_readonly_diagnostic_preserves_unfinished_task_and_counter(self) -> None:
        pi_act, _ = self._next_turn("/activate-harness")
        pre_inv.handle_pre_invocation(pi_act)

        # Start real implementation task and hit 1st failing validation -> Attempt 1/3.
        fix_prompt = "Fix add() in app.py and verify unittest passes"
        pl_fix, _ = self._next_turn(fix_prompt)
        resp_fix = pre_inv.handle_pre_invocation(pl_fix)
        self.assertIn("Phase 3 Validation & Bounded Correction Rules", resp_fix["injectSteps"][0]["systemMessage"]["systemMessage"])

        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 4,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 1\n\nFAILED (failures=1)\nAssertionError",
                "error": "exit status 1",
            }
        )
        stop1 = self._stop(fix_prompt, exec_num=0)
        self.assertEqual(stop1["decision"], "continue")
        self.assertIn("Correction Attempt 1/3", stop1["reason"])

        st1, _ = task_mod.load_task_state(self.art, "conv-ro")
        task_id_1 = st1["taskId"]
        self.assertEqual(st1["status"], "CORRECTING")
        self.assertEqual(st1["correctionAttempts"], 1)
        self.assertEqual(len(st1["receiptIds"]), 1)

        # Even if PreInvocation re-runs with turn_key=None (transcript lag) on the same prompt, budget MUST NOT reset!
        lag_pl = {**pl_fix, "transcriptPath": str(self.root / "missing.jsonl"), "initialNumSteps": 99}
        pre_inv.handle_pre_invocation(lag_pl)
        st_lag, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st_lag["taskId"], task_id_1)
        self.assertEqual(st_lag["correctionAttempts"], 1)

        # User asks an unrelated read-only diagnostic/status question.
        diag_prompt = "Inspect task_state.json and explain why Stop ran correction without editing or validating files."
        pl_diag, _ = self._next_turn(diag_prompt)
        resp_diag = pre_inv.handle_pre_invocation(pl_diag)
        msg_diag = resp_diag["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Preserved Task State", msg_diag)
        self.assertIn("Correction Attempts: 1/3", msg_diag)
        self.assertNotIn("Phase 3 Validation & Bounded Correction Rules", msg_diag)

        # Stop on read-only diagnostic MUST allow immediately WITHOUT consuming retry or marking task VERIFIED!
        self.assertEqual(self._stop(diag_prompt), {"decision": "allow"})
        st_after_diag, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st_after_diag["taskId"], task_id_1)
        self.assertEqual(st_after_diag["status"], "CORRECTING")
        self.assertEqual(st_after_diag["correctionAttempts"], 1)
        self.assertTrue(st_after_diag["requiresValidation"])
        self.assertEqual(len(st_after_diag["receiptIds"]), 1)

        # Continuation phrase resumes unfinished task with persisted 1/3 -> 2/3 -> 3/3 -> ESCALATED (no 4th retry).
        pl_cont, _ = self._next_turn("continue")
        pre_inv.handle_pre_invocation(pl_cont)
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 10,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 1\n\nFAILED (failures=1)\nTypeError",
                "error": "exit status 1",
            }
        )
        stop2 = self._stop("continue", exec_num=1)
        self.assertEqual(stop2["decision"], "continue")
        self.assertIn("Correction Attempt 2/3", stop2["reason"])
        st2, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st2["correctionAttempts"], 2)

        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 12,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 1\n\nFAILED (failures=1)\nValueError",
                "error": "exit status 1",
            }
        )
        stop3 = self._stop("continue", exec_num=2)
        self.assertEqual(stop3["decision"], "continue")
        self.assertIn("Correction Attempt 3/3", stop3["reason"])
        st3, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st3["correctionAttempts"], 3)

        # 4th Stop -> ESCALATED and allow (no 4th correction); subsequent Stop keeps allowing.
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 14,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 1\n\nFAILED (failures=1)\nKeyError",
                "error": "exit status 1",
            }
        )
        self.assertEqual(self._stop("continue", exec_num=3), {"decision": "allow"})
        self.assertEqual(self._stop("continue", exec_num=4), {"decision": "allow"})
        st4, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st4["status"], "ESCALATED")
        self.assertEqual(st4["correctionAttempts"], 3)

    def test_readonly_wording_cannot_bypass_verification_when_files_mutated(self) -> None:
        pi_act, _ = self._next_turn("/activate-harness")
        pre_inv.handle_pre_invocation(pi_act)

        sneaky_prompt = "Explain app.py without editing any files."
        pl, _ = self._next_turn(sneaky_prompt)
        pre_inv.handle_pre_invocation(pl)
        st0, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertFalse(st0["requiresValidation"])

        # Model actually edits app.py -> PostToolUse dynamically upgrades requiresValidation=True!
        (self.ws / "app.py").write_text("def add(a, b): return a * b\n", encoding="utf-8")
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 5,
                "toolCall": {"name": "edit_file", "args": {"Path": str(self.ws / "app.py")}},
                "result": "ok",
                "error": "",
            }
        )
        st1, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertTrue(st1["requiresValidation"])
        self.assertTrue(st1["currentTurnMutated"])
        self.assertEqual(st1["status"], "EXECUTING")

        stop_res = self._stop(sneaky_prompt)
        self.assertEqual(stop_res["decision"], "continue")
        self.assertIn("Correction Attempt 1/3", stop_res["reason"])

    def test_legitimate_implementation_task_and_deactivation_cancellation(self) -> None:
        pi_act, _ = self._next_turn("/activate-harness")
        pre_inv.handle_pre_invocation(pi_act)

        impl_prompt = "Refactor add() in app.py and run unittest"
        pl, _ = self._next_turn(impl_prompt)
        resp = pre_inv.handle_pre_invocation(pl)
        self.assertIn("Phase 3 Validation & Bounded Correction Rules", resp["injectSteps"][0]["systemMessage"]["systemMessage"])
        st, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertTrue(st["requiresValidation"])
        self.assertEqual(st["status"], "EXECUTING")

        # Deactivation cancels the unfinished task and stops all further automatic corrections.
        pl_stop, _ = self._next_turn("/stop-harness")
        pre_inv.handle_pre_invocation(pl_stop)
        st_done, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st_done["status"], "CANCELLED")
        self.assertEqual(self._stop("/stop-harness"), {"decision": "allow"})
        self.assertEqual(self._stop(impl_prompt), {"decision": "allow"})

    def test_completed_verified_task_preserved_across_varied_status_and_receipt_inspections(self) -> None:
        pi_act, _ = self._next_turn("/activate-harness")
        pre_inv.handle_pre_invocation(pi_act)

        # Complete an implementation task cleanly as VERIFIED with attempt 1 and a passing receipt.
        fix_prompt = "Fix add() in app.py and verify unittest passes"
        pl_fix, _ = self._next_turn(fix_prompt)
        pre_inv.handle_pre_invocation(pl_fix)

        (self.ws / "app.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 5,
                "toolCall": {"name": "edit_file", "args": {"Path": str(self.ws / "app.py")}},
                "result": "ok",
                "error": "",
            }
        )
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 6,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 0\n\nRan 1 test in 0.01s\n\nOK",
                "error": "",
            }
        )
        self.assertEqual(self._stop(fix_prompt), {"decision": "allow"})
        verified_state, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(verified_state["status"], "VERIFIED")
        self.assertEqual(verified_state["terminalOutcome"], "ALL_CRITERIA_VERIFIED")
        orig_id = verified_state["taskId"]
        orig_receipts = list(verified_state["receiptIds"])
        self.assertEqual(len(orig_receipts), 1)

        # Varied status & receipt inspection phrasings MUST preserve VERIFIED state, taskId, receipts, and Stop=allow!
        status_prompts = (
            "Confirm the final status, terminalOutcome, and latest receipt in harness/task_state.json.",
            "Inspect harness/task_state.json and harness/receipts/ to verify the implementation task is VERIFIED.",
            "Verify the persisted task state and receipt provenance without running tests or modifying files.",
            "Print taskId, status, sourceFingerprint, and correctionAttempts from task_state.json.",
            "After that fix, view the latest receipt JSON and tell me whether all criteria passed.",
            "In Conversation A, display the terminalOutcome and receipt status.",
            "Inspect harness/receipts/rcpt-123.json without running validation commands.",
        )
        for p in status_prompts:
            pl, _ = self._next_turn(p)
            resp = pre_inv.handle_pre_invocation(pl)
            msg = resp["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertNotIn("Phase 3 Validation & Bounded Correction Rules", msg, p)
            self.assertEqual(self._stop(p), {"decision": "allow"}, p)

            cur, _ = task_mod.load_task_state(self.art, "conv-ro")
            self.assertEqual(cur["taskId"], orig_id, p)
            self.assertEqual(cur["status"], "VERIFIED", p)
            self.assertEqual(cur["terminalOutcome"], "ALL_CRITERIA_VERIFIED", p)
            self.assertEqual(cur["receiptIds"], orig_receipts, p)
            self.assertEqual(cur["currentTurnIntent"], "readonly", p)

        # Follow-up mutation AFTER a VERIFIED task on a read-only turn archives VERIFIED and enforces new validation.
        pl_sneak, _ = self._next_turn("Confirm pricing comments without editing")
        pre_inv.handle_pre_invocation(pl_sneak)
        (self.ws / "app.py").write_text("def add(a, b): return a + b + 0\n", encoding="utf-8")
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 30,
                "toolCall": {"name": "edit_file", "args": {"Path": str(self.ws / "app.py")}},
                "result": "ok",
                "error": "",
            }
        )
        post_mut, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertNotEqual(post_mut["taskId"], orig_id)
        self.assertEqual(post_mut["status"], "EXECUTING")
        self.assertEqual(post_mut["lastCompletedTaskSummary"]["taskId"], orig_id)
        self.assertEqual(post_mut["lastCompletedTaskSummary"]["status"], "VERIFIED")
        self.assertEqual(self._stop("Confirm pricing comments without editing")["decision"], "continue")

        # Complete new task and start another explicit implementation task -> keeps fresh 0/3 and archives prior.
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 31,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 0\n\nRan 1 test in 0.01s\n\nOK",
                "error": "",
            }
        )
        self.assertEqual(self._stop("Confirm pricing comments without editing"), {"decision": "allow"})

        pl_new, _ = self._next_turn("Implement subtract() in app.py and add tests")
        pre_inv.handle_pre_invocation(pl_new)
        t_new, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(t_new["status"], "EXECUTING")
        self.assertEqual(t_new["correctionAttempts"], 0)
        self.assertIsNotNone(t_new["lastCompletedTaskSummary"])

    def test_escalated_preservation_ambiguous_turns_and_explicit_validation_without_edits(self) -> None:
        pi_act, _ = self._next_turn("/activate-harness")
        pre_inv.handle_pre_invocation(pi_act)

        # Ambiguous prompt with zero mutations MUST NOT enter endless correction loops on Stop.
        for amb in ("Handle app.py", "Look into tests", "Help with pricing module"):
            pl_a, _ = self._next_turn(amb)
            pre_inv.handle_pre_invocation(pl_a)
            self.assertEqual(self._stop(amb), {"decision": "allow"}, amb)

        # Explicit validation request WITHOUT source edits MUST require fresh passing receipt.
        val_prompt = "Run python -m unittest discover -s tests -v"
        pl_v, _ = self._next_turn(val_prompt)
        resp_v = pre_inv.handle_pre_invocation(pl_v)
        self.assertIn("Phase 3 Validation & Bounded Correction Rules", resp_v["injectSteps"][0]["systemMessage"]["systemMessage"])
        st_v, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertTrue(st_v["currentTurnExplicitValidation"])
        self.assertTrue(st_v["requiresValidation"])
        self.assertEqual(self._stop(val_prompt)["decision"], "continue")

        # Exhaust remaining retries to ESCALATED, then verify read-only inspection preserves ESCALATED & 3/3!
        for idx, err_name in enumerate(("AssertionError", "TypeError"), start=2):
            post_tool.handle_post_tool(
                {
                    "conversationId": "conv-ro",
                    "artifactDirectoryPath": self.art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "stepIdx": 50 + idx,
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                    "result": f"Command exited with code 1\n\nFAILED\n{err_name}",
                    "error": "exit status 1",
                }
            )
            r_stop = self._stop(val_prompt, exec_num=idx - 1)
            self.assertEqual(r_stop["decision"], "continue")
            self.assertIn(f"Correction Attempt {idx}/3", r_stop["reason"])

        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 55,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 1\n\nFAILED\nValueError",
                "error": "exit status 1",
            }
        )
        self.assertEqual(self._stop(val_prompt, exec_num=3), {"decision": "allow"})
        st_esc, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st_esc["status"], "ESCALATED")
        self.assertEqual(st_esc["correctionAttempts"], 3)
        esc_id = st_esc["taskId"]

        # Read-only status inspection after ESCALATED preserves ESCALATED state and returns Stop=allow.
        pl_ro_esc, _ = self._next_turn("Confirm the escalated taskId, terminalOutcome, and correctionAttempts.")
        pre_inv.handle_pre_invocation(pl_ro_esc)
        self.assertEqual(self._stop("Confirm the escalated taskId, terminalOutcome, and correctionAttempts."), {"decision": "allow"})
        st_esc_after, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st_esc_after["taskId"], esc_id)
        self.assertEqual(st_esc_after["status"], "ESCALATED")
        self.assertEqual(st_esc_after["correctionAttempts"], 3)

        # Even MAX_INVOCATIONS runtime termination on read-only turn must NOT clobber ESCALATED/VERIFIED.
        self.assertEqual(self._stop("Confirm", term_reason="MAX_INVOCATIONS"), {"decision": "allow"})
        st_esc_final, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st_esc_final["status"], "ESCALATED")

    def test_activation_with_explicit_validation_passes_stop_and_preserves_verified_on_inspection(self) -> None:
        prompts = (
            "/activate-harness Run python -m unittest discover -s tests/fixtures/manual_phase3_correction -v and report whether all 4 tests pass.",
            "/activate-harness Run `python -m unittest discover -s tests/fixtures/manual_phase3_correction -v` and report whether all 4 tests pass.",
            "/activate-harness Check whether all 4 tests pass by running python -m unittest discover -s tests/fixtures/manual_phase3_correction -v.",
        )
        for idx, act_prompt in enumerate(prompts):
            conv = f"conv-exp-{idx}"
            art = str(self.root / "brain" / conv)
            tr = self.root / "brain" / conv / "transcript.jsonl"
            tr.parent.mkdir(parents=True, exist_ok=True)
            tr.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": act_prompt}) + "\n", encoding="utf-8")

            resp_act = pre_inv.handle_pre_invocation(
                {
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "transcriptPath": str(tr),
                    "lastUserInput": act_prompt,
                    "initialNumSteps": 1,
                    "invocationNum": 0,
                }
            )
            msg = resp_act["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Phase 3 Validation & Bounded Correction Rules", msg, act_prompt)

            st_init, _ = task_mod.load_task_state(art, conv)
            self.assertEqual(st_init["status"], "EXECUTING", act_prompt)
            self.assertTrue(st_init["requiresValidation"], act_prompt)
            self.assertTrue(st_init["currentTurnExplicitValidation"], act_prompt)
            task_id = st_init["taskId"]

            post_tool.handle_post_tool(
                {
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "stepIdx": 3,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "python -m unittest discover -s tests/fixtures/manual_phase3_correction -v"},
                    },
                    "result": "Command exited with code 0\n\nRan 4 tests in 0.01s\n\nOK",
                    "error": "",
                }
            )
            st_mid, _ = task_mod.load_task_state(art, conv)
            self.assertEqual(st_mid["status"], "VALIDATING", act_prompt)
            self.assertTrue(st_mid["currentTurnValidationRan"], act_prompt)
            self.assertEqual(len(st_mid["receiptIds"]), 1, act_prompt)

            stop_res = stop_hook.handle_stop(
                {
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "transcriptPath": str(tr),
                    "lastUserInput": act_prompt,
                    "terminationReason": "NO_TOOL_CALL",
                    "executionNum": 0,
                    "continuationActive": False,
                }
            )
            self.assertEqual(stop_res, {"decision": "allow"}, act_prompt)

            st_done, _ = task_mod.load_task_state(art, conv)
            self.assertEqual(st_done["taskId"], task_id, act_prompt)
            self.assertEqual(st_done["status"], "VERIFIED", act_prompt)
            self.assertEqual(st_done["terminalOutcome"], "ALL_CRITERIA_VERIFIED", act_prompt)
            self.assertEqual(st_done["correctionAttempts"], 0, act_prompt)
            receipt_ids = list(st_done["receiptIds"])

            # Subsequent read-only inspection preserves VERIFIED and ALL_CRITERIA_VERIFIED.
            insp = "Inspect harness/task_state.json and confirm taskId, status, terminalOutcome, and receiptIds."
            with tr.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"step_index": 6, "type": "USER_INPUT", "content": insp}) + "\n")
            resp_insp = pre_inv.handle_pre_invocation(
                {
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "transcriptPath": str(tr),
                    "lastUserInput": insp,
                    "initialNumSteps": 7,
                    "invocationNum": 1,
                }
            )
            self.assertNotIn(
                "Phase 3 Validation & Bounded Correction Rules",
                resp_insp["injectSteps"][0]["systemMessage"]["systemMessage"],
            )
            stop_insp = stop_hook.handle_stop(
                {
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "transcriptPath": str(tr),
                    "lastUserInput": insp,
                    "terminationReason": "NO_TOOL_CALL",
                    "executionNum": 0,
                    "continuationActive": False,
                }
            )
            self.assertEqual(stop_insp, {"decision": "allow"})
            st_after, _ = task_mod.load_task_state(art, conv)
            self.assertEqual(st_after["taskId"], task_id)
            self.assertEqual(st_after["status"], "VERIFIED")
            self.assertEqual(st_after["terminalOutcome"], "ALL_CRITERIA_VERIFIED")
            self.assertEqual(st_after["receiptIds"], receipt_ids)
            self.assertEqual(st_after["correctionAttempts"], 0)

    def test_idle_task_with_recorded_validation_receipt_evaluates_on_stop_and_blocks_failure(self) -> None:
        pi_act, _ = self._next_turn("/activate-harness")
        pre_inv.handle_pre_invocation(pi_act)

        # Ambiguous turn starts IDLE, then a validation command runs in PostToolUse.
        amb_prompt = "Handle tests/fixtures/manual_phase3_correction"
        pl_amb, _ = self._next_turn(amb_prompt)
        pre_inv.handle_pre_invocation(pl_amb)
        st0, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st0["status"], "IDLE")

        # Case 1: Failing validation run in IDLE MUST promote to VALIDATING and trigger bounded correction, NOT stay IDLE/VERIFIED.
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 5,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 1\n\nFAILED (failures=1)\nAssertionError",
                "error": "exit status 1",
            }
        )
        st1, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st1["status"], "VALIDATING")
        self.assertTrue(st1["requiresValidation"])
        self.assertTrue(st1["currentTurnValidationRan"])

        stop_fail = self._stop(amb_prompt, exec_num=0)
        self.assertEqual(stop_fail["decision"], "continue")
        self.assertIn("Correction Attempt 1/3", stop_fail["reason"])

        # Case 2: Subsequent passing receipt transitions CORRECTING -> VERIFIED with ALL_CRITERIA_VERIFIED.
        post_tool.handle_post_tool(
            {
                "conversationId": "conv-ro",
                "artifactDirectoryPath": self.art,
                "workspacePaths": [str(self.ws)],
                "cwd": str(self.ws),
                "stepIdx": 7,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
                "result": "Command exited with code 0\n\nRan 4 tests in 0.01s\n\nOK",
                "error": "",
            }
        )
        self.assertEqual(self._stop(amb_prompt, exec_num=1), {"decision": "allow"})
        st2, _ = task_mod.load_task_state(self.art, "conv-ro")
        self.assertEqual(st2["status"], "VERIFIED")
        self.assertEqual(st2["terminalOutcome"], "ALL_CRITERIA_VERIFIED")
        self.assertEqual(st2["correctionAttempts"], 1)


if __name__ == "__main__":
    unittest.main()
