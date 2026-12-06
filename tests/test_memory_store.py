"""Unit tests for Phase 4 persistent SQLite project memory store."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import memory_store as store_mod  # noqa: E402
import state as state_mod  # noqa: E402


class TestMemoryStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws_a = self.root / "Project Alpha"
        self.ws_b = self.root / "Project Beta"
        self.ws_a.mkdir(parents=True, exist_ok=True)
        self.ws_b.mkdir(parents=True, exist_ok=True)
        self.mem_root = self.root / "localappdata" / "memory"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_project_identity_canonical_and_fail_closed(self) -> None:
        id_a = store_mod.resolve_project_identity([str(self.ws_a)])
        self.assertIsNotNone(id_a)
        assert id_a is not None
        self.assertEqual(id_a.project_id, state_mod.derive_project_id([str(self.ws_a)]))

        if os.name == "nt":
            # Windows paths are case-insensitive -> same project_id regardless of casing.
            id_upper = store_mod.resolve_project_identity([str(self.ws_a).upper()])
            self.assertIsNotNone(id_upper)
            assert id_upper is not None
            self.assertEqual(id_a.project_id, id_upper.project_id)

        # Multi-root workspace identity is order-independent.
        m1 = store_mod.resolve_project_identity([str(self.ws_a), str(self.ws_b)])
        m2 = store_mod.resolve_project_identity([str(self.ws_b), str(self.ws_a)])
        self.assertIsNotNone(m1)
        self.assertIsNotNone(m2)
        assert m1 is not None and m2 is not None
        self.assertEqual(m1.project_id, m2.project_id)
        self.assertNotEqual(m1.project_id, id_a.project_id)

        # Missing, relative, traversal, NUL, and non-directory paths fail closed -> None.
        self.assertIsNone(store_mod.resolve_project_identity([]))
        self.assertIsNone(store_mod.resolve_project_identity(None))
        self.assertIsNone(store_mod.resolve_project_identity(["relative/path"]))
        self.assertIsNone(store_mod.resolve_project_identity([str(self.root / "does-not-exist")]))
        self.assertIsNone(store_mod.resolve_project_identity([str(self.ws_a) + "\x00bad"]))
        self.assertIsNone(store_mod.resolve_project_identity([str(self.ws_a / ".." / "Project Alpha")]))

    def test_storage_isolation_dedup_conflicts_and_quarantine(self) -> None:
        id_a = store_mod.resolve_project_identity([str(self.ws_a)])
        id_b = store_mod.resolve_project_identity([str(self.ws_b)])
        assert id_a is not None and id_b is not None

        res1 = store_mod.upsert_record(
            id_a,
            {
                "category": "Project Facts",
                "title": "Python unit test runner",
                "summary": "Project Alpha runs python -m unittest discover -s tests.",
                "tags": ["python", "unittest"],
                "paths": ["tests"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "conflictKey": "runner:main",
                "sourceReceiptIds": ["rcpt-111111111111"],
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(res1["action"], "inserted")
        rec1 = res1["record"]
        self.assertEqual(rec1["status"], "ACTIVE")

        # Duplicate digest updates metadata cleanly without creating a second row.
        res_dup = store_mod.upsert_record(
            id_a,
            {
                "category": "Project Facts",
                "title": "  Python   unit test runner ",
                "summary": "Project Alpha runs python -m unittest discover -s tests.",
                "tags": ["ci"],
                "paths": ["tests/test_a.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "conflictKey": "runner:main",
                "sourceReceiptIds": ["rcpt-222222222222"],
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(res_dup["action"], "deduplicated")
        self.assertEqual(res_dup["record"]["recordId"], rec1["recordId"])
        self.assertIn("rcpt-222222222222", res_dup["record"]["sourceReceiptIds"])

        # Project B cannot see Project A records.
        self.assertEqual(store_mod.list_records(id_b.project_id, memory_root=self.mem_root), [])

        # Contradictory entry with same conflictKey and supersedeOnConflict=False marks both CONFLICTED.
        res_conf = store_mod.upsert_record(
            id_a,
            {
                "category": "Project Facts",
                "title": "Primary runner switched to pytest",
                "summary": "Project Alpha requires pytest -q instead of unittest.",
                "tags": ["pytest"],
                "paths": ["tests"],
                "evidenceClass": "VERIFIED_SOURCE",
                "conflictKey": "runner:main",
                "supersedeOnConflict": False,
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(res_conf["action"], "conflicted")
        self.assertEqual(res_conf["record"]["status"], "CONFLICTED")
        loaded_orig, _ = store_mod.get_record(id_a.project_id, rec1["recordId"], memory_root=self.mem_root)
        self.assertEqual(loaded_orig["status"], "CONFLICTED")

        # Explicit resolution with supersedeOnConflict=True supersedes prior conflicted entries cleanly.
        res_sup = store_mod.upsert_record(
            id_a,
            {
                "category": "Architecture Decisions",
                "title": "Standardize on stdlib unittest",
                "summary": "Keep stdlib unittest as canonical runner for zero-dependency execution.",
                "tags": ["unittest"],
                "evidenceClass": "USER_APPROVED",
                "conflictKey": "runner:main",
                "supersedeOnConflict": True,
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(res_sup["action"], "inserted")
        self.assertEqual(res_sup["record"]["status"], "ACTIVE")
        self.assertEqual(res_sup["record"]["evidenceStrength"], "AUTHORITATIVE_USER")
        self.assertNotIn("confidence", res_sup["record"])
        loaded_old, _ = store_mod.get_record(id_a.project_id, rec1["recordId"], memory_root=self.mem_root)
        self.assertEqual(loaded_old["status"], "SUPERSEDED")

        # Equivalent knowledge with supersedeOnConflict=True must deduplicate, NOT supersede itself.
        res_eq = store_mod.upsert_record(
            id_a,
            {
                "category": "Architecture Decisions",
                "title": "Standardize on stdlib unittest!",
                "summary": "Keep stdlib unittest as canonical runner for zero-dependency execution",
                "tags": ["unittest"],
                "evidenceClass": "USER_APPROVED",
                "conflictKey": "runner:main",
                "supersedeOnConflict": True,
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(res_eq["action"], "deduplicated")
        self.assertEqual(res_eq["record"]["recordId"], res_sup["record"]["recordId"])
        self.assertEqual(res_eq["record"]["status"], "ACTIVE")

        # Tampering summary directly in SQLite triggers QUARANTINED status on read.
        paths_a = store_mod.resolve_project_memory_paths(id_a.project_id, memory_root=self.mem_root)
        conn = sqlite3.connect(str(paths_a.db_path))
        conn.execute(
            "UPDATE memory_records SET summary = 'TAMPERED PAYLOAD' WHERE record_id = ?",
            (res_sup["record"]["recordId"],),
        )
        conn.commit()
        conn.close()
        tampered, _ = store_mod.get_record(id_a.project_id, res_sup["record"]["recordId"], memory_root=self.mem_root)
        self.assertEqual(tampered["status"], "QUARANTINED")

    def test_fts5_search_and_like_fallback(self) -> None:
        id_a = store_mod.resolve_project_identity([str(self.ws_a)])
        assert id_a is not None
        store_mod.upsert_record(
            id_a,
            {
                "category": "Verified Solutions",
                "title": "Fix sqlite busy timeout locking",
                "summary": "Configured PRAGMA busy_timeout=5000 and WAL journal mode for concurrency.",
                "tags": ["sqlite", "wal"],
                "paths": ["scripts/memory_store.py"],
                "evidenceClass": "VERIFIED_RUNTIME",
                "sourceReceiptIds": ["rcpt-aaaaaaaaaaaa"],
            },
            memory_root=self.mem_root,
        )
        hits_fts = store_mod.search_candidates(id_a.project_id, "sqlite busy_timeout", memory_root=self.mem_root)
        self.assertEqual(len(hits_fts), 1)

        # Force fallback path when fts5_enabled = '0'.
        paths_a = store_mod.resolve_project_memory_paths(id_a.project_id, memory_root=self.mem_root)
        conn = sqlite3.connect(str(paths_a.db_path))
        conn.execute("UPDATE schema_meta SET value = '0' WHERE key = 'fts5_enabled'")
        conn.commit()
        conn.close()
        hits_like = store_mod.search_candidates(id_a.project_id, "busy_timeout", memory_root=self.mem_root)
        self.assertEqual(len(hits_like), 1)

    def test_caps_backup_restore_disable_and_concurrency(self) -> None:
        id_a = store_mod.resolve_project_identity([str(self.ws_a)])
        id_b = store_mod.resolve_project_identity([str(self.ws_b)])
        assert id_a is not None and id_b is not None

        for idx in range(3):
            res = store_mod.upsert_record(
                id_a,
                {
                    "category": "Project Facts",
                    "title": f"Fact number {idx}",
                    "summary": f"Verified fact payload number {idx} for cap test.",
                    "evidenceClass": "VERIFIED_SOURCE",
                },
                max_records_per_project=2,
                memory_root=self.mem_root,
            )
            if idx < 2:
                self.assertEqual(res["action"], "inserted")
            else:
                self.assertEqual(res["action"], "rejected_record_cap")

        backup_file = self.root / "backups" / "proj_a.sqlite3"
        store_mod.backup_project_memory(id_a.project_id, backup_file, memory_root=self.mem_root)
        self.assertTrue(backup_file.exists())

        # Refuses restoring Project A backup into Project B.
        with self.assertRaises(ValueError):
            store_mod.restore_project_memory(id_b.project_id, backup_file, memory_root=self.mem_root)

        cleared = store_mod.clear_project_memory(id_a.project_id, memory_root=self.mem_root)
        self.assertEqual(cleared, 2)
        restored = store_mod.restore_project_memory(id_a.project_id, backup_file, memory_root=self.mem_root)
        self.assertEqual(restored, 2)

        # Disabled project rejects writes cleanly.
        store_mod.set_project_disabled(id_a.project_id, True, memory_root=self.mem_root)
        res_dis = store_mod.upsert_record(
            id_a,
            {
                "category": "Project Facts",
                "title": "Blocked while disabled",
                "summary": "Should not be stored when project memory is disabled.",
                "evidenceClass": "VERIFIED_SOURCE",
            },
            memory_root=self.mem_root,
        )
        self.assertEqual(res_dis["action"], "disabled")
        store_mod.set_project_disabled(id_a.project_id, False, memory_root=self.mem_root)

        # Concurrent multi-threaded writes preserve WAL & advisory lock consistency.
        def _worker(i: int) -> str:
            out = store_mod.upsert_record(
                id_a,
                {
                    "category": "Project Facts",
                    "title": f"Concurrent fact {i}",
                    "summary": f"Concurrent write thread {i} completed safely.",
                    "evidenceClass": "VERIFIED_SOURCE",
                },
                memory_root=self.mem_root,
            )
            return out["action"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            actions = list(pool.map(_worker, range(8)))
        self.assertTrue(all(a == "inserted" for a in actions))
        self.assertEqual(len(store_mod.list_records(id_a.project_id, memory_root=self.mem_root)), 10)


if __name__ == "__main__":
    unittest.main()
