"""Cross-conversation hook integration tests for Phase 4 project memory."""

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
import memory_store as store_mod  # noqa: E402


def _write_transcript(path: Path, prompt: str, step_idx: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"type": "USER_INPUT", "step_index": step_idx, "text": prompt}
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")


class TestMemoryIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws_main = self.root / "main_project"
        self.ws_other = self.root / "other_project"
        self.ws_main.mkdir(parents=True, exist_ok=True)
        self.ws_other.mkdir(parents=True, exist_ok=True)

        # Create clean minimal passing unittest project in main_project.
        (self.ws_main / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.ws_main / "test_app.py").write_text(
            "import unittest\nfrom app import add\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
            encoding="utf-8",
        )
        self.mem_root = self.root / "user_local_memory"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_inactive_conversation_performs_zero_memory_io(self) -> None:
        cid = "conv-mem-off"
        art = self.root / "brain" / cid
        t_path = art / "transcript.jsonl"
        _write_transcript(t_path, "Inspect app.py and test_app.py", 1)

        out = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid,
                "artifactDirectoryPath": str(art),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t_path),
                "initialNumSteps": 1,
                "lastUserInput": "Inspect app.py and test_app.py",
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(out, {})
        self.assertFalse(self.mem_root.exists())

    def test_cross_conversation_learning_retrieval_dedup_and_isolation(self) -> None:
        # Conversation 1: activate, implement/edit, validate with python -m unittest, reach VERIFIED.
        cid1 = "conv-mem-1"
        art1 = self.root / "brain" / cid1
        t1 = art1 / "transcript.jsonl"
        p1_act = "/activate-harness Remember: Keep add() pure stdlib Python.\nUpdate app.py and run python -m unittest -v"
        _write_transcript(t1, p1_act, 1)

        pre1 = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid1,
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t1),
                "initialNumSteps": 1,
                "lastUserInput": p1_act,
            },
            memory_root=self.mem_root,
        )
        self.assertIn("injectSteps", pre1)

        # Simulate initial FAIL -> PostToolUse edit with bounded diff -> passing validation run.
        post_tool.handle_post_tool(
            {
                "conversationId": cid1,
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(self.ws_main)],
                "cwd": str(self.ws_main),
                "toolCall": {"id": "c0", "name": "run_command", "args": {"CommandLine": "python -m unittest -v"}},
                "result": "Command exited with code 1.\n\nCommand output:\ntest_add ... FAIL\nAssertionError: -1 != 5\nRan 1 test in 0.001s\nFAILED (failures=1)\n",
            }
        )
        post_tool.handle_post_tool(
            {
                "conversationId": cid1,
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(self.ws_main)],
                "cwd": str(self.ws_main),
                "toolCall": {
                    "id": "e1",
                    "name": "edit_file",
                    "args": {
                        "Path": str(self.ws_main / "app.py"),
                        "Target": "return a - b",
                        "Replacement": "return a + b",
                    },
                },
                "result": "Edited app.py",
            }
        )
        post_tool.handle_post_tool(
            {
                "conversationId": cid1,
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(self.ws_main)],
                "cwd": str(self.ws_main),
                "toolCall": {"id": "c1", "name": "run_command", "args": {"CommandLine": "python -m unittest -v"}},
                "result": "Command exited with code 0.\n\nCommand output:\nRan 1 test in 0.001s\nOK\n",
            }
        )

        stop1 = stop_hook.handle_stop(
            {
                "conversationId": cid1,
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(self.ws_main)],
                "cwd": str(self.ws_main),
                "lastUserInput": p1_act,
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(stop1, {"decision": "allow"})

        # Duplicate Stop call must not duplicate memory rows.
        stop1_dup = stop_hook.handle_stop(
            {
                "conversationId": cid1,
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(self.ws_main)],
                "cwd": str(self.ws_main),
                "lastUserInput": p1_act,
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(stop1_dup, {"decision": "allow"})

        identity = store_mod.resolve_project_identity([str(self.ws_main)])
        assert identity is not None
        recs = store_mod.list_records(identity.project_id, memory_root=self.mem_root)
        self.assertGreaterEqual(len(recs), 2)
        # Verify PreInvocation + Stop across the same Remember + task prompt did NOT supersede or bloat the clean directive.
        prefs = [r for r in recs if r["category"] == "User-Approved Preferences"]
        self.assertEqual(len(prefs), 1)
        self.assertEqual(prefs[0]["status"], "ACTIVE")
        self.assertEqual(prefs[0]["summary"], "Keep add() pure stdlib Python.")
        self.assertEqual(prefs[0]["evidenceStrength"], "AUTHORITATIVE_USER")

        # Verify Verified Solutions retains bounded edit diff and intact Conditions suffix.
        sols = [r for r in recs if r["category"] == "Verified Solutions"]
        self.assertEqual(len(sols), 1)
        self.assertIn("return a - b -> return a + b", sols[0]["summary"])
        self.assertTrue(sols[0]["summary"].endswith("Conditions: sensor=py_unittest; stack=python."))

        # Delete the original conversation's artifact directory completely; verify fresh-subprocess restart persistence!
        import shutil
        import subprocess
        shutil.rmtree(art1)
        self.assertFalse(art1.exists())

        restart_proc = subprocess.run(
            [
                sys.executable,
                "-S",
                str(_SCRIPTS_DIR / "memory_maintenance.py"),
                "--workspace",
                str(self.ws_main),
                "--memory-root",
                str(self.mem_root),
                "--json",
                "list",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(restart_proc.returncode, 0, restart_proc.stderr)
        restarted_records = json.loads(restart_proc.stdout)["records"]
        self.assertGreaterEqual(len(restarted_records), 2)

        # Conversation 2: fresh conversation in same workspace retrieves memory + memory.md ONCE per turn.
        cid2 = "conv-mem-2"
        art2 = self.root / "brain" / cid2
        t2 = art2 / "transcript.jsonl"
        p2_act = "/activate-harness"
        _write_transcript(t2, p2_act, 1)
        pre_inv.handle_pre_invocation(
            {
                "conversationId": cid2,
                "artifactDirectoryPath": str(art2),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t2),
                "initialNumSteps": 1,
                "lastUserInput": p2_act,
            },
            memory_root=self.mem_root,
        )

        p2_work = "Modify app.py and run python unittest validation"
        _write_transcript(t2, p2_work, 2)
        pre2 = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid2,
                "artifactDirectoryPath": str(art2),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t2),
                "initialNumSteps": 2,
                "lastUserInput": p2_work,
            },
            memory_root=self.mem_root,
        )
        sys_msg = pre2["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("[Project Memory — Current-Turn Selective Injection", sys_msg)
        self.assertIn("Project Memory Rules", sys_msg)

        # Same-turn re-invocation (tool loop) does not re-inject memory or guides.
        pre2_loop = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid2,
                "artifactDirectoryPath": str(art2),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t2),
                "initialNumSteps": 3,
                "lastUserInput": p2_work,
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(pre2_loop, {})

        # Unrelated/trivial turn skips memory & omits memory.md.
        p2_triv = "hello"
        _write_transcript(t2, p2_triv, 4)
        pre2_triv = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid2,
                "artifactDirectoryPath": str(art2),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t2),
                "initialNumSteps": 4,
                "lastUserInput": p2_triv,
            },
            memory_root=self.mem_root,
        )
        triv_msg = pre2_triv["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertNotIn("[Project Memory", triv_msg)
        self.assertNotIn("Project Memory Rules", triv_msg)

        # Follow-up unrelated TCP/UDP diagnostic turn in the SAME conversation must NOT inject memory!
        p2_tcp = (
            "Explain the difference between TCP and UDP in three concise sentences. "
            "Report whether any Project Memory records were injected into your context for this turn. "
            "Do not run tools or modify files."
        )
        _write_transcript(t2, p2_tcp, 5)
        pre2_tcp = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid2,
                "artifactDirectoryPath": str(art2),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t2),
                "initialNumSteps": 5,
                "lastUserInput": p2_tcp,
            },
            memory_root=self.mem_root,
        )
        tcp_msg = pre2_tcp["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertNotIn("[Project Memory", tcp_msg)
        self.assertNotIn("Project Memory Rules", tcp_msg)

        # Conversation 3 in DIFFERENT workspace gets ZERO leaked memory from main_project.
        cid3 = "conv-mem-other"
        art3 = self.root / "brain" / cid3
        t3 = art3 / "transcript.jsonl"
        p3 = "/activate-harness Modify app.py and run python unittest validation"
        _write_transcript(t3, p3, 1)
        pre3 = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid3,
                "artifactDirectoryPath": str(art3),
                "workspacePaths": [str(self.ws_other)],
                "transcriptPath": str(t3),
                "initialNumSteps": 1,
                "lastUserInput": p3,
            },
            memory_root=self.mem_root,
        )
        other_msg = pre3["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertNotIn("[Project Memory", other_msg)

    def test_deactivation_cancellation_never_learns_and_unwritable_root_degrades_safely(self) -> None:
        cid = "conv-mem-cancel"
        art = self.root / "brain" / cid
        t_path = art / "transcript.jsonl"
        _write_transcript(t_path, "/activate-harness Update app.py", 1)
        pre_inv.handle_pre_invocation(
            {
                "conversationId": cid,
                "artifactDirectoryPath": str(art),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t_path),
                "initialNumSteps": 1,
                "lastUserInput": "/activate-harness Update app.py",
            },
            memory_root=self.mem_root,
        )
        post_tool.handle_post_tool(
            {
                "conversationId": cid,
                "artifactDirectoryPath": str(art),
                "workspacePaths": [str(self.ws_main)],
                "cwd": str(self.ws_main),
                "toolCall": {"id": "e1", "name": "edit_file", "args": {"Path": str(self.ws_main / "app.py")}},
                "result": "Edited app.py",
            }
        )
        # Deactivate while unfinished -> CANCELLED, HARNESS_DEACTIVATED -> zero memory records written.
        _write_transcript(t_path, "/stop-harness", 2)
        pre_inv.handle_pre_invocation(
            {
                "conversationId": cid,
                "artifactDirectoryPath": str(art),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t_path),
                "initialNumSteps": 2,
                "lastUserInput": "/stop-harness",
            },
            memory_root=self.mem_root,
        )
        identity = store_mod.resolve_project_identity([str(self.ws_main)])
        assert identity is not None
        self.assertEqual(store_mod.list_records(identity.project_id, memory_root=self.mem_root), [])

        # Unwritable memory_root (pointing to an existing regular file) degrades gracefully without failing Stop.
        bad_mem_file = self.root / "not_a_dir"
        bad_mem_file.write_text("file", encoding="utf-8")
        res_bad = pre_inv.handle_pre_invocation(
            {
                "conversationId": cid,
                "artifactDirectoryPath": str(art),
                "workspacePaths": [str(self.ws_main)],
                "transcriptPath": str(t_path),
                "initialNumSteps": 3,
                "lastUserInput": "/activate-harness Inspect app.py",
            },
            memory_root=bad_mem_file,
        )
        self.assertIn("injectSteps", res_bad)


if __name__ == "__main__":
    unittest.main()
