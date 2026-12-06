"""Deterministic tests for verification receipt integrity, freshness, and provenance."""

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

import receipts as receipts_mod  # noqa: E402


class TestReceipts(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.art = str(self.root / "brain" / "conv-r")
        self.ws = str(self.root / "repo")
        Path(self.ws).mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _valid_receipt(self, **overrides: object) -> dict:
        kwargs = dict(
            conversation_id="conv-r",
            task_id="task-1",
            user_turn_key="user_step:2:abc",
            sensor_id="py_unittest",
            sensor_category="functional",
            command="python -m unittest",
            working_directory=self.ws,
            target_scope=["app.py"],
            started_at="2026-12-05T00:00:00Z",
            completed_at="2026-12-05T00:00:01Z",
            duration_ms=120.5,
            exit_code=0,
            status="PASS",
            output_text="Ran 5 tests in 0.05s\n\nOK",
            source_fingerprint="fp:1:1111",
            attempt_number=0,
            failure_classification=None,
            provenance="post_tool_use_hook",
        )
        kwargs.update(overrides)
        return receipts_mod.create_receipt(**kwargs)

    def test_save_load_and_validate_fresh_receipt(self) -> None:
        rcpt = self._valid_receipt()
        receipts_mod.save_receipt(self.art, "conv-r", rcpt)
        loaded, corrupted = receipts_mod.load_task_receipts(self.art, "conv-r", task_id="task-1")
        self.assertEqual(corrupted, [])
        self.assertEqual(len(loaded), 1)

        eff, reason = receipts_mod.validate_receipt(
            loaded[0],
            expected_conversation_id="conv-r",
            expected_task_id="task-1",
            expected_working_directory=self.ws,
            current_source_fingerprint="fp:1:1111",
            expected_attempt=0,
        )
        self.assertEqual(eff, "PASS", reason)

    def test_stale_wrong_bindings_and_untrusted_provenance(self) -> None:
        rcpt = self._valid_receipt()
        # Source modified -> STALE
        eff, _ = receipts_mod.validate_receipt(
            rcpt,
            expected_conversation_id="conv-r",
            expected_task_id="task-1",
            expected_working_directory=self.ws,
            current_source_fingerprint="fp:1:2222",
            expected_attempt=0,
        )
        self.assertEqual(eff, "STALE")

        # Older attempt -> STALE
        eff_att, _ = receipts_mod.validate_receipt(
            rcpt,
            expected_conversation_id="conv-r",
            expected_task_id="task-1",
            expected_working_directory=self.ws,
            current_source_fingerprint="fp:1:1111",
            expected_attempt=1,
        )
        self.assertEqual(eff_att, "STALE")

        # Wrong taskId -> UNVERIFIED
        eff_task, _ = receipts_mod.validate_receipt(
            rcpt,
            expected_conversation_id="conv-r",
            expected_task_id="task-other",
            expected_working_directory=self.ws,
            current_source_fingerprint="fp:1:1111",
        )
        self.assertEqual(eff_task, "UNVERIFIED")

        # Wrong conversationId -> UNVERIFIED
        eff_conv, _ = receipts_mod.validate_receipt(
            rcpt,
            expected_conversation_id="conv-other",
            expected_task_id="task-1",
            expected_working_directory=self.ws,
            current_source_fingerprint="fp:1:1111",
        )
        self.assertEqual(eff_conv, "UNVERIFIED")

        # Wrong workingDirectory -> UNVERIFIED
        eff_wd, _ = receipts_mod.validate_receipt(
            rcpt,
            expected_conversation_id="conv-r",
            expected_task_id="task-1",
            expected_working_directory=str(self.root / "other_repo"),
            current_source_fingerprint="fp:1:1111",
        )
        self.assertEqual(eff_wd, "UNVERIFIED")

        # Untrusted provenance -> UNVERIFIED
        untrusted = self._valid_receipt(provenance="unverified_external")
        eff_prov, _ = receipts_mod.validate_receipt(
            untrusted,
            expected_conversation_id="conv-r",
            expected_task_id="task-1",
            expected_working_directory=self.ws,
            current_source_fingerprint="fp:1:1111",
        )
        self.assertEqual(eff_prov, "UNVERIFIED")

        # Invalid status / missing field
        bad = dict(rcpt)
        bad["status"] = "BOGUS"
        self.assertEqual(
            receipts_mod.validate_receipt(
                bad,
                expected_conversation_id="conv-r",
                expected_task_id="task-1",
                expected_working_directory=self.ws,
                current_source_fingerprint="fp:1:1111",
            )[0],
            "UNVERIFIED",
        )
        del bad["sensorId"]
        self.assertEqual(
            receipts_mod.validate_receipt(
                bad,
                expected_conversation_id="conv-r",
                expected_task_id="task-1",
                expected_working_directory=self.ws,
                current_source_fingerprint="fp:1:1111",
            )[0],
            "UNVERIFIED",
        )

    def test_malformed_json_zero_tests_and_all_skipped(self) -> None:
        rdir = receipts_mod._resolve_receipts_dir(self.art, "conv-r")
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "rcpt-00000000000001.json").write_text("{corrupt", encoding="utf-8")
        _, corrupted = receipts_mod.load_task_receipts(self.art, "conv-r")
        self.assertEqual(corrupted, ["rcpt-00000000000001.json"])

        r_zero = self._valid_receipt(output_text="Ran 0 tests in 0.00s\n\nOK")
        self.assertEqual(r_zero["status"], "UNVERIFIED")

        r_skip = self._valid_receipt(output_text="Ran 3 tests in 0.01s\n\nOK (skipped=3)")
        self.assertEqual(r_skip["status"], "SKIPPED")


if __name__ == "__main__":
    unittest.main()
