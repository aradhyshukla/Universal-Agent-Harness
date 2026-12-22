"""Unit tests for Phase 4 selective, bounded memory retrieval."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import memory_admission as admission_mod  # noqa: E402
import memory_retrieval as retrieval_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402


class TestMemoryRetrieval(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / "repo"
        (self.ws / "scripts").mkdir(parents=True, exist_ok=True)
        (self.ws / "scripts" / "sensor.py").write_text("print('sensor')\n", encoding="utf-8")
        self.mem_root = self.root / "mem_root"
        self.identity = store_mod.resolve_project_identity([str(self.ws)])
        assert self.identity is not None

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_zero_memory_for_inactive_trivial_or_irrelevant_queries(self) -> None:
        admission_mod.admit_candidate(
            self.identity,
            {
                "category": "Verified Solutions",
                "title": "Sensor timeout configuration",
                "summary": "scripts/sensor.py validates unittest suites with timeout=120 seconds.",
                "tags": ["sensor", "unittest"],
                "paths": ["scripts/sensor.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "sourceReceiptIds": ["rcpt-aaaaaaaaaaaa"],
            },
            is_active=True,
            memory_root=self.mem_root,
        )

        # Inactive mode returns empty without opening or mutating anything.
        res_off = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=False,
            prompt="Inspect scripts/sensor.py timeout logic",
            memory_root=self.mem_root,
        )
        self.assertEqual(res_off["selected"], [])
        self.assertEqual(res_off["formattedBlock"], "")

        # Trivial greeting or minimal turn skips retrieval.
        res_triv = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="hello",
            guide_profile="minimal",
            memory_root=self.mem_root,
        )
        self.assertEqual(res_triv["selected"], [])
        self.assertEqual(res_triv["skippedReason"], "trivial_or_minimal_turn")

        # Unrelated topic falls below relevance threshold and injects zero bytes.
        res_unrel = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="Draft a marketing newsletter for quarterly stakeholders",
            guide_profile="full",
            memory_root=self.mem_root,
        )
        self.assertEqual(res_unrel["selected"], [])
        self.assertFalse(res_unrel["needsMemoryGuide"])

    def test_bounded_count_and_byte_budget_and_path_ranking(self) -> None:
        for i in range(8):
            admission_mod.admit_candidate(
                self.identity,
                {
                    "category": "Architecture Decisions",
                    "title": f"Sensor validation architecture note {i}",
                    "summary": (
                        f"Decision {i}: scripts/sensor.py must preserve strict read-only sensor execution and deterministic failure classification without modifying source trees."
                        + (" extra" * 35)
                    ),
                    "tags": ["sensor", "validation"],
                    "paths": ["scripts/sensor.py"] if i == 0 else [],
                    "evidenceClass": "USER_APPROVED",
                },
                is_active=True,
                memory_root=self.mem_root,
            )

        res = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="Update validation handling inside scripts/sensor.py cleanly",
            guide_profile="full",
            memory_root=self.mem_root,
        )
        selected = res["selected"]
        self.assertGreaterEqual(len(selected), 1)
        self.assertLessEqual(len(selected), 5)
        self.assertLessEqual(len(res["formattedBlock"].encode("utf-8")), 2000)
        # Path-matched record ranks first.
        self.assertIn("scripts/sensor.py", selected[0]["paths"])
        self.assertIn("Data-Only Historical Notes", res["formattedBlock"])

    def test_staleness_detection_for_deleted_file_and_aged_timestamp(self) -> None:
        gone_file = self.ws / "scripts" / "temporary_module.py"
        gone_file.write_text("x = 1\n", encoding="utf-8")
        out = admission_mod.admit_candidate(
            self.identity,
            {
                "category": "Project Facts",
                "title": "Temporary module helper",
                "summary": "Helper functions live inside scripts/temporary_module.py.",
                "tags": ["temporary_module", "helper"],
                "paths": ["scripts/temporary_module.py"],
                "evidenceClass": "VERIFIED_SOURCE",
            },
            is_active=True,
            memory_root=self.mem_root,
        )
        self.assertTrue(out["admitted"])
        rec_id = out["record"]["recordId"]

        # Remove referenced workspace file -> evaluate_staleness detects STALE, and normal retrieval excludes STALE.
        gone_file.unlink()
        pol = store_mod.load_memory_policy()
        loaded_rec, _ = store_mod.get_record(self.identity.project_id, rec_id, memory_root=self.mem_root)
        assert loaded_rec is not None
        eff_st, reasons = retrieval_mod.evaluate_staleness(loaded_rec, self.identity, pol)
        self.assertEqual(eff_st, "STALE")
        self.assertIn("referenced_path_missing", reasons)

        res = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="Refactor scripts/temporary_module.py helper functions",
            memory_root=self.mem_root,
        )
        self.assertEqual(res["selected"], [])
        self.assertEqual(res["formattedBlock"], "")

        # Aged timestamp also triggers STALE evaluation and exclusion from normal retrieval.
        gone_file.write_text("x = 1\n", encoding="utf-8")
        paths = store_mod.resolve_project_memory_paths(self.identity.project_id, memory_root=self.mem_root)
        conn = sqlite3.connect(str(paths.db_path))
        conn.execute(
            "UPDATE memory_records SET verified_at = '2020-01-01T00:00:00Z' WHERE record_id = ?",
            (rec_id,),
        )
        conn.commit()
        conn.close()
        loaded_aged, _ = store_mod.get_record(self.identity.project_id, rec_id, memory_root=self.mem_root)
        assert loaded_aged is not None
        eff_aged, aged_reasons = retrieval_mod.evaluate_staleness(loaded_aged, self.identity, pol)
        self.assertEqual(eff_aged, "STALE")
        self.assertTrue(any(r.startswith("aged>") for r in aged_reasons))

        res_aged = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="Refactor scripts/temporary_module.py helper functions",
            memory_root=self.mem_root,
        )
        self.assertEqual(res_aged["selected"], [])

    def test_unrelated_tcp_udp_generic_memory_terms_and_conflicted_excluded(self) -> None:
        (self.ws / "dev" / "fixtures" / "phase4_live_retest").mkdir(parents=True, exist_ok=True)
        rg = self.ws / "dev" / "fixtures" / "phase4_live_retest" / "range_guard.py"
        rg.write_text("def in_bounds(v, lo, hi): return lo <= v <= hi\n", encoding="utf-8")

        # 1. Seed ACTIVE verified remediation + ACTIVE preference + CONFLICTED record + SUPERSEDED record.
        store_mod.upsert_record(
            self.identity,
            {
                "category": "Verified Solutions",
                "title": "Verified remediation in dev/fixtures/phase4_live_retest/range_guard.py (py_unittest)",
                "summary": (
                    "Failure: py_unittest (implementation_defect; 1/3 failed: test_inclusive_endpoints_accepted). "
                    "Component: dev/fixtures/phase4_live_retest/range_guard.py. "
                    "Fix: low < value < high -> low <= value <= high (3/3 passed). Conditions: sensor=py_unittest."
                ),
                "tags": ["verified-remediation", "py_unittest", "python"],
                "paths": ["dev/fixtures/phase4_live_retest/range_guard.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "sourceReceiptIds": ["rcpt-4d4d392eaab8ad"],
            },
            memory_root=self.mem_root,
        )
        store_mod.upsert_record(
            self.identity,
            {
                "category": "User-Approved Preferences",
                "title": "Fixture dev/fixtures/phase4_live_admission uses stdlib unittest discovery. Context...",
                "summary": "Fixture uses unittest discovery. Report PermissionError in this context for tools and files.",
                "tags": ["user-approved"],
                "paths": [],
                "evidenceClass": "USER_APPROVED",
            },
            memory_root=self.mem_root,
        )
        # Contradictory pair -> marked CONFLICTED.
        store_mod.upsert_record(
            self.identity,
            {
                "category": "Project Facts",
                "title": "Range check v1 in range_guard.py",
                "summary": "Legacy range_guard.py behavior uses unittest check A.",
                "tags": ["py_unittest", "range_guard"],
                "paths": ["dev/fixtures/phase4_live_retest/range_guard.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "conflictKey": "legacy:range",
                "supersedeOnConflict": False,
                "sourceReceiptIds": ["rcpt-111111111111"],
            },
            memory_root=self.mem_root,
        )
        store_mod.upsert_record(
            self.identity,
            {
                "category": "Project Facts",
                "title": "Range check v2 in range_guard.py",
                "summary": "Contradictory range_guard.py behavior uses unittest check B.",
                "tags": ["py_unittest", "range_guard"],
                "paths": ["dev/fixtures/phase4_live_retest/range_guard.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "conflictKey": "legacy:range",
                "supersedeOnConflict": False,
                "sourceReceiptIds": ["rcpt-222222222222"],
            },
            memory_root=self.mem_root,
        )

        # Exact Live Test D TCP/UDP diagnostic prompt -> MUST return ZERO records!
        tcp_udp_prompt = (
            "Explain the difference between TCP and UDP in three concise sentences. "
            "Report whether any Project Memory records were injected into your context for this turn. "
            "Do not run tools or modify files."
        )
        res_tcp = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt=tcp_udp_prompt,
            guide_profile="full",
            memory_root=self.mem_root,
        )
        self.assertEqual(res_tcp["selected"], [])
        self.assertEqual(res_tcp["formattedBlock"], "")

        # Generic memory/project/context terminology -> MUST return ZERO records!
        res_meta = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="Explain memory records in this project context using read-only tools and report previous files.",
            guide_profile="full",
            memory_root=self.mem_root,
        )
        self.assertEqual(res_meta["selected"], [])

        # Genuinely relevant prompt retrieves ONLY ACTIVE relevant records and EXCLUDES CONFLICTED ones!
        res_rel = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="Inspect dev/fixtures/phase4_live_retest/range_guard.py and explain how inclusive bounds and unittest validation work.",
            guide_profile="full",
            memory_root=self.mem_root,
        )
        self.assertGreaterEqual(len(res_rel["selected"]), 1)
        self.assertTrue(all(r["status"] == "ACTIVE" for r in res_rel["selected"]))
        self.assertIn("Current-Turn Selective Injection", res_rel["formattedBlock"])
        self.assertTrue(any(p.endswith("range_guard.py") for r in res_rel["selected"] for p in r["paths"]))

    def test_fts5_does_not_suppress_like_compound_and_substring_matches(self) -> None:
        (self.ws / "scripts" / "noise_mod.py").write_text("x = 1\n", encoding="utf-8")
        (self.ws / "scripts" / "calculator.py").write_text("x = 2\n", encoding="utf-8")

        r_fts = store_mod.upsert_record(
            self.identity,
            {
                "category": "Project Facts",
                "title": "Audit log baseline",
                "summary": "Audit telemetry runs on noise_mod checks.",
                "tags": ["audit"],
                "paths": ["scripts/noise_mod.py"],
                "evidenceClass": "VERIFIED_SOURCE",
            },
            memory_root=self.mem_root,
        )["record"]
        r_comp = store_mod.upsert_record(
            self.identity,
            {
                "category": "Verified Solutions",
                "title": "Calculator boundary guard",
                "summary": "Prevents calcOverflow in precalc arithmetic path.",
                "tags": ["arithmetic_guard"],
                "paths": ["scripts/calculator.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "sourceReceiptIds": ["rcpt-cccccccccccc"],
            },
            memory_root=self.mem_root,
        )["record"]

        # Query matches r_fts via FTS5 ("audit"), while "calc" only matches r_comp as a
        # substring/compound identifier ("calculator", "calcOverflow", "precalc").
        candidates = store_mod.search_candidates(
            self.identity.project_id,
            "audit calc",
            limit=10,
            memory_root=self.mem_root,
        )
        found_ids = {rec["recordId"] for rec in candidates}
        self.assertIn(r_fts["recordId"], found_ids)
        self.assertIn(r_comp["recordId"], found_ids)

    def test_partially_missing_fts_index_and_downstream_rejected_fts_hits_preserve_recall(self) -> None:
        deleted_mod = self.ws / "scripts" / "deleted_mod.py"
        deleted_mod.write_text("x = 1\n", encoding="utf-8")
        (self.ws / "scripts" / "unrelated.py").write_text("x = 1\n", encoding="utf-8")
        (self.ws / "scripts" / "billing_core.py").write_text("x = 2\n", encoding="utf-8")

        rec_stale_fts = store_mod.upsert_record(
            self.identity,
            {
                "category": "Project Facts",
                "title": "Python deleted surcharge helper",
                "summary": "Legacy python helper in deleted_mod for surcharge calculation.",
                "tags": ["python", "surcharge"],
                "paths": ["scripts/deleted_mod.py"],
                "evidenceClass": "VERIFIED_SOURCE",
            },
            memory_root=self.mem_root,
        )["record"]
        rec_low_score_fts = store_mod.upsert_record(
            self.identity,
            {
                "category": "Project Facts",
                "title": "Unrelated python script note",
                "summary": "Runs python lint on unrelated script.",
                "tags": ["python"],
                "paths": ["scripts/unrelated.py"],
                "evidenceClass": "VERIFIED_SOURCE",
            },
            memory_root=self.mem_root,
        )["record"]
        rec_missing_fts = store_mod.upsert_record(
            self.identity,
            {
                "category": "Verified Solutions",
                "title": "Verified fix in scripts/billing_core.py (py_unittest)",
                "summary": "Fixed rounding surcharge defect in billing_core.py via python unittest.",
                "tags": ["verified-remediation", "surcharge", "python"],
                "paths": ["scripts/billing_core.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "sourceReceiptIds": ["rcpt-bbbbbbbbbbbb"],
            },
            memory_root=self.mem_root,
        )["record"]

        # Remove ONLY rec_missing_fts from memory_fts while keeping rec_stale_fts and rec_low_score_fts indexed,
        # and make rec_stale_fts stale on disk so both remaining FTS5 hits get rejected downstream.
        deleted_mod.unlink()
        paths = store_mod.resolve_project_memory_paths(self.identity.project_id, memory_root=self.mem_root)
        conn = sqlite3.connect(str(paths.db_path))
        conn.execute("DELETE FROM memory_fts WHERE record_id = ?", (rec_missing_fts["recordId"],))
        conn.commit()
        conn.close()

        res = retrieval_mod.retrieve_relevant_memories(
            self.identity,
            is_active=True,
            prompt="Fix rounding surcharge bug in scripts/billing_core.py using python",
            guide_profile="full",
            memory_root=self.mem_root,
        )
        selected_ids = {rec["recordId"] for rec in res["selected"]}
        self.assertNotIn(rec_stale_fts["recordId"], selected_ids)
        self.assertNotIn(rec_low_score_fts["recordId"], selected_ids)
        self.assertIn(rec_missing_fts["recordId"], selected_ids)


if __name__ == "__main__":
    unittest.main()
