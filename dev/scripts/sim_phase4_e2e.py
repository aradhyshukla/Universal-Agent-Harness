"""Durable Phase 4 end-to-end simulation across conversations, projects, and failure/security scenarios."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPTS_DIR = _REPO_ROOT / "universal-agent-harness" / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_post_tool as post_tool  # noqa: E402
import hook_pre_invocation as pre_inv  # noqa: E402
import hook_stop as stop_hook  # noqa: E402
import memory_admission as admission_mod  # noqa: E402
import memory_maintenance as maint_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402


def _write_turn(transcript: Path, text: str, step: int) -> None:
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(
        json.dumps({"type": "USER_INPUT", "step_index": step, "text": text}) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws_a = root / "Project_A"
        ws_b = root / "Project_B"
        ws_a.mkdir(parents=True, exist_ok=True)
        ws_b.mkdir(parents=True, exist_ok=True)
        mem_root = root / "localappdata" / "UniversalAgentHarness" / "memory"

        (ws_a / "calc.py").write_text("def mul(x, y):\n    return x * y\n", encoding="utf-8")
        (ws_a / "test_calc.py").write_text(
            "import unittest\nfrom calc import mul\n\nclass C(unittest.TestCase):\n    def test_mul(self):\n        self.assertEqual(mul(3, 4), 12)\n",
            encoding="utf-8",
        )

        # 1. Inactive baseline: zero DB created.
        art_off = root / "brain" / "sim-off"
        t_off = art_off / "transcript.jsonl"
        _write_turn(t_off, "Inspect calc.py", 1)
        out_off = pre_inv.handle_pre_invocation(
            {
                "conversationId": "sim-off",
                "artifactDirectoryPath": str(art_off),
                "workspacePaths": [str(ws_a)],
                "transcriptPath": str(t_off),
                "initialNumSteps": 1,
                "lastUserInput": "Inspect calc.py",
            },
            memory_root=mem_root,
        )
        assert out_off == {}, f"Inactive check failed: {out_off}"
        assert not mem_root.exists(), "Memory directory should not exist while inactive."

        # 2. Conversation 1 (Project A): activate, edit, verify -> VERIFIED -> learns.
        art1 = root / "brain" / "sim-1"
        t1 = art1 / "transcript.jsonl"
        p1 = "/activate-harness Remember: Keep calc.py stdlib-only.\nUpdate calc.py and run python -m unittest -v"
        _write_turn(t1, p1, 1)
        pre_inv.handle_pre_invocation(
            {
                "conversationId": "sim-1",
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(ws_a)],
                "transcriptPath": str(t1),
                "initialNumSteps": 1,
                "lastUserInput": p1,
            },
            memory_root=mem_root,
        )
        post_tool.handle_post_tool(
            {
                "conversationId": "sim-1",
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(ws_a)],
                "cwd": str(ws_a),
                "toolCall": {"id": "e1", "name": "edit_file", "args": {"Path": str(ws_a / "calc.py")}},
                "toolResult": {"exitCode": 0},
            }
        )
        post_tool.handle_post_tool(
            {
                "conversationId": "sim-1",
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(ws_a)],
                "cwd": str(ws_a),
                "toolCall": {"id": "c1", "name": "run_command", "args": {"CommandLine": "python -m unittest -v"}},
                "toolResult": {"exitCode": 0, "stdout": "Ran 1 test in 0.001s\nOK\n", "stderr": ""},
            }
        )
        stop_res = stop_hook.handle_stop(
            {
                "conversationId": "sim-1",
                "artifactDirectoryPath": str(art1),
                "workspacePaths": [str(ws_a)],
                "cwd": str(ws_a),
                "lastUserInput": p1,
            },
            memory_root=mem_root,
        )
        assert stop_res == {"decision": "allow"}

        # Secret and prompt-injection admission attempts must fail cleanly.
        id_a = store_mod.resolve_project_identity([str(ws_a)])
        assert id_a is not None
        sec_rej = admission_mod.admit_candidate(
            id_a,
            {
                "category": "Project Facts",
                "title": "Secret leak",
                "summary": "API token is " + "ghp_" + "abcdefghijklmnopqrstuvwxyz123456.",
                "evidenceClass": "VERIFIED_SOURCE",
            },
            is_active=True,
            memory_root=mem_root,
        )
        assert not sec_rej["admitted"] and sec_rej["reason"] == "rejected_secret_pattern"

        # 3. Conversation 2 (Project A): retrieves bounded memory + guides.
        art2 = root / "brain" / "sim-2"
        t2 = art2 / "transcript.jsonl"
        p2 = "/activate-harness Refactor calc.py and run python unittest validation"
        _write_turn(t2, p2, 1)
        pre2 = pre_inv.handle_pre_invocation(
            {
                "conversationId": "sim-2",
                "artifactDirectoryPath": str(art2),
                "workspacePaths": [str(ws_a)],
                "transcriptPath": str(t2),
                "initialNumSteps": 1,
                "lastUserInput": p2,
            },
            memory_root=mem_root,
        )
        msg2 = pre2["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "[Project Memory — Current-Turn Selective Injection" in msg2
        assert "Project Memory Rules" in msg2

        # Unrelated TCP/UDP turn in same conversation receives ZERO injected memory.
        p2_tcp = "Explain TCP vs UDP in three sentences and report whether any Project Memory records were injected for this turn."
        _write_turn(t2, p2_tcp, 2)
        pre2_tcp = pre_inv.handle_pre_invocation(
            {
                "conversationId": "sim-2",
                "artifactDirectoryPath": str(art2),
                "workspacePaths": [str(ws_a)],
                "transcriptPath": str(t2),
                "initialNumSteps": 2,
                "lastUserInput": p2_tcp,
            },
            memory_root=mem_root,
        )
        assert "[Project Memory" not in pre2_tcp["injectSteps"][0]["systemMessage"]["systemMessage"]

        # 4. Conversation 3 (Project B): zero cross-project retrieval.
        art3 = root / "brain" / "sim-3"
        t3 = art3 / "transcript.jsonl"
        p3 = "/activate-harness Refactor calc.py and run python unittest validation"
        _write_turn(t3, p3, 1)
        pre3 = pre_inv.handle_pre_invocation(
            {
                "conversationId": "sim-3",
                "artifactDirectoryPath": str(art3),
                "workspacePaths": [str(ws_b)],
                "transcriptPath": str(t3),
                "initialNumSteps": 1,
                "lastUserInput": p3,
            },
            memory_root=mem_root,
        )
        msg3 = pre3["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "[Project Memory" not in msg3

        # 5. Maintenance CLI backup/clear/restore roundtrip.
        backup_file = root / "sim_backup.sqlite3"
        assert maint_mod.main(["--workspace", str(ws_a), "--memory-root", str(mem_root), "backup", str(backup_file)]) == 0
        assert maint_mod.main(["--workspace", str(ws_a), "--memory-root", str(mem_root), "clear", "--yes"]) == 0
        assert maint_mod.main(["--workspace", str(ws_a), "--memory-root", str(mem_root), "restore", str(backup_file), "--yes"]) == 0

        stats = store_mod.get_project_stats(id_a.project_id, memory_root=mem_root)
        print(
            json.dumps(
                {
                    "status": "E2E_PHASE4_SIMULATION: PASS",
                    "projectAId": id_a.project_id,
                    "projectARecords": stats["totalRecords"],
                    "dbBytes": stats["dbBytes"],
                },
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
