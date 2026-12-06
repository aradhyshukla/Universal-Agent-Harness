"""Deterministic tests for bounded 3-attempt correction loop and concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_post_tool as post_tool  # noqa: E402
import hook_pre_tool as pre_tool  # noqa: E402
import hook_stop as stop_hook  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


class TestCorrectionLoop(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / "repo"
        self.ws.mkdir()
        (self.ws / "app.py").write_text("def add(a, b): return a - b\n", encoding="utf-8")
        self.art = str(self.root / "brain" / "conv-c")
        state_mod.set_activation(self.art, "conv-c", True, [str(self.ws)], turn_key="user_step:0:act")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _stop_payload(self, term_reason: str = "NO_TOOL_CALL", last_input: str = "Fix add()") -> dict:
        return {
            "conversationId": "conv-c",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "terminationReason": term_reason,
            "lastUserInput": last_input,
        }

    def _record_test_result(self, exit_code: int, output: str, error: str = "") -> None:
        post_tool.handle_post_tool({
            "conversationId": "conv-c",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 5,
            "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": f"Command exited with code {exit_code}\n\n{output}",
            "error": error,
        })

    def test_first_pass_and_recoverable_correction(self) -> None:
        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:2:a", "standard", True, [str(self.ws)])
        self._record_test_result(0, "Ran 2 tests in 0.01s\n\nOK")
        s0 = stop_hook.handle_stop(self._stop_payload())
        self.assertEqual(s0, {"decision": "allow"})
        t0, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t0["status"], "VERIFIED")

        # Recoverable failure -> attempt 1 -> edit -> pass
        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:5:b", "standard", True, [str(self.ws)])
        self._record_test_result(1, "Ran 2 tests in 0.01s\n\nFAILED (failures=1)\nAssertionError", error="exit status 1")
        s1 = stop_hook.handle_stop(self._stop_payload())
        self.assertEqual(s1["decision"], "continue")
        self.assertIn("Attempt 1/3", s1["reason"])

        # Same turn continuation preserves attempt=1
        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:5:b", "standard", True, [str(self.ws)])
        t1, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t1["correctionAttempts"], 1)

        # Fix file and retest -> VERIFIED
        (self.ws / "app.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
        post_tool.handle_post_tool({
            "conversationId": "conv-c",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 7,
            "toolCall": {"id": "t2", "name": "edit_file", "args": {"Path": str(self.ws / "app.py")}},
            "result": "ok",
            "error": "",
        })
        self._record_test_result(0, "Ran 2 tests in 0.01s\n\nOK")
        s2 = stop_hook.handle_stop(self._stop_payload())
        self.assertEqual(s2, {"decision": "allow"})
        t2, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t2["status"], "VERIFIED")

    def test_three_failures_exhaust_budget_and_fourth_prohibited(self) -> None:
        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:3:x", "standard", True, [str(self.ws)])
        for idx, sig_code in enumerate(("AssertionError", "TypeError", "ValueError"), start=1):
            self._record_test_result(1, f"Ran 1 test in 0.01s\n\n{sig_code}", error="exit status 1")
            res = stop_hook.handle_stop(self._stop_payload())
            self.assertEqual(res["decision"], "continue")
            self.assertIn(f"Attempt {idx}/3", res["reason"])

        # 4th stop after 3 failed attempts MUST escalate and allow stop (prohibiting 4th correction).
        self._record_test_result(1, "Ran 1 test in 0.01s\n\nKeyError", error="exit status 1")
        res4 = stop_hook.handle_stop(self._stop_payload())
        self.assertEqual(res4, {"decision": "allow"})
        t_final, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t_final["status"], "ESCALATED")
        self.assertEqual(t_final["correctionAttempts"], 3)

    def test_concurrent_authorizations_never_exceed_budget(self) -> None:
        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:1:conc", "standard", True, [str(self.ws)])

        def auth(i: int) -> bool:
            _, ok, _ = task_mod.authorize_correction_attempt(self.art, "conv-c", f"err:{i}")
            return ok

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(auth, range(12)))

        self.assertEqual(sum(1 for x in outcomes if x), 3)
        t_conc, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t_conc["correctionAttempts"], 3)

    def test_governance_denial_missing_tool_and_cancellation(self) -> None:
        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:1:blk", "standard", True, [str(self.ws)])
        self._record_test_result(1, "tool call denied by pre-tool hook: restricted", error="denied")
        res_gov = stop_hook.handle_stop(self._stop_payload())
        self.assertEqual(res_gov, {"decision": "allow"})
        t_gov, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t_gov["status"], "BLOCKED")
        self.assertEqual(t_gov["correctionAttempts"], 0)

        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:9:can", "standard", True, [str(self.ws)])
        res_can = stop_hook.handle_stop(self._stop_payload(term_reason="USER_CANCELED"))
        self.assertEqual(res_can, {"decision": "allow"})
        t_can, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t_can["status"], "CANCELLED")

    def test_repeated_identical_failure_escalates_early_without_fourth_retry(self) -> None:
        task_mod.begin_or_continue_task(self.art, "conv-c", "user_step:12:rep", "standard", True, [str(self.ws)])
        for idx in (1, 2):
            self._record_test_result(1, "Ran 2 tests in 0.01s\n\nFAILED (failures=1)\nAssertionError: 10 != 20", error="exit status 1")
            res = stop_hook.handle_stop(self._stop_payload())
            self.assertEqual(res["decision"], "continue")
            self.assertIn(f"Attempt {idx}/3", res["reason"])

        # 3rd identical failure with no meaningful progress (attempts==2, repeatedFailureCount==3) escalates immediately.
        self._record_test_result(1, "Ran 2 tests in 0.01s\n\nFAILED (failures=1)\nAssertionError: 10 != 20", error="exit status 1")
        res_esc = stop_hook.handle_stop(self._stop_payload())
        self.assertEqual(res_esc, {"decision": "allow"})
        t_esc, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t_esc["status"], "ESCALATED")
        self.assertEqual(t_esc["terminalOutcome"], "NO_PROGRESS_REPEATED_FAILURE")
        self.assertEqual(t_esc["correctionAttempts"], 2)

        # Subsequent Stop preserves ESCALATED and never authorizes another attempt.
        self.assertEqual(stop_hook.handle_stop(self._stop_payload()), {"decision": "allow"})
        t_after, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t_after["status"], "ESCALATED")
        self.assertEqual(t_after["correctionAttempts"], 2)

    def test_missing_tools_pytest_and_powershell_ruff_produce_blocked_without_install_or_retries(self) -> None:
        # 1. Attempting pip install is hard-denied by PreToolUse governance.
        gov = pre_tool.evaluate_tool_call({
            "conversationId": "conv-c",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pip install pytest ruff"}},
        })
        self.assertEqual(gov["decision"], "deny")

        # 2. python -m pytest missing module -> BLOCKED, 0 retries, terminal VALIDATION_BLOCKED.
        task_mod.begin_or_continue_task(
            self.art, "conv-c", "user_step:20:pyt", "standard", True, [str(self.ws)],
            turn_intent="explicit_validation", explicit_validation=True,
        )
        post_tool.handle_post_tool({
            "conversationId": "conv-c",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 21,
            "toolCall": {"id": "m1", "name": "run_command", "args": {"CommandLine": "python -m pytest tests/fixtures/manual_phase3_missing_tool"}},
            "result": "Command exited with code 1\n\nC:\\Python314\\python.exe: No module named pytest",
            "error": "exit status 1",
        })
        res1 = stop_hook.handle_stop(self._stop_payload(last_input="Run python -m pytest tests/fixtures/manual_phase3_missing_tool"))
        self.assertEqual(res1, {"decision": "allow"})
        t1, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t1["status"], "BLOCKED")
        self.assertEqual(t1["terminalOutcome"], "VALIDATION_BLOCKED")
        self.assertEqual(t1["correctionAttempts"], 0)
        rcpts1, _ = receipts_mod.load_task_receipts(self.art, "conv-c", task_id=t1["taskId"])
        self.assertEqual(rcpts1[-1]["status"], "BLOCKED")
        self.assertEqual(rcpts1[-1]["failureClassification"], "missing_dependency_or_tool")

        # 3. PowerShell CommandNotFoundException (even with exit code 0) -> BLOCKED (never PASS!), 0 retries.
        task_mod.begin_or_continue_task(
            self.art, "conv-c", "user_step:25:ruf", "standard", True, [str(self.ws)],
            turn_intent="explicit_validation", explicit_validation=True,
        )
        post_tool.handle_post_tool({
            "conversationId": "conv-c",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "stepIdx": 26,
            "toolCall": {"id": "m2", "name": "run_command", "args": {"CommandLine": "ruff check tests/fixtures/manual_phase3_missing_tool"}},
            "result": (
                "Command exited with code 0\n\nCommand output:\n"
                "ruff : The term 'ruff' is not recognized as the name of a cmdlet, function, script file, or operable program.\n"
                "+ CategoryInfo : ObjectNotFound: (ruff:String) [], CommandNotFoundException"
            ),
            "error": "",
        })
        res2 = stop_hook.handle_stop(self._stop_payload(last_input="Run ruff check tests/fixtures/manual_phase3_missing_tool"))
        self.assertEqual(res2, {"decision": "allow"})
        t2, _ = task_mod.load_task_state(self.art, "conv-c")
        self.assertEqual(t2["status"], "BLOCKED")
        self.assertEqual(t2["terminalOutcome"], "VALIDATION_BLOCKED")
        self.assertEqual(t2["correctionAttempts"], 0)
        rcpts2, _ = receipts_mod.load_task_receipts(self.art, "conv-c", task_id=t2["taskId"])
        self.assertEqual(rcpts2[-1]["status"], "BLOCKED")
        self.assertEqual(rcpts2[-1]["failureClassification"], "missing_dependency_or_tool")


if __name__ == "__main__":
    unittest.main()
