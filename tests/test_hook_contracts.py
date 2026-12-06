"""End-to-end subprocess hook contract, schema, matcher, and error-boundary tests."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_pre_invocation as pre_inv  # noqa: E402
import hook_pre_tool as pre_tool  # noqa: E402
import hook_session_start as sess_start  # noqa: E402

_VALID_PRETOOL_DECISIONS = frozenset({"allow", "deny"})


def _run_hook(script_rel: str, stdin_text: str, use_dash_s: bool = True) -> tuple[int, str, str, float]:
    cmd = [sys.executable, "-S", script_rel] if use_dash_s else [sys.executable, script_rel]
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=str(_PLUGIN_ROOT),
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return proc.returncode, proc.stdout, proc.stderr, elapsed_ms


class TestHookContracts(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.art_dir = str(self.root / "brain with spaces" / "café" / "conv-e2e")
        self.ws_dir = str(self.root / "repo with spaces")
        Path(self.ws_dir).mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_valid_pretool_schema(self, response: dict) -> None:
        self.assertIsInstance(response, dict)
        self.assertIn("decision", response, "PreToolUse response MUST include required 'decision' field")
        self.assertIn(response["decision"], _VALID_PRETOOL_DECISIONS)
        if "reason" in response:
            self.assertIsInstance(response["reason"], str)

    def _assert_valid_inject_steps_schema(self, response: dict) -> None:
        self.assertIsInstance(response, dict)
        self.assertIn("injectSteps", response)
        self.assertIsInstance(response["injectSteps"], list)
        self.assertGreater(len(response["injectSteps"]), 0)
        step = response["injectSteps"][0]
        self.assertIn("systemMessage", step)
        self.assertIsInstance(step["systemMessage"], dict)
        self.assertNotIn("metadata", step["systemMessage"])
        self.assertIsInstance(step["systemMessage"].get("systemMessage"), str)

    def test_session_start_pre_invocation_pre_tool_contracts(self) -> None:
        transcript_file = Path(self.art_dir) / "transcript.jsonl"
        transcript_file.parent.mkdir(parents=True, exist_ok=True)
        common = {
            "conversationId": "conv-e2e",
            "workspacePaths": [self.ws_dir],
            "transcriptPath": str(transcript_file),
            "artifactDirectoryPath": self.art_dir,
            "modelName": "auto",
            "cwd": self.ws_dir,
        }

        def write_steps(steps: list[dict]) -> None:
            transcript_file.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")

        # 1. SessionStart initializes inactive state and outputs {}.
        code, out, _, ms_ss = _run_hook("scripts/hook_session_start.py", json.dumps({**common, "hookEventName": "SessionStart"}))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {})

        # 2. Inactive PreInvocation returns {} and inactive PreToolUse returns {"decision": "allow"} (never {}).
        write_steps([{"step_index": 0, "type": "USER_INPUT", "content": "Hello"}])
        code, out, _, ms_pi_off = _run_hook(
            "scripts/hook_pre_invocation.py",
            json.dumps({**common, "hookEventName": "PreInvocation", "lastUserInput": "Hello", "invocationNum": 0, "initialNumSteps": 1}),
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {})

        code, out, _, ms_pt_off = _run_hook(
            "scripts/hook_pre_tool.py",
            json.dumps({
                **common,
                "hookEventName": "PreToolUse",
                "stepIdx": 1,
                "toolCall": {"id": "t0", "name": "read_file", "args": {"Path": str(Path(self.ws_dir) / "README.md")}},
            }),
        )
        self.assertEqual(code, 0)
        pt_off = json.loads(out)
        self._assert_valid_pretool_schema(pt_off)
        self.assertEqual(pt_off, {"decision": "allow"})

        # 3. Activate via /activate-harness (minimal systemMessage, no metadata.user_markdown).
        write_steps([
            {"step_index": 0, "type": "USER_INPUT", "content": "Hello"},
            {"step_index": 1, "type": "PLANNER_RESPONSE"},
            {"step_index": 2, "type": "USER_INPUT", "content": "/activate-harness"},
        ])
        code, out, _, ms_pi_act = _run_hook(
            "scripts/hook_pre_invocation.py",
            json.dumps({**common, "hookEventName": "PreInvocation", "lastUserInput": "/activate-harness", "invocationNum": 1, "initialNumSteps": 3}),
        )
        self.assertEqual(code, 0)
        act_json = json.loads(out)
        self._assert_valid_inject_steps_schema(act_json)

        # 3b. Active follow-up turn injects once and deduplicates across tool loops with advancing initialNumSteps.
        write_steps([
            {"step_index": 2, "type": "USER_INPUT", "content": "/activate-harness"},
            {"step_index": 3, "type": "SYSTEM_MESSAGE"},
            {"step_index": 4, "type": "PLANNER_RESPONSE"},
            {"step_index": 5, "type": "USER_INPUT", "content": "check files"},
        ])
        code, out, _, _ = _run_hook(
            "scripts/hook_pre_invocation.py",
            json.dumps({**common, "hookEventName": "PreInvocation", "lastUserInput": "check files", "invocationNum": 2, "initialNumSteps": 6}),
        )
        self.assertEqual(code, 0)
        self._assert_valid_inject_steps_schema(json.loads(out))

        write_steps([
            {"step_index": 5, "type": "USER_INPUT", "content": "check files"},
            {"step_index": 6, "type": "SYSTEM_MESSAGE"},
            {"step_index": 7, "type": "PLANNER_RESPONSE"},
            {"step_index": 8, "type": "GENERIC"},
        ])
        code, out, _, _ = _run_hook(
            "scripts/hook_pre_invocation.py",
            json.dumps({**common, "hookEventName": "PreInvocation", "lastUserInput": "check files", "invocationNum": 3, "initialNumSteps": 9}),
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {})

        # 4. Active PreToolUse enforces fail-closed deny on guarded operations and allow on routine workspace ops.
        code, out, _, ms_pt_deny = _run_hook(
            "scripts/hook_pre_tool.py",
            json.dumps({
                **common,
                "hookEventName": "PreToolUse",
                "stepIdx": 4,
                "toolCall": {"id": "t1", "name": "edit_file", "args": {"Path": str(_PLUGIN_ROOT / "hooks.json")}},
            }),
        )
        self.assertEqual(code, 0)
        pt_deny = json.loads(out)
        self._assert_valid_pretool_schema(pt_deny)
        self.assertEqual(pt_deny["decision"], "deny")

        code, out, _, ms_pt_high_risk = _run_hook(
            "scripts/hook_pre_tool.py",
            json.dumps({
                **common,
                "hookEventName": "PreToolUse",
                "stepIdx": 5,
                "toolCall": {"id": "t2", "name": "run_command", "args": {"CommandLine": "rm -rf ./tmp"}},
            }),
        )
        self.assertEqual(code, 0)
        pt_high_risk = json.loads(out)
        self._assert_valid_pretool_schema(pt_high_risk)
        self.assertEqual(pt_high_risk["decision"], "deny")

        code, out, _, _ = _run_hook(
            "scripts/hook_pre_tool.py",
            json.dumps({
                **common,
                "hookEventName": "PreToolUse",
                "stepIdx": 6,
                "toolCall": {"id": "t2b", "name": "read_file", "args": {"Path": str(Path(self.ws_dir) / "app.py")}},
            }),
        )
        self.assertEqual(code, 0)
        pt_routine = json.loads(out)
        self._assert_valid_pretool_schema(pt_routine)
        self.assertEqual(pt_routine, {"decision": "allow"})

        # 5. Deactivate via /stop-harness and verify PreToolUse returns {"decision": "allow"} (not {}).
        code, out, _, _ = _run_hook(
            "scripts/hook_pre_invocation.py",
            json.dumps({**common, "hookEventName": "PreInvocation", "lastUserInput": "/stop-harness", "invocationNum": 2, "initialNumSteps": 7}),
        )
        self.assertEqual(code, 0)
        stop_json = json.loads(out)
        self._assert_valid_inject_steps_schema(stop_json)
        self.assertIn("INACTIVE", stop_json["injectSteps"][0]["systemMessage"]["systemMessage"])

        code, out, _, _ = _run_hook(
            "scripts/hook_pre_tool.py",
            json.dumps({
                **common,
                "hookEventName": "PreToolUse",
                "stepIdx": 8,
                "toolCall": {"id": "t3", "name": "invoke_subagent", "args": {"TypeName": "self"}},
            }),
        )
        self.assertEqual(code, 0)
        pt_after = json.loads(out)
        self._assert_valid_pretool_schema(pt_after)
        self.assertEqual(pt_after, {"decision": "allow"})

        for label, ms in (
            ("SessionStart", ms_ss),
            ("PreInvocation_off", ms_pi_off),
            ("PreTool_off", ms_pt_off),
            ("PreInvocation_act", ms_pi_act),
            ("PreTool_deny", ms_pt_deny),
            ("PreTool_high_risk", ms_pt_high_risk),
        ):
            self.assertLess(ms, 5000.0, f"{label} exceeded 5s safety ceiling: {ms:.1f}ms")

    def test_hooks_json_narrowed_matcher_and_dash_s(self) -> None:
        hooks_cfg = json.loads((_PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))
        spec = hooks_cfg["universal-agent-harness"]

        for event in ("SessionStart", "PreInvocation"):
            self.assertIn("-S ", spec[event][0]["command"])

        pre_tool_groups = spec["PreToolUse"]
        self.assertEqual(len(pre_tool_groups), 1)
        matcher = pre_tool_groups[0]["matcher"]
        self.assertNotEqual(matcher, "*")
        self.assertNotEqual(matcher, "")
        self.assertIn("-S ", pre_tool_groups[0]["hooks"][0]["command"])

        compiled = re.compile(f"^(?:{matcher})$")

        governed_tools = [
            "read_file",
            "write_file",
            "edit_file",
            "view_file",
            "write_to_file",
            "replace_file_content",
            "multi_replace_file_content",
            "delete_file",
            "list_dir",
            "find_by_name",
            "grep_search",
            "run_command",
            "send_command_input",
            "manage_task",
            "invoke_subagent",
            "define_subagent",
            "manage_subagents",
            "run_workflow",
            "swarm",
            "send_message",
            "post_message",
            "schedule",
            "call_mcp_tool",
            "mcp_github_get_issue",
        ]
        for tool in governed_tools:
            self.assertIsNotNone(compiled.fullmatch(tool), f"Governed tool '{tool}' must match PreToolUse matcher")

        harmless_ui_metadata_tools = [
            "update_focus",
            "update_steps",
            "ask_question",
            "search_web",
            "search_marketplace",
            "list_plugin_accounts",
            "list_resources",
        ]
        for tool in harmless_ui_metadata_tools:
            self.assertIsNone(compiled.fullmatch(tool), f"Harmless UI/metadata tool '{tool}' should be excluded")

    def test_malformed_and_unexpected_errors_notify_without_leaking_secrets(self) -> None:
        # Malformed JSON must not produce silent {} on SessionStart/PreInvocation or allow/{} on PreToolUse.
        for script in ("scripts/hook_session_start.py", "scripts/hook_pre_invocation.py"):
            code, out, _, _ = _run_hook(script, "{broken json")
            self.assertEqual(code, 0)
            parsed = json.loads(out)
            self._assert_valid_inject_steps_schema(parsed)
            msg = parsed["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("INVALID_INPUT", msg)
            self.assertNotIn("{broken", msg)

        code, out, _, _ = _run_hook("scripts/hook_pre_tool.py", "{broken json")
        self.assertEqual(code, 0)
        parsed_pt = json.loads(out)
        self._assert_valid_pretool_schema(parsed_pt)
        self.assertEqual(parsed_pt["decision"], "deny")

        # Missing required conversationId / artifactDirectoryPath:
        code, out, _, _ = _run_hook("scripts/hook_pre_tool.py", json.dumps({"toolCall": {"name": "read_file", "args": {}}}))
        self.assertEqual(code, 0)
        parsed_missing = json.loads(out)
        self._assert_valid_pretool_schema(parsed_missing)
        self.assertEqual(parsed_missing["decision"], "deny")

        # Missing/unreadable prompt file during active PreInvocation must emit user warning (not {}).
        missing_prompt = self.root / "nonexistent_secret_path" / "core.md"
        common = {
            "conversationId": "conv-err",
            "artifactDirectoryPath": self.art_dir,
            "workspacePaths": [self.ws_dir],
            "lastUserInput": "/activate-harness",
            "initialNumSteps": 0,
            "invocationNum": 0,
        }
        err_resp = pre_inv.handle_pre_invocation(common, prompt_path=missing_prompt)
        self._assert_valid_inject_steps_schema(err_resp)
        msg_text = err_resp["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("PROMPT_LOAD_ERROR", msg_text)
        self.assertNotIn("nonexistent_secret_path", msg_text)

        # Unexpected exception boundaries in main() across all 3 hooks must emit valid non-silent responses.
        with mock.patch.object(sys, "stdin", new=mock.Mock(read=lambda: json.dumps(common))):
            with mock.patch.object(pre_inv, "handle_pre_invocation", side_effect=RuntimeError("sensitive_token_xyz")):
                buf = []
                with mock.patch.object(sys.stdout, "write", side_effect=buf.append):
                    self.assertEqual(pre_inv.main(), 0)
                out_pi = json.loads("".join(buf))
                self._assert_valid_inject_steps_schema(out_pi)
                self.assertNotIn("sensitive_token_xyz", json.dumps(out_pi))

            with mock.patch.object(sess_start, "handle_session_start", side_effect=RuntimeError("secret_db_uri")):
                buf = []
                with mock.patch.object(sys.stdout, "write", side_effect=buf.append):
                    self.assertEqual(sess_start.main(), 0)
                out_ss = json.loads("".join(buf))
                self._assert_valid_inject_steps_schema(out_ss)
                self.assertNotIn("secret_db_uri", json.dumps(out_ss))

            with mock.patch.object(pre_tool, "evaluate_tool_call", side_effect=RuntimeError("secret_key_material")):
                buf = []
                with mock.patch.object(sys.stdout, "write", side_effect=buf.append):
                    self.assertEqual(pre_tool.main(), 0)
                out_pt = json.loads("".join(buf))
                self._assert_valid_pretool_schema(out_pt)
                self.assertEqual(out_pt["decision"], "deny")
                self.assertNotIn("secret_key_material", json.dumps(out_pt))


if __name__ == "__main__":
    unittest.main()
