"""Parameterized Phase 3.5 lifecycle, intent-separation, and preservation tests."""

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
import hook_pre_tool as pre_tool  # noqa: E402
import hook_session_start as sess_start  # noqa: E402
import hook_stop as stop_hook  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402

_EXACT_FAILING_INSPECTION = (
    "Inspect your existing harness/task_state.json and both verification receipts using read-only tools.\n\n"
    "Report:\n\n"
    "taskId\n"
    "status\n"
    "terminalOutcome\n"
    "correctionAttempts\n"
    "Both receipt IDs\n"
    "Receipt statuses\n"
    "failureClassification\n"
    "Exit codes\n\n"
    "Do not run tests, install packages, modify files or initiate corrections."
)


class TestPhase35LifecycleAndTriggers(unittest.TestCase):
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
        self.art = str(self.root / "brain" / "conv-35")
        self.tr = self.root / "brain" / "conv-35" / "transcript.jsonl"
        self.tr.parent.mkdir(parents=True, exist_ok=True)
        self._step = 0

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _turn(self, text: str) -> tuple[dict, int]:
        step = self._step
        with self.tr.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"step_index": step, "type": "USER_INPUT", "content": text}) + "\n")
        self._step += 4
        return {
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "transcriptPath": str(self.tr),
            "lastUserInput": text,
            "initialNumSteps": step + 1,
            "invocationNum": step,
        }, step

    def _stop(self, text: str, term_reason: str = "NO_TOOL_CALL", exec_num: int = 0) -> dict:
        return stop_hook.handle_stop(
            {
                "conversationId": "conv-35",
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

    def test_table_driven_coordinated_negation_and_multiline_inspections(self) -> None:
        cases = [
            ("exact_failing_inspection", _EXACT_FAILING_INSPECTION, "readonly", False),
            (
                "coordinated_never_list",
                "Review task_state.json.\nNever modify files, install dependencies, write patches, refactor code, or run unit tests.",
                "readonly",
                False,
            ),
            (
                "coordinated_avoid_list",
                "Inspect app.py and report why tests fail; avoid editing files, creating tests, updating configs, or deleting caches.",
                "readonly",
                False,
            ),
            (
                "filename_migrate_without_gerunds",
                "Summarize what build.py and migrate.py do without writing files, modifying schemas, installing packages, or executing builds.",
                "readonly",
                False,
            ),
            (
                "noun_topic_list_handlers",
                "Inspect the create, update, and delete handlers and summarize failureClassification and exit codes.",
                "readonly",
                False,
            ),
            (
                "receipt_and_exit_code_multiline",
                "Check harness/receipts/ using read-only tools.\nList:\n- receiptId\n- status\n- failureClassification\n- exitCode\nNo edits, no test runs, no installs.",
                "readonly",
                False,
            ),
            (
                "scoped_negation_with_affirmative_fix",
                "Fix helper.py in tests/fixtures/manual_phase3_escalation without modifying test_unresolvable.py and verify python -m unittest discover -s tests/fixtures/manual_phase3_escalation -v passes.",
                "implementation",
                True,
            ),
            (
                "semicolon_negation_then_fix",
                "Do not modify test_pricing.py; fix the discount bug in pricing.py and run unittest.",
                "implementation",
                True,
            ),
            (
                "explicit_validation_without_edits",
                "Run python -m unittest discover -s tests/fixtures/manual_phase3_correction -v and report whether all 4 tests pass.",
                "explicit_validation",
                True,
            ),
        ]
        for label, prompt, expected_intent, expected_req_val in cases:
            with self.subTest(case=label):
                intent, req_val, _ = pre_inv._classify_task_intent(prompt)
                self.assertEqual(intent, expected_intent, label)
                self.assertEqual(req_val, expected_req_val, label)

    def test_inspection_preserves_every_terminal_status_and_repeated_stop(self) -> None:
        terminal_setups = [
            ("VERIFIED", "ALL_CRITERIA_VERIFIED"),
            ("BLOCKED", "VALIDATION_BLOCKED"),
            ("ESCALATED", "CORRECTION_BUDGET_EXHAUSTED"),
            ("CANCELLED", "USER_CANCELED"),
        ]
        for idx, (term_status, term_outcome) in enumerate(terminal_setups):
            with self.subTest(status=term_status):
                conv = f"conv-term-{idx}"
                art = str(self.root / "brain" / conv)
                tr = self.root / "brain" / conv / "transcript.jsonl"
                tr.parent.mkdir(parents=True, exist_ok=True)

                tr.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}) + "\n", encoding="utf-8")
                pre_inv.handle_pre_invocation({
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "transcriptPath": str(tr),
                    "lastUserInput": "/activate-harness",
                    "initialNumSteps": 1,
                })

                with tr.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"step_index": 2, "type": "USER_INPUT", "content": "Run python -m unittest"}) + "\n")
                pre_inv.handle_pre_invocation({
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "transcriptPath": str(tr),
                    "lastUserInput": "Run python -m unittest",
                    "initialNumSteps": 3,
                })
                post_tool.handle_post_tool({
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "cwd": str(self.ws),
                    "stepIdx": 4,
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m pytest"}},
                    "result": "Command exited with code 1\n\nNo module named pytest",
                    "error": "exit status 1",
                })
                task_mod.set_task_terminal(art, conv, term_status, term_outcome)
                before, _ = task_mod.load_task_state(art, conv)
                orig_task_id = before["taskId"]
                orig_receipts = list(before["receiptIds"])

                with tr.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"step_index": 6, "type": "USER_INPUT", "content": _EXACT_FAILING_INSPECTION}) + "\n")
                resp = pre_inv.handle_pre_invocation({
                    "conversationId": conv,
                    "artifactDirectoryPath": art,
                    "workspacePaths": [str(self.ws)],
                    "transcriptPath": str(tr),
                    "lastUserInput": _EXACT_FAILING_INSPECTION,
                    "initialNumSteps": 7,
                })
                msg = resp["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("Preserved Task State", msg)
                self.assertNotIn("Phase 3 Validation & Bounded Correction Rules", msg)

                # Repeated Stop invocations stay allow and leave terminal state intact.
                for exec_n in (0, 1, 2):
                    res = stop_hook.handle_stop({
                        "conversationId": conv,
                        "artifactDirectoryPath": art,
                        "workspacePaths": [str(self.ws)],
                        "cwd": str(self.ws),
                        "lastUserInput": _EXACT_FAILING_INSPECTION,
                        "terminationReason": "NO_TOOL_CALL",
                        "executionNum": exec_n,
                    })
                    self.assertEqual(res, {"decision": "allow"})

                after, _ = task_mod.load_task_state(art, conv)
                self.assertEqual(after["taskId"], orig_task_id)
                self.assertEqual(after["status"], term_status)
                self.assertEqual(after["terminalOutcome"], term_outcome)
                self.assertEqual(after["receiptIds"], orig_receipts)
                self.assertIsNone(after["lastCompletedTaskSummary"])

    def test_unfinished_task_preserves_budget_across_inspection_and_followup_validation(self) -> None:
        pl_act, _ = self._turn("/activate-harness")
        pre_inv.handle_pre_invocation(pl_act)

        # Start implementation, edit app.py, fail tests once -> CORRECTING (attempt 1/3).
        p_fix = "Fix add() in app.py"
        pl_fix, _ = self._turn(p_fix)
        pre_inv.handle_pre_invocation(pl_fix)
        (self.ws / "app.py").write_text("def add(a, b): return a + b + 1\n", encoding="utf-8")
        post_tool.handle_post_tool({
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 5,
            "toolCall": {"name": "edit_file", "args": {"Path": str(self.ws / "app.py")}},
            "result": "ok",
            "error": "",
        })
        post_tool.handle_post_tool({
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 6,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": "Command exited with code 1\n\nFAILED (failures=1)\nAssertionError",
            "error": "exit status 1",
        })
        s1 = self._stop(p_fix, exec_num=0)
        self.assertEqual(s1["decision"], "continue")
        self.assertIn("Attempt 1/3", s1["reason"])
        st1, _ = task_mod.load_task_state(self.art, "conv-35")
        orig_id = st1["taskId"]
        self.assertEqual(st1["correctionAttempts"], 1)

        # 1. Exact multiline read-only inspection during unfinished task preserves task & retry budget.
        pl_insp, _ = self._turn(_EXACT_FAILING_INSPECTION)
        resp_insp = pre_inv.handle_pre_invocation(pl_insp)
        self.assertNotIn("Phase 3 Validation", resp_insp["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertEqual(self._stop(_EXACT_FAILING_INSPECTION), {"decision": "allow"})
        st_insp, _ = task_mod.load_task_state(self.art, "conv-35")
        self.assertEqual(st_insp["taskId"], orig_id)
        self.assertEqual(st_insp["status"], "CORRECTING")
        self.assertEqual(st_insp["correctionAttempts"], 1)
        self.assertEqual(len(st_insp["modifiedFiles"]), 1)

        # 2. Follow-up validation request belonging to the unfinished task MUST NOT reset retry budget to 0.
        p_val = "Run python -m unittest discover -s tests -v"
        pl_val, _ = self._turn(p_val)
        pre_inv.handle_pre_invocation(pl_val)
        st_val, _ = task_mod.load_task_state(self.art, "conv-35")
        self.assertEqual(st_val["taskId"], orig_id)
        self.assertEqual(st_val["correctionAttempts"], 1)
        self.assertEqual(len(st_val["modifiedFiles"]), 1)

        # Failing again advances 1 -> 2 -> 3 -> ESCALATED cleanly.
        post_tool.handle_post_tool({
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 10,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": "Command exited with code 1\n\nFAILED (failures=1)\nTypeError",
            "error": "exit status 1",
        })
        s2 = self._stop(p_val, exec_num=1)
        self.assertEqual(s2["decision"], "continue")
        self.assertIn("Attempt 2/3", s2["reason"])

        post_tool.handle_post_tool({
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 12,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": "Command exited with code 1\n\nFAILED (failures=1)\nValueError",
            "error": "exit status 1",
        })
        s3 = self._stop(p_val, exec_num=2)
        self.assertEqual(s3["decision"], "continue")
        self.assertIn("Attempt 3/3", s3["reason"])

        post_tool.handle_post_tool({
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 14,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": "Command exited with code 1\n\nFAILED (failures=1)\nKeyError",
            "error": "exit status 1",
        })
        self.assertEqual(self._stop(p_val, exec_num=3), {"decision": "allow"})
        self.assertEqual(self._stop(p_val, exec_num=4), {"decision": "allow"})
        st_esc, _ = task_mod.load_task_state(self.art, "conv-35")
        self.assertEqual(st_esc["taskId"], orig_id)
        self.assertEqual(st_esc["status"], "ESCALATED")
        self.assertEqual(st_esc["correctionAttempts"], 3)

    def test_implementation_missing_validation_ambiguous_with_mutation_and_deactivation(self) -> None:
        pl_act, _ = self._turn("/activate-harness")
        pre_inv.handle_pre_invocation(pl_act)

        # Ambiguous prompt without mutations -> allow; with actual mutation -> enforces validation.
        pl_amb, _ = self._turn("Look at app.py")
        pre_inv.handle_pre_invocation(pl_amb)
        self.assertEqual(self._stop("Look at app.py"), {"decision": "allow"})

        (self.ws / "app.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
        post_tool.handle_post_tool({
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 4,
            "toolCall": {"name": "edit_file", "args": {"Path": str(self.ws / "app.py")}},
            "result": "ok",
            "error": "",
        })
        s_mut = self._stop("Look at app.py")
        self.assertEqual(s_mut["decision"], "continue")

        # Complete via passing unittest, then start implementation with missing validation, then deactivate.
        post_tool.handle_post_tool({
            "conversationId": "conv-35",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 5,
            "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": "Command exited with code 0\n\nRan 1 test in 0.01s\n\nOK",
            "error": "",
        })
        self.assertEqual(self._stop("Look at app.py"), {"decision": "allow"})

        pl_impl, _ = self._turn("Implement subtract() in app.py")
        pre_inv.handle_pre_invocation(pl_impl)
        # Missing validation on high-confidence unfinished implementation triggers Stop continue.
        self.assertEqual(self._stop("Implement subtract() in app.py")["decision"], "continue")

        # Deactivation cancels unfinished task and restores inactive pass-through.
        pl_deact, _ = self._turn("/stop-harness")
        pre_inv.handle_pre_invocation(pl_deact)
        st_can, _ = task_mod.load_task_state(self.art, "conv-35")
        sess, _ = state_mod.load_state(self.art, "conv-35", [str(self.ws)])
        self.assertEqual(st_can["status"], "CANCELLED")
        self.assertFalse(sess["active"])
        self.assertEqual(self._stop("/stop-harness"), {"decision": "allow"})
        pl_after, _ = self._turn("Inspect app.py")
        self.assertEqual(pre_inv.handle_pre_invocation(pl_after), {})

    def test_tampering_resistance_conversation_isolation_and_restart_preservation(self) -> None:
        art_a = str(self.root / "brain" / "conv-iso-a")
        art_b = str(self.root / "brain" / "conv-iso-b")
        art_c = str(self.root / "brain" / "conv-iso-c")
        art_d = str(self.root / "brain" / "conv-iso-d")
        tr_a = self.root / "brain" / "conv-iso-a" / "transcript.jsonl"
        tr_b = self.root / "brain" / "conv-iso-b" / "transcript.jsonl"
        tr_c = self.root / "brain" / "conv-iso-c" / "transcript.jsonl"
        for tr in (tr_a, tr_b, tr_c):
            tr.parent.mkdir(parents=True, exist_ok=True)

        # Initialize A, B, C via SessionStart; activate A and C only.
        for cid, art in (("conv-iso-a", art_a), ("conv-iso-b", art_b), ("conv-iso-c", art_c)):
            self.assertEqual(sess_start.handle_session_start({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)]}), {})

        tr_a.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness Fix add() in app.py"}) + "\n", encoding="utf-8")
        pre_inv.handle_pre_invocation({"conversationId": "conv-iso-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr_a), "lastUserInput": "/activate-harness Fix add() in app.py", "initialNumSteps": 1})
        post_tool.handle_post_tool({"conversationId": "conv-iso-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(self.ws)], "cwd": str(self.ws), "stepIdx": 2, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}, "result": "Command exited with code 1\n\nAssertionError", "error": "exit status 1"})
        stop_a = stop_hook.handle_stop({"conversationId": "conv-iso-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(self.ws)], "cwd": str(self.ws), "lastUserInput": "/activate-harness Fix add() in app.py", "terminationReason": "NO_TOOL_CALL"})
        self.assertEqual(stop_a["decision"], "continue")
        st_a0, _ = task_mod.load_task_state(art_a, "conv-iso-a")
        self.assertEqual(st_a0["status"], "CORRECTING")
        self.assertEqual(st_a0["correctionAttempts"], 1)

        # 1. Tampering resistance: PreToolUse denies writes to task_state.json, receipts/, sensor_policy.json, validation.md; allows read_file.
        for target in (
            f"{art_a}/harness/task_state.json",
            f"{art_a}/harness/receipts/rcpt-fake.json",
            str(_PLUGIN_ROOT / "config" / "sensor_policy.json"),
            str(_PLUGIN_ROOT / "prompts" / "validation.md"),
        ):
            self.assertEqual(pre_tool.evaluate_tool_call({"conversationId": "conv-iso-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(self.ws)], "toolCall": {"name": "write_file", "args": {"Path": target}}})["decision"], "deny", target)
        self.assertEqual(pre_tool.evaluate_tool_call({"conversationId": "conv-iso-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(self.ws)], "toolCall": {"name": "run_command", "args": {"CommandLine": f"echo x > \"{art_a}/harness/task_state.json\""}}})["decision"], "deny")
        self.assertEqual(pre_tool.evaluate_tool_call({"conversationId": "conv-iso-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(self.ws)], "toolCall": {"name": "read_file", "args": {"Path": f"{art_a}/harness/task_state.json"}}})["decision"], "allow")

        # 2. Conversation B remains strictly inactive with zero task_state.json or receipts.
        tr_b.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "List files"}) + "\n", encoding="utf-8")
        self.assertEqual(pre_inv.handle_pre_invocation({"conversationId": "conv-iso-b", "artifactDirectoryPath": art_b, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr_b), "lastUserInput": "List files", "initialNumSteps": 1}), {})
        self.assertEqual(stop_hook.handle_stop({"conversationId": "conv-iso-b", "artifactDirectoryPath": art_b, "workspacePaths": [str(self.ws)], "lastUserInput": "List files"}), {"decision": "allow"})
        _, b_task_exists = task_mod.load_task_state(art_b, "conv-iso-b")
        self.assertFalse(b_task_exists)

        # 3. Conversation C operates independently with its own taskId and 0 correctionAttempts, then deactivates with trailing task.
        tr_c.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness Implement mul() in app.py"}) + "\n", encoding="utf-8")
        pre_inv.handle_pre_invocation({"conversationId": "conv-iso-c", "artifactDirectoryPath": art_c, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr_c), "lastUserInput": "/activate-harness Implement mul() in app.py", "initialNumSteps": 1})
        st_c0, _ = task_mod.load_task_state(art_c, "conv-iso-c")
        self.assertNotEqual(st_c0["taskId"], st_a0["taskId"])
        self.assertEqual(st_c0["correctionAttempts"], 0)

        with tr_c.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"step_index": 3, "type": "USER_INPUT", "content": "/stop-harness List workspace files"}) + "\n")
        resp_deact = pre_inv.handle_pre_invocation({"conversationId": "conv-iso-c", "artifactDirectoryPath": art_c, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr_c), "lastUserInput": "/stop-harness List workspace files", "initialNumSteps": 4})
        self.assertIn("INACTIVE", resp_deact["injectSteps"][0]["systemMessage"]["systemMessage"])
        st_c_done, _ = task_mod.load_task_state(art_c, "conv-iso-c")
        self.assertEqual(st_c_done["status"], "CANCELLED")
        self.assertEqual(st_c_done["terminalOutcome"], "HARNESS_DEACTIVATED")

        # 4. Restart simulation: SessionStart on A preserves active session, CORRECTING task, retry budget, and receipts; fresh D starts inactive.
        self.assertEqual(sess_start.handle_session_start({"conversationId": "conv-iso-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(self.ws)]}), {})
        sess_a_res, _ = state_mod.load_state(art_a, "conv-iso-a", [str(self.ws)])
        st_a_res, _ = task_mod.load_task_state(art_a, "conv-iso-a")
        rcpts_a_res, _ = receipts_mod.load_task_receipts(art_a, "conv-iso-a", task_id=st_a0["taskId"])
        self.assertTrue(sess_a_res["active"])
        self.assertEqual(st_a_res["taskId"], st_a0["taskId"])
        self.assertEqual(st_a_res["status"], "CORRECTING")
        self.assertEqual(st_a_res["correctionAttempts"], 1)
        self.assertEqual(len(rcpts_a_res), 1)

        sess_start.handle_session_start({"conversationId": "conv-iso-d", "artifactDirectoryPath": art_d, "workspacePaths": [str(self.ws)]})
        sess_d, _ = state_mod.load_state(art_d, "conv-iso-d", [str(self.ws)])
        _, d_task_exists = task_mod.load_task_state(art_d, "conv-iso-d")
        self.assertFalse(sess_d["active"])
        self.assertFalse(d_task_exists)

    def test_deactivation_preserves_terminal_and_idle_tasks_cancels_only_unfinished(self) -> None:
        # 1. Completed terminal tasks (VERIFIED, BLOCKED, ESCALATED) and plain IDLE MUST be preserved across /stop-harness.
        for idx, (status, outcome, req_val) in enumerate((
            ("VERIFIED", "ALL_CRITERIA_VERIFIED", True),
            ("BLOCKED", "VALIDATION_BLOCKED", True),
            ("ESCALATED", "CORRECTION_BUDGET_EXHAUSTED", True),
            ("IDLE", None, False),
        )):
            with self.subTest(preserved_status=status):
                cid = f"conv-deact-pres-{idx}"
                art = str(self.root / "brain" / cid)
                tr = self.root / "brain" / cid / "transcript.jsonl"
                tr.parent.mkdir(parents=True, exist_ok=True)
                p_act = "/activate-harness Run python -m unittest discover -s tests/fixtures/manual_phase3_correction -v" if req_val else "/activate-harness Inspect app.py"
                tr.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": p_act}) + "\n", encoding="utf-8")
                pre_inv.handle_pre_invocation({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr), "lastUserInput": p_act, "initialNumSteps": 1})
                if status == "VERIFIED":
                    post_tool.handle_post_tool({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "cwd": str(self.ws), "stepIdx": 2, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}, "result": "Command exited with code 0\n\nRan 4 tests in 0.01s\n\nOK", "error": ""})
                    stop_hook.handle_stop({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "cwd": str(self.ws), "lastUserInput": p_act, "terminationReason": "NO_TOOL_CALL"})
                elif status in ("BLOCKED", "ESCALATED"):
                    task_mod.set_task_terminal(art, cid, status, str(outcome))

                before, _ = task_mod.load_task_state(art, cid)
                self.assertEqual(before["status"], status)
                with tr.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"step_index": 5, "type": "USER_INPUT", "content": "/stop-harness"}) + "\n")
                pre_inv.handle_pre_invocation({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr), "lastUserInput": "/stop-harness", "initialNumSteps": 6})
                after, _ = task_mod.load_task_state(art, cid)
                sess, _ = state_mod.load_state(art, cid, [str(self.ws)])
                self.assertFalse(sess["active"])
                self.assertEqual(after["taskId"], before["taskId"])
                self.assertEqual(after["status"], status)
                self.assertEqual(after["terminalOutcome"], outcome)

        # 2. Unfinished tasks (EXECUTING, VALIDATING, CORRECTING) MUST become CANCELLED / HARNESS_DEACTIVATED on /stop-harness.
        for idx, unf_status in enumerate(("EXECUTING", "VALIDATING", "CORRECTING")):
            with self.subTest(cancelled_status=unf_status):
                cid = f"conv-deact-unf-{idx}"
                art = str(self.root / "brain" / cid)
                tr = self.root / "brain" / cid / "transcript.jsonl"
                tr.parent.mkdir(parents=True, exist_ok=True)
                p_act = "/activate-harness Fix add() in app.py"
                tr.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": p_act}) + "\n", encoding="utf-8")
                pre_inv.handle_pre_invocation({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr), "lastUserInput": p_act, "initialNumSteps": 1})
                if unf_status == "VALIDATING":
                    post_tool.handle_post_tool({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "cwd": str(self.ws), "stepIdx": 2, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}, "result": "Command exited with code 0\n\nRan 1 test in 0.01s\n\nOK", "error": ""})
                elif unf_status == "CORRECTING":
                    post_tool.handle_post_tool({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "cwd": str(self.ws), "stepIdx": 2, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}, "result": "Command exited with code 1\n\nAssertionError", "error": "exit status 1"})
                    stop_hook.handle_stop({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "cwd": str(self.ws), "lastUserInput": p_act, "terminationReason": "NO_TOOL_CALL"})

                before, _ = task_mod.load_task_state(art, cid)
                self.assertEqual(before["status"], unf_status)
                with tr.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"step_index": 5, "type": "USER_INPUT", "content": "/stop-harness"}) + "\n")
                pre_inv.handle_pre_invocation({"conversationId": cid, "artifactDirectoryPath": art, "workspacePaths": [str(self.ws)], "transcriptPath": str(tr), "lastUserInput": "/stop-harness", "initialNumSteps": 6})
                after, _ = task_mod.load_task_state(art, cid)
                sess, _ = state_mod.load_state(art, cid, [str(self.ws)])
                self.assertFalse(sess["active"])
                self.assertEqual(after["status"], "CANCELLED")
                self.assertEqual(after["terminalOutcome"], "HARNESS_DEACTIVATED")


if __name__ == "__main__":
    unittest.main()
