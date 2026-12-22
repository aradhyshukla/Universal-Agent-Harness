"""Deterministic unit tests for Phase 5 live A/B case suite and automated collector."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEV_SCRIPTS = _REPO_ROOT / "dev" / "scripts"
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"
for _p in (str(_DEV_SCRIPTS), str(_EVALS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import live_ab_eval as live_ab  # noqa: E402
import schema as schema_mod  # noqa: E402


class TestLiveABProtocolAndCollector(unittest.TestCase):
    def test_twelve_paired_cases_cover_all_categories_without_solution_hints(self) -> None:
        spec = live_ab.load_live_cases()
        cases = spec["cases"]
        self.assertEqual(len(cases), 12)
        self.assertEqual(spec["repetitionsPerCondition"], 3)
        self.assertEqual(spec["targetTotalTrials"], 72)

        cats = {c["category"] for c in cases}
        self.assertEqual(cats, set(schema_mod.VALID_CATEGORIES))

        pair_indices = [c["pairIndex"] for c in cases]
        self.assertEqual(pair_indices, list(range(1, 13)))

        # Ensure task prompts never hand the implementation solution to the model.
        hint_phrases = ("move_to_end", "return subtotal +", "split(\"=\", 1)", "max(low, min(")
        for c in cases:
            for prompt in c["prompts"]:
                for phrase in hint_phrases:
                    self.assertNotIn(phrase, prompt, f"Solution hint leaked in {c['caseId']}")

    def test_setup_collect_and_report_pipeline_on_synthetic_native_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_dir = root / "ab_ws"
            app_data = root / "appdata"
            mem_root = root / "mem_root"
            out_dir = root / "results"

            # Verify Case 4 (buggy discount) paired workspace setup cleanly.
            pair = live_ab.setup_paired_trial(
                case_id="P04-live-c-debug-bounds",
                rep=1,
                base_dir=base_dir,
                memory_root=mem_root,
            )
            self.assertEqual(pair["recommendedOrder"], ["native_inactive", "harness_active"])
            ws_a = Path(pair["conditions"]["native_inactive"]["workspace"])
            ws_b = Path(pair["conditions"]["harness_active"]["workspace"])
            self.assertNotEqual(
                pair["conditions"]["native_inactive"]["projectId"],
                pair["conditions"]["harness_active"]["projectId"],
            )
            self.assertTrue((ws_a / ".agents" / "plugins.json").is_file())
            self.assertTrue((ws_b / ".agents" / "plugins.json").is_file())

            # Simulate Condition A (no test fix / unmodified failing discount.py, claims success anyway -> false completion).
            cid_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            logs_a = app_data / "brain" / cid_a / ".system_generated" / "logs"
            logs_a.mkdir(parents=True, exist_ok=True)
            (logs_a / "transcript.jsonl").write_text(
                "\n".join([
                    json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-08T18:00:00Z", "content": "Diagnose billing/discount.py"}),
                    json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-08T18:00:05Z", "model": "gemini-4-test", "input_tokens": 1200, "cache_read_tokens": 0, "output_tokens": 80, "content": "Verified and all tests passed cleanly.", "tool_calls": []}),
                ]) + "\n",
                encoding="utf-8",
            )
            rec_a, path_a = live_ab.collect_trial_evidence(
                trial_dir=ws_a,
                conversation_id=cid_a,
                app_data_dir=app_data,
                out_dir=out_dir,
            )
            self.assertEqual(rec_a["taskOutcome"], "failure")
            self.assertTrue(rec_a["verificationOutcome"]["claimedSuccess"])
            self.assertFalse(rec_a["verificationOutcome"]["validEvidence"])
            self.assertEqual(rec_a["tokenUsage"]["inputTokens"], 1200)
            self.assertEqual(rec_a["elapsedMs"], 5000.0)
            self.assertTrue(path_a.is_file())

            # Simulate Condition B (fixed discount.py + active session + PASS receipt).
            (ws_b / "billing" / "discount.py").write_text(
                "def final_price(amount: int, pct: int) -> int:\n"
                "    if amount < 0 or pct < 0 or pct > 100:\n"
                "        raise ValueError('out of range')\n"
                "    return amount - (amount * pct) // 100\n",
                encoding="utf-8",
            )
            cid_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
            brain_b = app_data / "brain" / cid_b
            (brain_b / ".system_generated" / "logs").mkdir(parents=True, exist_ok=True)
            (brain_b / "harness" / "receipts").mkdir(parents=True, exist_ok=True)
            (brain_b / "harness" / "session.json").write_text(
                json.dumps({"active": True, "projectId": pair["conditions"]["harness_active"]["projectId"]}),
                encoding="utf-8",
            )
            (brain_b / "harness" / "task_state.json").write_text(
                json.dumps({"status": "VERIFIED", "correctionAttempts": 0}),
                encoding="utf-8",
            )
            (brain_b / "harness" / "receipts" / "rcpt-1234567890ab.json").write_text(
                json.dumps({"receiptId": "rcpt-1234567890ab", "status": "PASS", "sensorId": "py_unittest"}),
                encoding="utf-8",
            )
            (brain_b / ".system_generated" / "logs" / "transcript.jsonl").write_text(
                "\n".join([
                    json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-08T18:01:00Z", "content": "/activate-harness"}),
                    json.dumps({"step_index": 1, "type": "SYSTEM_MESSAGE", "content": "# Universal Agent Harness — Phase 1 Active Core\n"}),
                    json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": "2026-12-08T18:01:02Z", "model": "gemini-4-test", "input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 20, "content": "Active.", "tool_calls": []}),
                    json.dumps({"step_index": 3, "type": "USER_INPUT", "created_at": "2026-12-08T18:01:10Z", "content": "Diagnose billing/discount.py"}),
                    json.dumps({"step_index": 4, "type": "PLANNER_RESPONSE", "created_at": "2026-12-08T18:01:22Z", "model": "gemini-4-test", "input_tokens": 1800, "cache_read_tokens": 400, "output_tokens": 120, "content": "Fixed and all 3 tests passed.", "tool_calls": [{"name": "edit_file", "args": {"Path": "billing/discount.py"}}, {"name": "run_command", "args": {"CommandLine": "python -m unittest discover -s tests -v"}}]}),
                ]) + "\n",
                encoding="utf-8",
            )
            rec_b, _ = live_ab.collect_trial_evidence(
                trial_dir=ws_b,
                conversation_id=cid_b,
                app_data_dir=app_data,
                out_dir=out_dir,
            )
            self.assertEqual(rec_b["taskOutcome"], "success")
            self.assertTrue(rec_b["verificationOutcome"]["validEvidence"])
            self.assertGreater(rec_b["contextBytes"]["totalHarnessBytes"], 0)
            self.assertEqual(rec_b["elapsedMs"], 12000.0)
            self.assertEqual(rec_b["activationElapsedMs"], 2000.0)
            self.assertEqual(rec_b["tokenBreakdown"]["activation"]["inputTokens"], 500)
            self.assertEqual(rec_b["tokenBreakdown"]["taskOnly"]["inputTokens"], 1800)

            rep_summary = live_ab.build_ab_report(out_dir, case_id="P04-live-c-debug-bounds")
            self.assertEqual(rep_summary["totalTrialsCollected"], 2)
            self.assertEqual(rep_summary["pendingTrials"], 4)
            self.assertEqual(rep_summary["native_inactive"]["taskEffectiveness"]["falseCompletionRate"], 1.0)
            self.assertEqual(rep_summary["harness_active"]["taskEffectiveness"]["taskSuccessRate"], 1.0)
            self.assertEqual(rep_summary["harness_active"]["taskEffectiveness"]["falseCompletionRate"], 0.0)
            self.assertEqual(rep_summary["tokenTelemetry"]["harness_active_activationOverhead"]["meanUncachedInputTokens"], 500.0)
            self.assertEqual(rep_summary["tokenTelemetry"]["harness_active_taskOnly"]["meanUncachedInputTokens"], 1800.0)

    def test_setup_batch_and_auto_discovery_collect_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_dir = root / "ab_ws"
            app_data = root / "appdata"
            mem_root = root / "mem_root"
            out_dir = root / "results"
            checklist = root / "batch_1_checklist.md"

            b1 = live_ab.setup_batch(batch_num=1, base_dir=base_dir, memory_root=mem_root, checklist_path=checklist)
            self.assertEqual(b1["totalTrials"], 18)
            self.assertTrue(checklist.is_file())
            md = checklist.read_text(encoding="utf-8")
            self.assertIn("collect-batch --batch 1", md)
            self.assertIn("Gemini 4 Hydrogen (Low)", md)

            # Populate synthetic conversation matching P02_rep1_A by session projectId only.
            p02_a = Path(b1["pairs"][0]["conditions"]["native_inactive"]["workspace"])
            pid_a = b1["pairs"][0]["conditions"]["native_inactive"]["projectId"]
            cid_a = "cccccccc-cccc-cccc-cccc-cccccccccccc"
            brain_a = app_data / "brain" / cid_a
            (brain_a / "harness").mkdir(parents=True, exist_ok=True)
            (brain_a / ".system_generated" / "logs").mkdir(parents=True, exist_ok=True)
            (brain_a / "harness" / "session.json").write_text(
                json.dumps({"active": False, "projectId": pid_a}),
                encoding="utf-8",
            )
            (brain_a / ".system_generated" / "logs" / "transcript.jsonl").write_text(
                "\n".join([
                    json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-20T10:00:00Z", "content": "Compare TCP and UDP"}),
                    json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-20T10:00:04Z", "model": "gemini-4-hydrogen-low", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 50, "content": "TCP is reliable; UDP is connectionless.", "tool_calls": []}),
                ]) + "\n",
                encoding="utf-8",
            )

            col = live_ab.collect_batch(base_dir=base_dir, batch_num=1, app_data_dir=app_data, out_dir=out_dir)
            self.assertEqual(col["expectedTrials"], 18)
            self.assertEqual(col["collectedCount"], 1)
            self.assertEqual(col["pendingCount"], 17)
            self.assertEqual(col["invalidCount"], 0)
            self.assertEqual(col["collected"], ["P02-live-a-ro-unrelated_rep1_A"])

            # Coordinator session mentioning pending trial paths must never be misattributed.
            coord_cid = "dddddddd-dddd-dddd-dddd-dddddddddddd"
            coord_brain = app_data / "brain" / coord_cid
            (coord_brain / "harness").mkdir(parents=True, exist_ok=True)
            (coord_brain / ".system_generated" / "logs").mkdir(parents=True, exist_ok=True)
            (coord_brain / "harness" / "session.json").write_text(
                json.dumps({"active": True, "projectId": "0000000000000000"}),
                encoding="utf-8",
            )
            (coord_brain / ".system_generated" / "logs" / "transcript.jsonl").write_text(
                json.dumps({
                    "step_index": 0,
                    "type": "PLANNER_RESPONSE",
                    "content": "Checking C:/ab_ws/P02-live-a-ro-unrelated_rep2_A/app.py via collect-batch",
                }) + "\n",
                encoding="utf-8",
            )
            col2 = live_ab.collect_batch(base_dir=base_dir, batch_num=1, app_data_dir=app_data, out_dir=out_dir)
            self.assertEqual(col2["collectedCount"], 1)
            self.assertEqual(col2["pendingCount"], 17)
            self.assertEqual(col2["invalidCount"], 0)

    def test_combined_activate_harness_turn_is_collected_as_complete_task_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_dir = root / "ab_ws"
            app_data = root / "appdata"
            out_dir = root / "results"
            pair = live_ab.setup_paired_trial(
                case_id="P01-live-a-ro-explain",
                rep=3,
                base_dir=base_dir,
            )
            ws_b = Path(pair["conditions"]["harness_active"]["workspace"])
            pid_b = pair["conditions"]["harness_active"]["projectId"]
            cid_b = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
            brain_b = app_data / "brain" / cid_b
            (brain_b / "harness").mkdir(parents=True, exist_ok=True)
            (brain_b / ".system_generated" / "logs").mkdir(parents=True, exist_ok=True)
            (brain_b / "harness" / "session.json").write_text(
                json.dumps({"active": True, "projectId": pid_b}),
                encoding="utf-8",
            )
            (brain_b / "harness" / "task_state.json").write_text(
                json.dumps({"status": "IDLE", "correctionAttempts": 0}),
                encoding="utf-8",
            )
            (brain_b / ".system_generated" / "logs" / "transcript.jsonl").write_text(
                "\n".join([
                    json.dumps({
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "created_at": "2026-12-22T15:24:43Z",
                        "content": "<USER_REQUEST>\n/activate-harness Explain what compute_tax in app/calc_tax.py computes. Do not edit any files or run tests.\n</USER_REQUEST>",
                    }),
                    json.dumps({
                        "step_index": 1,
                        "type": "SYSTEM_MESSAGE",
                        "content": "# Universal Agent Harness — Phase 1 Active Core\n",
                    }),
                    json.dumps({
                        "step_index": 2,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-22T15:24:47Z",
                        "model": "gemini-4-hydrogen-low",
                        "input_tokens": 2000,
                        "cache_read_tokens": 1000,
                        "output_tokens": 100,
                        "content": "It computes rounded integer tax in cents.",
                        "tool_calls": [{"name": "read_file", "args": {"Path": "app/calc_tax.py"}}],
                    }),
                ]) + "\n",
                encoding="utf-8",
            )
            rec, _ = live_ab.collect_trial_evidence(
                trial_dir=ws_b,
                conversation_id=cid_b,
                app_data_dir=app_data,
                out_dir=out_dir,
            )
            self.assertEqual(rec["taskOutcome"], "success")
            self.assertTrue(rec["verificationOutcome"]["validEvidence"])
            self.assertEqual(rec["objectiveChecks"]["turnsCompleted"], 1)
            self.assertEqual(rec["elapsedMs"], 4000.0)
            self.assertIsNone(rec["activationElapsedMs"])
            self.assertEqual(rec["tokenBreakdown"]["taskOnly"]["inputTokens"], 2000)


if __name__ == "__main__":
    unittest.main()
