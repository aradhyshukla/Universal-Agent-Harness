"""Unit tests for activation/deactivation command safety, transcript turn-id, and deduplication."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "universal-agent-harness" / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_pre_invocation as pre_inv  # noqa: E402
import hook_session_start as sess_start  # noqa: E402
import state as state_mod  # noqa: E402


class TestActivationControls(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.art_dir = str(self.root / "brain" / "conv-1")
        self.ws = [str(self.root / "repo")]
        self.transcript_path = self.root / "brain" / "conv-1" / ".system_generated" / "logs" / "transcript.jsonl"
        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_transcript(self, records: list[dict | str]) -> None:
        lines = [json.dumps(r) if isinstance(r, dict) else r for r in records]
        self.transcript_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    def _payload(
        self,
        user_input: object,
        initial_steps: object = 1,
        inv_num: object = 0,
        transcript_path: str | None = None,
    ) -> dict:
        return {
            "conversationId": "conv-1",
            "artifactDirectoryPath": self.art_dir,
            "workspacePaths": self.ws,
            "transcriptPath": str(self.transcript_path) if transcript_path is None else transcript_path,
            "lastUserInput": user_input,
            "initialNumSteps": initial_steps,
            "invocationNum": inv_num,
        }

    def _assert_minimal_system_message(self, resp: dict) -> str:
        self.assertIn("injectSteps", resp)
        self.assertGreater(len(resp["injectSteps"]), 0)
        step = resp["injectSteps"][0]
        self.assertIn("systemMessage", step)
        sm = step["systemMessage"]
        self.assertIsInstance(sm, dict)
        self.assertNotIn("metadata", sm, "systemMessage must omit unsupported metadata.user_markdown")
        msg = sm.get("systemMessage")
        self.assertIsInstance(msg, str)
        return msg

    def test_exact_activation_and_deactivation_commands(self) -> None:
        self._write_transcript([{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        resp_act = pre_inv.handle_pre_invocation(self._payload("/activate-harness", initial_steps=1, inv_num=0))
        msg = self._assert_minimal_system_message(resp_act)
        self.assertIn("ACTIVE", msg)
        st, _ = state_mod.load_state(self.art_dir, "conv-1", self.ws)
        self.assertTrue(st["active"])

        # Subsequent turn preserves active mode and injects core prompt.
        self._write_transcript([
            {"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"},
            {"step_index": 1, "type": "SYSTEM_MESSAGE"},
            {"step_index": 2, "type": "PLANNER_RESPONSE"},
            {"step_index": 3, "type": "USER_INPUT", "content": "Implement login endpoint"},
        ])
        resp_next = pre_inv.handle_pre_invocation(self._payload("Implement login endpoint", initial_steps=4, inv_num=1))
        self._assert_minimal_system_message(resp_next)

        # Repeated invocation within the same active turn avoids duplicate injection even as initialNumSteps advances.
        self._write_transcript([
            {"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"},
            {"step_index": 1, "type": "SYSTEM_MESSAGE"},
            {"step_index": 2, "type": "PLANNER_RESPONSE"},
            {"step_index": 3, "type": "USER_INPUT", "content": "Implement login endpoint"},
            {"step_index": 4, "type": "SYSTEM_MESSAGE"},
            {"step_index": 5, "type": "PLANNER_RESPONSE"},
            {"step_index": 6, "type": "GENERIC"},
        ])
        resp_loop = pre_inv.handle_pre_invocation(self._payload("Implement login endpoint", initial_steps=7, inv_num=2))
        self.assertEqual(resp_loop, {})

        # Deactivate returns minimal deactivation instruction; subsequent turns return {}.
        self._write_transcript([
            {"step_index": 3, "type": "USER_INPUT", "content": "Implement login endpoint"},
            {"step_index": 6, "type": "GENERIC"},
            {"step_index": 7, "type": "USER_INPUT", "content": "/stop-harness"},
        ])
        resp_stop = pre_inv.handle_pre_invocation(self._payload("/stop-harness", initial_steps=8, inv_num=3))
        stop_msg = self._assert_minimal_system_message(resp_stop)
        self.assertIn("INACTIVE", stop_msg)
        st2, _ = state_mod.load_state(self.art_dir, "conv-1", self.ws)
        self.assertFalse(st2["active"])

        self._write_transcript([
            {"step_index": 7, "type": "USER_INPUT", "content": "/stop-harness"},
            {"step_index": 8, "type": "SYSTEM_MESSAGE"},
            {"step_index": 9, "type": "PLANNER_RESPONSE"},
            {"step_index": 10, "type": "USER_INPUT", "content": "List files"},
        ])
        resp_after = pre_inv.handle_pre_invocation(self._payload("List files", initial_steps=11, inv_num=4))
        self.assertEqual(resp_after, {})

    def test_advancing_initial_num_steps_and_identical_prompts_across_turns(self) -> None:
        # Turn 0: /activate-harness with trailing task + tool loop where initialNumSteps advances 1 -> 4 -> 7.
        self._write_transcript([{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness run checks"}])
        r0 = pre_inv.handle_pre_invocation(self._payload("/activate-harness run checks", initial_steps=1, inv_num=0))
        self._assert_minimal_system_message(r0)

        self._write_transcript([
            {"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness run checks"},
            {"step_index": 1, "type": "SYSTEM_MESSAGE"},
            {"step_index": 2, "type": "PLANNER_RESPONSE"},
            {"step_index": 3, "type": "GENERIC"},
        ])
        self.assertEqual(
            pre_inv.handle_pre_invocation(self._payload("/activate-harness run checks", initial_steps=4, inv_num=1)),
            {},
        )

        # Turn 1: identical prompt "continue" with multiple tool-loop invocations (initialNumSteps 5 -> 8 -> 11).
        self._write_transcript([
            {"step_index": 3, "type": "GENERIC"},
            {"step_index": 4, "type": "USER_INPUT", "content": "continue"},
        ])
        r1 = pre_inv.handle_pre_invocation(self._payload("continue", initial_steps=5, inv_num=2))
        self._assert_minimal_system_message(r1)

        self._write_transcript([
            {"step_index": 4, "type": "USER_INPUT", "content": "continue"},
            {"step_index": 5, "type": "SYSTEM_MESSAGE"},
            {"step_index": 6, "type": "PLANNER_RESPONSE"},
            {"step_index": 7, "type": "GENERIC"},
        ])
        self.assertEqual(pre_inv.handle_pre_invocation(self._payload("continue", initial_steps=8, inv_num=3)), {})

        self._write_transcript([
            {"step_index": 4, "type": "USER_INPUT", "content": "continue"},
            {"step_index": 7, "type": "GENERIC"},
            {"step_index": 8, "type": "PLANNER_RESPONSE"},
            {"step_index": 9, "type": "GENERIC"},
            {"step_index": 10, "type": "GENERIC"},
        ])
        self.assertEqual(pre_inv.handle_pre_invocation(self._payload("continue", initial_steps=11, inv_num=4)), {})

        # Turn 2: identical prompt "continue" in a brand-new turn (USER_INPUT step_index 11) MUST inject once.
        self._write_transcript([
            {"step_index": 10, "type": "GENERIC"},
            {"step_index": 11, "type": "USER_INPUT", "content": "continue"},
        ])
        r2 = pre_inv.handle_pre_invocation(self._payload("continue", initial_steps=12, inv_num=5))
        self._assert_minimal_system_message(r2)

        self._write_transcript([
            {"step_index": 11, "type": "USER_INPUT", "content": "continue"},
            {"step_index": 12, "type": "SYSTEM_MESSAGE"},
            {"step_index": 13, "type": "PLANNER_RESPONSE"},
            {"step_index": 14, "type": "GENERIC"},
        ])
        self.assertEqual(pre_inv.handle_pre_invocation(self._payload("continue", initial_steps=15, inv_num=6)), {})

        st, _ = state_mod.load_state(self.art_dir, "conv-1", self.ws)
        self.assertTrue(st["active"])
        self.assertTrue(st["lastInjectedTurnKey"].startswith("user_step:11:"))

    def test_missing_incomplete_and_malformed_transcripts_fail_safe(self) -> None:
        self._write_transcript([{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        pre_inv.handle_pre_invocation(self._payload("/activate-harness", initial_steps=1, inv_num=0))

        # 1. Missing transcript file -> conservative fallback preserves active instructions.
        r_missing = pre_inv.handle_pre_invocation(
            self._payload("work", initial_steps=3, inv_num=1, transcript_path=str(self.root / "missing.jsonl"))
        )
        self._assert_minimal_system_message(r_missing)

        # 2. Empty transcript file -> conservative fallback preserves active instructions.
        self._write_transcript([])
        r_empty = pre_inv.handle_pre_invocation(self._payload("work", initial_steps=3, inv_num=2))
        self._assert_minimal_system_message(r_empty)

        # 3. Partial / malformed JSONL tail -> ignores partial line, detects step lag, fails safe.
        self._write_transcript([
            {"step_index": 1, "type": "USER_INPUT", "content": "work"},
            '{"step_index": 2, "type": "GENE',
        ])
        r_partial = pre_inv.handle_pre_invocation(self._payload("work", initial_steps=3, inv_num=3))
        self._assert_minimal_system_message(r_partial)

        # 4. Bounded reverse scan cap (>512KB of trailing GENERIC steps without USER_INPUT) fails safe cleanly.
        big_payload = "x" * 60000
        self._write_transcript(
            [{"step_index": 0, "type": "USER_INPUT", "content": "old"}]
            + [{"step_index": i, "type": "GENERIC", "content": big_payload} for i in range(1, 12)]
        )
        r_big = pre_inv.handle_pre_invocation(self._payload("work", initial_steps=12, inv_num=4))
        self._assert_minimal_system_message(r_big)

    def test_delayed_transcript_availability_fails_safe(self) -> None:
        self._write_transcript([{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        pre_inv.handle_pre_invocation(self._payload("/activate-harness", initial_steps=1, inv_num=0))

        # Turn 1 injects and records user_step:10:<hash>.
        self._write_transcript([{"step_index": 10, "type": "USER_INPUT", "content": "continue"}])
        r1 = pre_inv.handle_pre_invocation(self._payload("continue", initial_steps=11, inv_num=1))
        self._assert_minimal_system_message(r1)

        # Turn 2 sends identical "continue" at initialNumSteps=20, but transcript on disk is delayed at step 14.
        self._write_transcript([
            {"step_index": 10, "type": "USER_INPUT", "content": "continue"},
            {"step_index": 14, "type": "GENERIC", "content": "prior tool output"},
        ])
        r2 = pre_inv.handle_pre_invocation(self._payload("continue", initial_steps=20, inv_num=5))
        # Must NOT wrongly suppress Turn 2 based on stale USER_INPUT step 10.
        self._assert_minimal_system_message(r2)

    def test_inactive_mode_fast_path_skips_transcript_scan(self) -> None:
        self._write_transcript([{"step_index": 0, "type": "USER_INPUT", "content": "hello"}])
        with mock.patch.object(
            pre_inv,
            "_read_latest_user_turn_step",
            side_effect=AssertionError("Inactive mode must not scan transcriptPath"),
        ):
            resp = pre_inv.handle_pre_invocation(self._payload("hello", initial_steps=1, inv_num=0))
        self.assertEqual(resp, {})

    def test_error_notification_minimal_schema_without_metadata(self) -> None:
        pi_warn = pre_inv._warning_response("STATE_ERROR")
        pi_msg = self._assert_minimal_system_message(pi_warn)
        self.assertIn("STATE_ERROR", pi_msg)

        ss_warn = sess_start._warning_response("STATE_ERROR")
        ss_msg = self._assert_minimal_system_message(ss_warn)
        self.assertIn("STATE_ERROR", ss_msg)

    def test_missing_or_malformed_turn_identifiers_handled_safely(self) -> None:
        self._write_transcript([{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        pre_inv.handle_pre_invocation(self._payload("/activate-harness", initial_steps=1, inv_num=0))

        for bad_steps, bad_inv in (
            (None, 2),
            ("not-an-int", "also-bad"),
            (-1, -5),
            (True, False),
        ):
            resp = pre_inv.handle_pre_invocation(
                self._payload("work on task", initial_steps=bad_steps, inv_num=bad_inv)
            )
            self._assert_minimal_system_message(resp)
            st, _ = state_mod.load_state(self.art_dir, "conv-1", self.ws)
            self.assertTrue(st["active"])

        resp_non_str = pre_inv.handle_pre_invocation(self._payload(None, initial_steps=12, inv_num=7))
        self._assert_minimal_system_message(resp_non_str)

    def test_unsupported_aliases_do_not_activate(self) -> None:
        for alias in ("/activate harness", "/stop harness", "/enable-harness", "/harness activate"):
            resp = pre_inv.handle_pre_invocation(self._payload(alias, initial_steps=1))
            self.assertEqual(resp, {}, f"Alias {alias!r} must not activate")
            st, _ = state_mod.load_state(self.art_dir, "conv-1", self.ws)
            self.assertFalse(st["active"])

    def test_embedded_quoted_codeblock_and_tool_output_do_not_activate(self) -> None:
        non_invocations = [
            "Please explain how /activate-harness works.",
            '"/activate-harness"',
            "`/activate-harness`",
            "```\n/activate-harness\n```",
            "> /activate-harness",
            "[tool output]: command was /activate-harness",
            "/activate-harnessing the system",
        ]
        for text in non_invocations:
            action, _ = pre_inv.parse_harness_command(text)
            self.assertIsNone(action, f"Unexpectedly parsed command from {text!r}")
            resp = pre_inv.handle_pre_invocation(self._payload(text, initial_steps=2))
            self.assertEqual(resp, {})

    def test_same_turn_idempotent_activation_and_deactivation(self) -> None:
        self._write_transcript([{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        r1 = pre_inv.handle_pre_invocation(self._payload("/activate-harness", initial_steps=1, inv_num=0))
        self._write_transcript([
            {"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"},
            {"step_index": 1, "type": "PLANNER_RESPONSE"},
            {"step_index": 2, "type": "GENERIC"},
        ])
        r2 = pre_inv.handle_pre_invocation(self._payload("/activate-harness", initial_steps=3, inv_num=1))
        self._assert_minimal_system_message(r1)
        self.assertEqual(r2, {})

        self._write_transcript([
            {"step_index": 2, "type": "GENERIC"},
            {"step_index": 3, "type": "USER_INPUT", "content": "/stop-harness"},
        ])
        d1 = pre_inv.handle_pre_invocation(self._payload("/stop-harness", initial_steps=4, inv_num=2))
        self._write_transcript([
            {"step_index": 3, "type": "USER_INPUT", "content": "/stop-harness"},
            {"step_index": 4, "type": "PLANNER_RESPONSE"},
            {"step_index": 5, "type": "GENERIC"},
        ])
        d2 = pre_inv.handle_pre_invocation(self._payload("/stop-harness", initial_steps=6, inv_num=3))
        self._assert_minimal_system_message(d1)
        self.assertEqual(d2, {})


if __name__ == "__main__":
    unittest.main()
