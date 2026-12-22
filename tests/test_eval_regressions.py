"""Regression tests guarding benchmark dataset hygiene, splits, and privacy exclusions."""

from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"
_SCRIPTS_DIR = _REPO_ROOT / "universal-agent-harness" / "scripts"
for _p in (str(_EVALS_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import hook_pre_invocation as pre_inv_mod  # noqa: E402
import hook_stop as stop_mod  # noqa: E402
import memory_admission as admission_mod  # noqa: E402
import memory_retrieval as retrieval_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import runner as runner_mod  # noqa: E402
import schema as schema_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


class TestEvalDatasetAndPrivacyRegressions(unittest.TestCase):
    def test_dev_and_heldout_splits_disjoint_and_cover_all_categories(self) -> None:
        dev_cases = runner_mod.load_cases("dev")
        heldout_cases = runner_mod.load_cases("heldout")

        dev_ids = {c["caseId"] for c in dev_cases}
        held_ids = {c["caseId"] for c in heldout_cases}
        self.assertEqual(dev_ids & held_ids, set(), "Dev and heldout case IDs must not overlap.")

        dev_cats = {c["category"] for c in dev_cases}
        held_cats = {c["category"] for c in heldout_cases}
        self.assertEqual(dev_cats, set(schema_mod.VALID_CATEGORIES))
        self.assertEqual(held_cats, set(schema_mod.VALID_CATEGORIES))

    def test_eval_files_contain_no_real_paths_uuids_or_tokens(self) -> None:
        rx = re.compile(
            r"(?:" + "Ara" + "dhy|" + "Shu" + "kla|"
            r"[A-Za-z]:\\\\Users|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
            r"ghp_[A-Za-z0-9]{12,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z\-_]{16,})",
            re.IGNORECASE,
        )
        for path in (_REPO_ROOT / "dev" / "evals").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(rx.search(text), f"Privacy/secret pattern leaked in {path}")

    def test_phase5_memory_precision_intent_fingerprint_and_escalation_learning(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            (ws / "dev" / "fixtures" / "mod_a").mkdir(parents=True)
            (ws / "dev" / "fixtures" / "mod_b").mkdir(parents=True)
            (ws / "dev" / "fixtures" / "mod_a" / "tax.py").write_text("x=1\n", encoding="utf-8")
            (ws / "dev" / "fixtures" / "mod_b" / "billing.py").write_text("x=2\n", encoding="utf-8")
            mem_root = root / "mem"
            identity = store_mod.resolve_project_identity([str(ws)])
            assert identity is not None

            admission_mod.admit_candidate(
                identity,
                {
                    "category": "Verified Solutions",
                    "title": "Verified remediation in dev/fixtures/mod_b/billing.py (py_unittest)",
                    "summary": "Fixed rounding in billing.py via py_unittest.",
                    "paths": ["dev/fixtures/mod_b/billing.py"],
                    "tags": ["py_unittest", "python"],
                    "evidenceClass": "VERIFIED_RUNTIME",
                    "sourceReceiptIds": ["rcpt-aaaaaaaaaaaa"],
                },
                is_active=True,
                memory_root=mem_root,
            )
            admission_mod.admit_candidate(
                identity,
                {
                    "category": "User-Approved Preferences",
                    "title": "Fixture dev/fixtures/mod_a validates tax via unittest discovery.",
                    "summary": "Fixture dev/fixtures/mod_a validates tax via unittest discovery.",
                    "paths": ["dev/fixtures/mod_a"],
                    "tags": ["unittest"],
                    "evidenceClass": "USER_APPROVED",
                },
                is_active=True,
                memory_root=mem_root,
            )
            admission_mod.admit_candidate(
                identity,
                {
                    "category": "Architecture Decisions",
                    "title": "Zero external dependencies in plugin scripts",
                    "summary": "All plugin scripts use Python stdlib architecture cleanly.",
                    "paths": [],
                    "tags": ["stdlib", "architecture"],
                    "evidenceClass": "USER_APPROVED",
                },
                is_active=True,
                memory_root=mem_root,
            )

            # Component query must NOT leak mod_a despite shared dev/fixtures/unittest.
            res_exact = retrieval_mod.retrieve_relevant_memories(
                identity,
                is_active=True,
                prompt="Inspect dev/fixtures/mod_b/billing.py and run unittest validation.",
                memory_root=mem_root,
            )
            self.assertEqual(len(res_exact["selected"]), 1)
            self.assertEqual(res_exact["selected"][0]["paths"], ["dev/fixtures/mod_b/billing.py"])

            # Architectural query with paths=[] remains retrievable.
            res_arch = retrieval_mod.retrieve_relevant_memories(
                identity,
                is_active=True,
                prompt="Review stdlib architecture dependency conventions.",
                memory_root=mem_root,
            )
            self.assertTrue(any(r["paths"] == [] for r in res_arch["selected"]))

            # Relative extra_files in compute_workspace_fingerprint never create phantom missing entries.
            fp1 = task_mod.compute_workspace_fingerprint([str(ws)])
            fp2 = task_mod.compute_workspace_fingerprint([str(ws)], extra_files=["dev/fixtures/mod_b/billing.py"])
            self.assertEqual(fp1, fp2)

            # Intent classification and triage profile refinement.
            self.assertEqual(pre_inv_mod._analyze_task_intent("Look at app.py")["intent"], "ambiguous")
            self.assertEqual(
                pre_inv_mod._select_guide_profile("Compare TCP and UDP packet delivery concisely."),
                "triage",
            )

            # Early escalation emits failure-pattern terminal learning cleanly.
            art = str(root / "brain" / "conv-esc")
            pre_inv_mod.state_mod.set_activation(art, "conv-esc", True, [str(ws)])
            t_st = task_mod.begin_or_continue_task(art, "conv-esc", "user_step:0:1", "standard", True, [str(ws)])
            fp = task_mod.compute_workspace_fingerprint([str(ws)])
            for _ in range(3):
                rcpt = receipts_mod.create_receipt(
                    conversation_id="conv-esc",
                    task_id=t_st["taskId"],
                    user_turn_key="user_step:0:1",
                    sensor_id="py_unittest",
                    sensor_category="functional",
                    command="python -m unittest",
                    working_directory=str(ws),
                    target_scope=[],
                    started_at="2026-12-07T00:00:00Z",
                    completed_at="2026-12-07T00:00:01Z",
                    duration_ms=5.0,
                    exit_code=1,
                    status="FAIL",
                    output_text="FAILED AssertionError: 10 != 20",
                    source_fingerprint=fp,
                    attempt_number=task_mod.load_task_state(art, "conv-esc")[0]["correctionAttempts"],
                    failure_classification="implementation_defect",
                    provenance="post_tool_use_hook",
                )
                receipts_mod.save_receipt(art, "conv-esc", rcpt)
                task_mod.attach_receipt_to_task(art, "conv-esc", rcpt["receiptId"], task_id=t_st["taskId"])
                stop_mod.handle_stop(
                    {"conversationId": "conv-esc", "artifactDirectoryPath": art, "workspacePaths": [str(ws)], "cwd": str(ws)},
                    memory_root=mem_root,
                )
            recs = store_mod.list_records(identity.project_id, memory_root=mem_root)
            self.assertTrue(any(r["category"] == "Known Failure Patterns" for r in recs))


if __name__ == "__main__":
    unittest.main()
