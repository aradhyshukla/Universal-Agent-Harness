"""Unit tests for conversation-scoped state management (scripts/state.py)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import unittest

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "universal-agent-harness" / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import state as state_mod  # noqa: E402


class TestStateEngine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.art_a = str(self.root / "brain" / "conv-a")
        self.art_b = str(self.root / "brain" / "conv-b")
        self.ws = [str(self.root / "workspace project")]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_new_conversation_defaults_to_inactive(self) -> None:
        st, exists = state_mod.load_state(self.art_a, "conv-a", self.ws)
        self.assertFalse(exists)
        self.assertFalse(st["active"])
        self.assertEqual(st["conversationId"], "conv-a")

    def test_conversation_isolation_on_activate_and_deactivate(self) -> None:
        state_mod.ensure_session_initialized(self.art_a, "conv-a", self.ws)
        state_mod.ensure_session_initialized(self.art_b, "conv-b", self.ws)

        st_a, changed_a, _ = state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="t1")
        st_b, _ = state_mod.load_state(self.art_b, "conv-b", self.ws)
        self.assertTrue(changed_a)
        self.assertTrue(st_a["active"])
        self.assertFalse(st_b["active"])

        st_a2, changed_a2, _ = state_mod.set_activation(self.art_a, "conv-a", False, self.ws, turn_key="t2")
        st_b2, _ = state_mod.load_state(self.art_b, "conv-b", self.ws)
        self.assertTrue(changed_a2)
        self.assertFalse(st_a2["active"])
        self.assertFalse(st_b2["active"])

    def test_idempotent_activation_and_deactivation(self) -> None:
        st1, changed1, handled1 = state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="t1")
        st2, changed2, handled2 = state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="t1")
        st3, changed3, handled3 = state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="t2")
        self.assertTrue(changed1)
        self.assertFalse(handled1)
        self.assertFalse(changed2)
        self.assertTrue(handled2)
        self.assertFalse(changed3)
        self.assertFalse(handled3)
        self.assertEqual(st1["activatedAt"], st2["activatedAt"])
        self.assertEqual(st1["activatedAt"], st3["activatedAt"])

        d1, dchg1, dhan1 = state_mod.set_activation(self.art_a, "conv-a", False, self.ws, turn_key="t3")
        d2, dchg2, dhan2 = state_mod.set_activation(self.art_a, "conv-a", False, self.ws, turn_key="t3")
        self.assertTrue(dchg1)
        self.assertFalse(dhan1)
        self.assertFalse(dchg2)
        self.assertTrue(dhan2)
        self.assertEqual(d1["deactivatedAt"], d2["deactivatedAt"])

    def test_session_restart_preserves_valid_state(self) -> None:
        state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="t1")
        st, created = state_mod.ensure_session_initialized(self.art_a, "conv-a", self.ws)
        self.assertFalse(created)
        self.assertTrue(st["active"])

    def test_malformed_and_mismatched_state_raises_corrupted_error(self) -> None:
        paths = state_mod.resolve_state_paths(self.art_a, "conv-a")
        paths.harness_dir.mkdir(parents=True, exist_ok=True)
        paths.session_file.write_text("{not valid json", encoding="utf-8")
        with self.assertRaises(state_mod.StateCorruptedError):
            state_mod.load_state(self.art_a, "conv-a", self.ws)

        paths.session_file.write_text(
            json.dumps({"schemaVersion": 1, "conversationId": "other-conv", "active": False}),
            encoding="utf-8",
        )
        with self.assertRaises(state_mod.StateCorruptedError):
            state_mod.load_state(self.art_a, "conv-a", self.ws)

    def test_unsafe_paths_and_ids_are_rejected(self) -> None:
        for bad_id in ("", "../escape", "a/b", "a\\b", "bad\x00id"):
            with self.assertRaises(state_mod.StatePathError):
                state_mod.validate_conversation_id(bad_id)

        for bad_art in ("", "relative/path", str(self.root / ".." / "escape"), f"{self.art_a}\x00x"):
            with self.assertRaises(state_mod.StatePathError):
                state_mod.resolve_state_paths(bad_art, "conv-a")

    def test_concurrent_writes_and_unicode_space_paths(self) -> None:
        unicode_art = str(self.root / "folder with spaces" / "café-Ω" / "conv-u")

        def toggle(i: int) -> bool:
            st, _, _ = state_mod.set_activation(unicode_art, "conv-u", (i % 2 == 0), self.ws, turn_key=f"k{i}")
            return isinstance(st["active"], bool)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(toggle, range(24)))

        self.assertTrue(all(results))
        loaded, exists = state_mod.load_state(unicode_art, "conv-u", self.ws)
        self.assertTrue(exists)
        self.assertEqual(loaded["conversationId"], "conv-u")

    def test_claim_turn_injection_idempotent_and_inactive_safe(self) -> None:
        # Inactive conversation returns should_inject=False without creating session.json.
        st_off, should_off = state_mod.claim_turn_injection(self.art_a, "conv-a", "steps:1:abc", self.ws)
        self.assertFalse(st_off["active"])
        self.assertFalse(should_off)
        paths = state_mod.resolve_state_paths(self.art_a, "conv-a")
        self.assertFalse(paths.session_file.exists())

        # Activate on turn t0: activation claims t0 so same-turn follow-up does not double-inject.
        state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="steps:0:act")
        _, should_same = state_mod.claim_turn_injection(self.art_a, "conv-a", "steps:0:act", self.ws)
        self.assertFalse(should_same)

        # Next turn claims once, duplicate claim in same turn returns False.
        _, should_t1 = state_mod.claim_turn_injection(self.art_a, "conv-a", "steps:3:msg", self.ws)
        _, should_t1_dup = state_mod.claim_turn_injection(self.art_a, "conv-a", "steps:3:msg", self.ws)
        self.assertTrue(should_t1)
        self.assertFalse(should_t1_dup)

        # Missing turn_key (None) fails safe by allowing injection without dropping active state.
        _, should_none = state_mod.claim_turn_injection(self.art_a, "conv-a", None, self.ws)
        self.assertTrue(should_none)

    def test_concurrent_claim_turn_injection_only_injects_once(self) -> None:
        state_mod.set_activation(self.art_a, "conv-a", True, self.ws, turn_key="user_step:0:act")

        def claim(_idx: int) -> bool:
            _, should = state_mod.claim_turn_injection(self.art_a, "conv-a", "user_step:5:abc", self.ws)
            return should

        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(claim, range(16)))

        self.assertEqual(sum(1 for c in claims if c), 1)


if __name__ == "__main__":
    unittest.main()
