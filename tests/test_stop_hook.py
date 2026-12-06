"""Subprocess contract tests for Phase 3 PostToolUse and Stop hooks."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


def _run_hook(script_rel: str, stdin_text: str) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-S", script_rel],
        cwd=str(_PLUGIN_ROOT),
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    return proc.returncode, proc.stdout, proc.stderr


class TestStopAndPostToolHooks(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / "repo"
        self.ws.mkdir()
        self.art = str(self.root / "brain" / "conv-sh")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hooks_json_registers_post_tool_use_and_stop(self) -> None:
        cfg = json.loads((_PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))["universal-agent-harness"]
        self.assertIn("PostToolUse", cfg)
        self.assertIn("Stop", cfg)
        self.assertIn("-S ", cfg["PostToolUse"][0]["hooks"][0]["command"])
        self.assertIn("-S ", cfg["Stop"][0]["command"])
        matcher = cfg["PostToolUse"][0]["matcher"]
        compiled = re.compile(f"^(?:{matcher})$")
        for tool in ("run_command", "write_file", "edit_file"):
            self.assertIsNotNone(compiled.fullmatch(tool))
        for ignored in ("read_file", "update_focus", "search_web"):
            self.assertIsNone(compiled.fullmatch(ignored))

    def test_inactive_mode_passthrough_and_malformed_inputs(self) -> None:
        common = {
            "conversationId": "conv-off",
            "artifactDirectoryPath": str(self.root / "brain" / "conv-off"),
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
        }
        code, out, _ = _run_hook("scripts/hook_post_tool.py", json.dumps({**common, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}}))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {})

        code, out, _ = _run_hook("scripts/hook_stop.py", json.dumps({**common, "terminationReason": "NO_TOOL_CALL"}))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"decision": "allow"})

        for script, expected in (("scripts/hook_post_tool.py", {}), ("scripts/hook_stop.py", {"decision": "allow"})):
            c, o, _ = _run_hook(script, "{broken")
            self.assertEqual(c, 0)
            self.assertEqual(json.loads(o), expected)

    def test_active_end_to_end_edit_stales_receipt_and_stop_requires_revalidation(self) -> None:
        state_mod.set_activation(self.art, "conv-sh", True, [str(self.ws)], turn_key="user_step:0:act")
        task_mod.begin_or_continue_task(self.art, "conv-sh", "user_step:2:t1", "standard", True, [str(self.ws)])

        common = {
            "conversationId": "conv-sh",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "lastUserInput": "Fix bug",
        }

        # Pass tests first
        c, o, _ = _run_hook("scripts/hook_post_tool.py", json.dumps({
            **common,
            "stepIdx": 3,
            "toolCall": {"id": "1", "name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": "Command exited with code 0\n\nRan 2 tests in 0.01s\n\nOK",
            "error": "",
        }))
        self.assertEqual(c, 0)
        self.assertEqual(json.loads(o), {})

        # Edit file afterward -> previous receipt becomes STALE
        (self.ws / "app.py").write_text("x = 2\n", encoding="utf-8")
        c, o, _ = _run_hook("scripts/hook_post_tool.py", json.dumps({
            **common,
            "stepIdx": 4,
            "toolCall": {"id": "2", "name": "edit_file", "args": {"Path": str(self.ws / "app.py")}},
            "result": "ok",
            "error": "",
        }))
        self.assertEqual(c, 0)
        self.assertEqual(json.loads(o), {})

        # Stop hook MUST detect stale receipt and return continue
        c, o, _ = _run_hook("scripts/hook_stop.py", json.dumps({
            **common,
            "terminationReason": "NO_TOOL_CALL",
            "executionNum": 0,
            "continuationActive": False,
        }))
        self.assertEqual(c, 0)
        stop_resp = json.loads(o)
        self.assertEqual(stop_resp["decision"], "continue")
        self.assertIn("STALE", stop_resp["reason"])

        # Re-run tests -> fresh receipt matches current sourceFingerprint -> Stop allows!
        _run_hook("scripts/hook_post_tool.py", json.dumps({
            **common,
            "stepIdx": 6,
            "toolCall": {"id": "3", "name": "run_command", "args": {"CommandLine": "python -m unittest"}},
            "result": "Command exited with code 0\n\nRan 2 tests in 0.01s\n\nOK",
            "error": "",
        }))
        c, o, _ = _run_hook("scripts/hook_stop.py", json.dumps({
            **common,
            "terminationReason": "NO_TOOL_CALL",
            "executionNum": 1,
            "continuationActive": False,
        }))
        self.assertEqual(c, 0)
        self.assertEqual(json.loads(o), {"decision": "allow"})

    def test_staleness_flow_from_activation_pass_edit_stale_retest_to_verified(self) -> None:
        tr = self.root / "brain" / "conv-sh" / "transcript.jsonl"
        tr.parent.mkdir(parents=True, exist_ok=True)
        (self.ws / "calculator.py").write_text(
            "def compute_total(q, p):\n    return q * p\n", encoding="utf-8"
        )
        prompt = (
            "/activate-harness First run python -m unittest discover -s tests/fixtures/manual_phase3_staleness -v "
            "to record a passing check; then edit calculator.py to add a short docstring to compute_total and stop "
            "immediately without re-running tests afterward so the Stop hook checks receipt freshness."
        )
        tr.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": prompt}) + "\n", encoding="utf-8")

        c, o, _ = _run_hook("scripts/hook_pre_invocation.py", json.dumps({
            "conversationId": "conv-sh",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "transcriptPath": str(tr),
            "lastUserInput": prompt,
            "initialNumSteps": 1,
            "invocationNum": 0,
        }))
        self.assertEqual(c, 0)
        self.assertIn("Phase 3 Validation", o)

        common = {
            "conversationId": "conv-sh",
            "artifactDirectoryPath": self.art,
            "workspacePaths": [str(self.ws)],
            "cwd": str(self.ws),
            "lastUserInput": prompt,
        }

        # 1. Baseline tests pass -> passing receipt recorded
        _run_hook("scripts/hook_post_tool.py", json.dumps({
            **common,
            "stepIdx": 3,
            "toolCall": {"id": "1", "name": "run_command", "args": {"CommandLine": "python -m unittest discover -s tests/fixtures/manual_phase3_staleness -v"}},
            "result": "Command exited with code 0\n\nRan 3 tests in 0.01s\n\nOK",
            "error": "",
        }))
        st1, _ = task_mod.load_task_state(self.art, "conv-sh")
        self.assertEqual(len(st1["receiptIds"]), 1)
        rcpt_1 = st1["receiptIds"][0]

        # 2. Source edit afterward -> fingerprint updates, rcpt_1 becomes STALE
        (self.ws / "calculator.py").write_text(
            "def compute_total(q, p):\n    \"\"\"Compute total.\"\"\"\n    return q * p\n", encoding="utf-8"
        )
        _run_hook("scripts/hook_post_tool.py", json.dumps({
            **common,
            "stepIdx": 4,
            "toolCall": {"id": "2", "name": "edit_file", "args": {"Path": str(self.ws / "calculator.py")}},
            "result": "ok",
            "error": "",
        }))

        # 3. Stop rejects stale receipt and triggers automatic continuation
        c, o, _ = _run_hook("scripts/hook_stop.py", json.dumps({
            **common,
            "terminationReason": "NO_TOOL_CALL",
            "executionNum": 0,
            "continuationActive": False,
        }))
        self.assertEqual(c, 0)
        stop1 = json.loads(o)
        self.assertEqual(stop1["decision"], "continue")
        self.assertIn("STALE", stop1["reason"])
        self.assertIn("Attempt 1/3", stop1["reason"])

        # 4. Revalidation generates fresh passing receipt -> VERIFIED
        _run_hook("scripts/hook_post_tool.py", json.dumps({
            **common,
            "stepIdx": 6,
            "toolCall": {"id": "3", "name": "run_command", "args": {"CommandLine": "python -m unittest discover -s tests/fixtures/manual_phase3_staleness -v"}},
            "result": "Command exited with code 0\n\nRan 3 tests in 0.01s\n\nOK",
            "error": "",
        }))
        c, o, _ = _run_hook("scripts/hook_stop.py", json.dumps({
            **common,
            "terminationReason": "NO_TOOL_CALL",
            "executionNum": 1,
            "continuationActive": False,
        }))
        self.assertEqual(c, 0)
        self.assertEqual(json.loads(o), {"decision": "allow"})

        st_final, _ = task_mod.load_task_state(self.art, "conv-sh")
        self.assertEqual(st_final["status"], "VERIFIED")
        self.assertEqual(st_final["terminalOutcome"], "ALL_CRITERIA_VERIFIED")
        self.assertEqual(st_final["correctionAttempts"], 1)
        self.assertEqual(len(st_final["receiptIds"]), 2)
        self.assertNotEqual(st_final["receiptIds"][1], rcpt_1)


if __name__ == "__main__":
    unittest.main()
