"""Durable Phase 3 / 3.4 end-to-end multi-hook simulation (stdlib only)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = _REPO_ROOT / "universal-agent-harness" / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_post_tool as post_tool  # noqa: E402
import hook_pre_invocation as pre_inv  # noqa: E402
import hook_pre_tool as pre_tool  # noqa: E402
import hook_session_start as sess_start  # noqa: E402
import hook_stop as stop_hook  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


def _append_user_turn(transcript: Path, step: int, text: str) -> None:
    transcript.parent.mkdir(parents=True, exist_ok=True)
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"step_index": step, "type": "USER_INPUT", "content": text}) + "\n")


def run_simulation() -> dict[str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws = root / "repo"
        ws.mkdir()
        (ws / "app.py").write_text("def add(a, b): return a - b\n", encoding="utf-8")
        (ws / "tests").mkdir()
        (ws / "tests" / "test_app.py").write_text(
            "import unittest\nfrom app import add\nclass T(unittest.TestCase):\n"
            "    def test_add(self): self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
        )

        art_a = str(root / "brain" / "conv-a")
        art_b = str(root / "brain" / "conv-b")
        tr_a = root / "brain" / "conv-a" / "transcript.jsonl"
        tr_b = root / "brain" / "conv-b" / "transcript.jsonl"

        # 1. Inactive baseline conv-b
        sess_start.handle_session_start({"conversationId": "conv-b", "artifactDirectoryPath": art_b, "workspacePaths": [str(ws)]})
        _append_user_turn(tr_b, 0, "List files")
        assert pre_inv.handle_pre_invocation({"conversationId": "conv-b", "artifactDirectoryPath": art_b, "workspacePaths": [str(ws)], "transcriptPath": str(tr_b), "lastUserInput": "List files", "initialNumSteps": 1}) == {}
        assert stop_hook.handle_stop({"conversationId": "conv-b", "artifactDirectoryPath": art_b, "workspacePaths": [str(ws)], "lastUserInput": "List files"}) == {"decision": "allow"}

        # 2. Explicit validation on activation -> PASS -> VERIFIED -> read-only preservation
        sess_start.handle_session_start({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)]})
        p_exp = "/activate-harness Run python -m unittest discover -s tests -v and report whether all 4 tests pass."
        _append_user_turn(tr_a, 0, p_exp)
        r_act = pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": p_exp, "initialNumSteps": 1})
        assert "Phase 3 Validation" in r_act["injectSteps"][0]["systemMessage"]["systemMessage"]
        st0, _ = task_mod.load_task_state(art_a, "conv-a")
        assert st0["status"] == "EXECUTING" and st0["requiresValidation"] is True

        # PreToolUse protects harness receipts/task_state
        assert pre_tool.evaluate_tool_call({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "toolCall": {"name": "write_file", "args": {"Path": f"{art_a}/harness/task_state.json"}}})["decision"] == "deny"

        post_tool.handle_post_tool({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "stepIdx": 3, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest discover -s tests -v"}}, "result": "Command exited with code 0\n\nRan 4 tests in 0.01s\n\nOK", "error": ""})
        assert stop_hook.handle_stop({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "lastUserInput": p_exp}) == {"decision": "allow"}
        st_ver, _ = task_mod.load_task_state(art_a, "conv-a")
        assert st_ver["status"] == "VERIFIED" and st_ver["terminalOutcome"] == "ALL_CRITERIA_VERIFIED"

        p_insp = "Inspect harness/task_state.json and confirm status and terminalOutcome."
        _append_user_turn(tr_a, 5, p_insp)
        pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": p_insp, "initialNumSteps": 6})
        assert stop_hook.handle_stop({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "lastUserInput": p_insp}) == {"decision": "allow"}
        st_pres, _ = task_mod.load_task_state(art_a, "conv-a")
        assert st_pres["taskId"] == st_ver["taskId"] and st_pres["status"] == "VERIFIED"

        # 3. Failing unittest -> Attempt 1/3 -> edit fix -> PASS -> VERIFIED
        p_fix = "Fix add() in app.py and verify unittest passes."
        _append_user_turn(tr_a, 8, p_fix)
        pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": p_fix, "initialNumSteps": 9})
        post_tool.handle_post_tool({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "stepIdx": 10, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}, "result": "Command exited with code 1\n\nFAILED (failures=1)\nAssertionError", "error": "exit status 1"})
        st_c1 = stop_hook.handle_stop({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "lastUserInput": p_fix})
        assert st_c1["decision"] == "continue" and "Attempt 1/3" in st_c1["reason"]

        (ws / "app.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
        post_tool.handle_post_tool({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "stepIdx": 12, "toolCall": {"name": "edit_file", "args": {"Path": str(ws / "app.py")}}, "result": "ok", "error": ""})
        post_tool.handle_post_tool({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "stepIdx": 13, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}, "result": "Command exited with code 0\n\nRan 1 test in 0.01s\n\nOK", "error": ""})
        assert stop_hook.handle_stop({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "lastUserInput": p_fix}) == {"decision": "allow"}
        st_fixed, _ = task_mod.load_task_state(art_a, "conv-a")
        assert st_fixed["status"] == "VERIFIED" and st_fixed["correctionAttempts"] == 1

        # 3b. Missing tool -> BLOCKED, followed by exact multiline coordinated-negation inspection preserving BLOCKED
        p_miss = "Run python -m pytest tests/test_app.py without installing packages."
        _append_user_turn(tr_a, 14, p_miss)
        pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": p_miss, "initialNumSteps": 15})
        post_tool.handle_post_tool({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "stepIdx": 16, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m pytest tests/test_app.py"}}, "result": "Command exited with code 1\n\nNo module named pytest", "error": "exit status 1"})
        assert stop_hook.handle_stop({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "lastUserInput": p_miss}) == {"decision": "allow"}
        st_blk, _ = task_mod.load_task_state(art_a, "conv-a")
        assert st_blk["status"] == "BLOCKED" and st_blk["terminalOutcome"] == "VALIDATION_BLOCKED"

        p_ro_multi = (
            "Inspect your existing harness/task_state.json and both verification receipts using read-only tools.\n\n"
            "Report:\n\ntaskId\nstatus\nterminalOutcome\ncorrectionAttempts\n\n"
            "Do not run tests, install packages, modify files or initiate corrections."
        )
        _append_user_turn(tr_a, 18, p_ro_multi)
        r_multi = pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": p_ro_multi, "initialNumSteps": 19})
        assert "Phase 3 Validation" not in r_multi["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert stop_hook.handle_stop({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "cwd": str(ws), "lastUserInput": p_ro_multi}) == {"decision": "allow"}
        st_blk_after, _ = task_mod.load_task_state(art_a, "conv-a")
        assert st_blk_after["taskId"] == st_blk["taskId"] and st_blk_after["status"] == "BLOCKED"

        # 3c. Deactivation after a completed terminal task (BLOCKED) MUST preserve BLOCKED, not overwrite to CANCELLED.
        _append_user_turn(tr_a, 20, "/stop-harness")
        pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": "/stop-harness", "initialNumSteps": 21})
        st_blk_deact, _ = task_mod.load_task_state(art_a, "conv-a")
        assert st_blk_deact["status"] == "BLOCKED" and st_blk_deact["terminalOutcome"] == "VALIDATION_BLOCKED"

        # Re-activate for step 4 unfinished cancellation check
        _append_user_turn(tr_a, 22, "/activate-harness")
        pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": "/activate-harness", "initialNumSteps": 23})

        # 4. Deactivation cancels unfinished task & restores inactive mode
        p_new = "Refactor app.py"
        _append_user_turn(tr_a, 25, p_new)
        pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": p_new, "initialNumSteps": 26})
        _append_user_turn(tr_a, 28, "/stop-harness")
        pre_inv.handle_pre_invocation({"conversationId": "conv-a", "artifactDirectoryPath": art_a, "workspacePaths": [str(ws)], "transcriptPath": str(tr_a), "lastUserInput": "/stop-harness", "initialNumSteps": 29})
        st_can, _ = task_mod.load_task_state(art_a, "conv-a")
        sess_a, _ = state_mod.load_state(art_a, "conv-a", [str(ws)])
        assert st_can["status"] == "CANCELLED" and sess_a["active"] is False

    return {"status": "PASS", "summary": "E2E_SIMULATION: PASS"}


if __name__ == "__main__":
    print(json.dumps(run_simulation(), indent=2))
