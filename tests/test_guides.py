"""Deterministic tests for Phase 2 Guides loading, selective context, and regression invariants.

Note: These deterministic tests verify hook prompt selection, injection,
same-turn deduplication, cross-turn independence, error handling, and governance
preservation. They do not assert probabilistic LLM reasoning compliance.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_pre_invocation as pre_inv  # noqa: E402
import hook_pre_tool as pre_tool  # noqa: E402
import state as state_mod  # noqa: E402


class TestGuidesIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.art_a = str(self.root / "brain" / "conv-a")
        self.art_b = str(self.root / "brain" / "conv-b")
        self.ws = [str(self.root / "repo")]
        Path(self.ws[0]).mkdir(parents=True, exist_ok=True)
        self.tr_a = self.root / "brain" / "conv-a" / "transcript.jsonl"
        self.tr_b = self.root / "brain" / "conv-b" / "transcript.jsonl"
        self.tr_a.parent.mkdir(parents=True, exist_ok=True)
        self.tr_b.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_transcript(self, target: Path, steps: list[dict]) -> None:
        target.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")

    def _payload(
        self,
        cid: str,
        art: str,
        tr: Path,
        text: str,
        initial_steps: int,
        inv_num: int = 0,
    ) -> dict:
        return {
            "conversationId": cid,
            "artifactDirectoryPath": art,
            "workspacePaths": self.ws,
            "transcriptPath": str(tr),
            "cwd": self.ws[0],
            "lastUserInput": text,
            "initialNumSteps": initial_steps,
            "invocationNum": inv_num,
        }

    def test_inactive_mode_injects_no_guides_and_isolated_from_active_conv(self) -> None:
        self._write_transcript(self.tr_a, [{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "/activate-harness", 1))

        self._write_transcript(self.tr_b, [{"step_index": 0, "type": "USER_INPUT", "content": "Fix auth bug in app.py"}])
        resp_b = pre_inv.handle_pre_invocation(
            self._payload("conv-b", self.art_b, self.tr_b, "Fix auth bug in app.py", 1)
        )
        self.assertEqual(resp_b, {})

    def test_selective_guide_loading_profiles(self) -> None:
        # Bare activation loads core only (minimal profile).
        self._write_transcript(self.tr_a, [{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        r_act = pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "/activate-harness", 1))
        msg_act = r_act["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Phase 1 Active Core", msg_act)
        self.assertNotIn("Task Complexity Classification", msg_act)
        self.assertNotIn("Native Skill Routing", msg_act)

        # Short read-only query loads core + orchestrator (triage profile), omitting full skill-routing.
        self._write_transcript(self.tr_a, [{"step_index": 3, "type": "USER_INPUT", "content": "Explain what README.md says"}])
        r_ro = pre_inv.handle_pre_invocation(
            self._payload("conv-a", self.art_a, self.tr_a, "Explain what README.md says", 4)
        )
        msg_ro = r_ro["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Phase 1 Active Core", msg_ro)
        self.assertIn("Task Complexity Classification", msg_ro)
        self.assertNotIn("Native Skill Routing", msg_ro)

        # Engineering / debugging / security task loads core + orchestrator + skill-routing (full profile).
        self._write_transcript(
            self.tr_a,
            [{"step_index": 6, "type": "USER_INPUT", "content": "Fix failing auth token check in middleware.py"}],
        )
        r_eng = pre_inv.handle_pre_invocation(
            self._payload("conv-a", self.art_a, self.tr_a, "Fix failing auth token check in middleware.py", 7)
        )
        msg_eng = r_eng["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Phase 1 Active Core", msg_eng)
        self.assertIn("Task Complexity Classification", msg_eng)
        self.assertIn("Native Skill Routing", msg_eng)

    def test_deduplication_within_turn_and_identical_prompts_across_turns(self) -> None:
        self._write_transcript(self.tr_a, [{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "/activate-harness", 1))

        # Turn 1: "run pytest" -> injects Guides once.
        self._write_transcript(self.tr_a, [{"step_index": 3, "type": "USER_INPUT", "content": "Fix bug"}])
        r1 = pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "Fix bug", 4, 1))
        self.assertIn("Task Complexity Classification", r1["injectSteps"][0]["systemMessage"]["systemMessage"])

        # Tool loop within Turn 1: advancing initialNumSteps must NOT re-inject Guides.
        self._write_transcript(
            self.tr_a,
            [
                {"step_index": 3, "type": "USER_INPUT", "content": "Fix bug"},
                {"step_index": 4, "type": "SYSTEM_MESSAGE"},
                {"step_index": 5, "type": "GENERIC"},
            ],
        )
        r1_loop = pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "Fix bug", 6, 2))
        self.assertEqual(r1_loop, {})

        # Turn 2: identical prompt "Fix bug" at new USER_INPUT step_index MUST inject Guides once.
        self._write_transcript(
            self.tr_a,
            [
                {"step_index": 5, "type": "GENERIC"},
                {"step_index": 6, "type": "USER_INPUT", "content": "Fix bug"},
            ],
        )
        r2 = pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "Fix bug", 7, 3))
        self.assertIn("Task Complexity Classification", r2["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_missing_guide_resource_warns_safely_and_preserves_governance(self) -> None:
        prompts_copy = self.root / "prompts_copy"
        prompts_copy.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_PLUGIN_ROOT / "prompts" / "core.md", prompts_copy / "core.md")
        # Intentionally omit orchestrator.md and skill-routing.md.

        self._write_transcript(self.tr_a, [{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        pre_inv.handle_pre_invocation(
            self._payload("conv-a", self.art_a, self.tr_a, "/activate-harness", 1),
            prompt_path=prompts_copy / "core.md",
        )

        self._write_transcript(self.tr_a, [{"step_index": 3, "type": "USER_INPUT", "content": "Implement feature"}])
        err_resp = pre_inv.handle_pre_invocation(
            self._payload("conv-a", self.art_a, self.tr_a, "Implement feature", 4),
            prompt_path=prompts_copy / "core.md",
        )
        msg = err_resp["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("PROMPT_LOAD_ERROR", msg)
        self.assertNotIn(str(prompts_copy), msg)

        # Governance still active and enforces deny on protected/high-risk tools.
        gov = pre_tool.evaluate_tool_call(
            {
                "conversationId": "conv-a",
                "artifactDirectoryPath": self.art_a,
                "workspacePaths": self.ws,
                "cwd": self.ws[0],
                "toolCall": {"id": "t1", "name": "invoke_subagent", "args": {"TypeName": "research"}},
            },
            plugin_root=_PLUGIN_ROOT,
        )
        self.assertEqual(gov["decision"], "deny")

    def test_deactivation_stops_guides_injection(self) -> None:
        self._write_transcript(self.tr_a, [{"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}])
        pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "/activate-harness", 1))

        self._write_transcript(self.tr_a, [{"step_index": 3, "type": "USER_INPUT", "content": "/stop-harness"}])
        r_stop = pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "/stop-harness", 4))
        self.assertIn("INACTIVE", r_stop["injectSteps"][0]["systemMessage"]["systemMessage"])

        self._write_transcript(self.tr_a, [{"step_index": 6, "type": "USER_INPUT", "content": "Refactor module"}])
        r_after = pre_inv.handle_pre_invocation(self._payload("conv-a", self.art_a, self.tr_a, "Refactor module", 7))
        self.assertEqual(r_after, {})

    def test_guides_prompts_protected_from_modification_while_active(self) -> None:
        state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="t0")
        for guide_name in ("orchestrator.md", "skill-routing.md"):
            res = pre_tool.evaluate_tool_call(
                {
                    "conversationId": "conv-a",
                    "artifactDirectoryPath": self.art_a,
                    "workspacePaths": self.ws,
                    "cwd": self.ws[0],
                    "toolCall": {
                        "id": "t1",
                        "name": "edit_file",
                        "args": {"Path": str(_PLUGIN_ROOT / "prompts" / guide_name)},
                    },
                },
                plugin_root=_PLUGIN_ROOT,
            )
            self.assertEqual(res["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
