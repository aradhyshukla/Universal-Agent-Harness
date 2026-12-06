"""Deterministic tests for Phase 2 skill-routing invariants and plugin hygiene."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_pre_invocation as pre_inv  # noqa: E402


class TestSkillRoutingAndHygiene(unittest.TestCase):
    def test_no_duplicate_development_skills_in_plugin(self) -> None:
        skills_dir = _PLUGIN_ROOT / "skills"
        found = sorted(p.name for p in skills_dir.iterdir() if p.is_dir())
        self.assertEqual(found, ["activate-harness", "stop-harness"])

    def test_guide_profile_routing_for_universal_stacks(self) -> None:
        # Short read-only questions stay in triage profile.
        self.assertEqual(pre_inv._select_guide_profile("What does this module do?"), "triage")
        self.assertEqual(pre_inv._select_guide_profile("Explain the folder layout"), "triage")

        # One-line security / DB / ML / frontend / debugging tasks receive full Guides.
        for prompt in (
            "Fix 1-line auth bypass in login.py",
            "Update SQL schema migration for users table",
            "Debug NaN loss in PyTorch training loop",
            "Build React dashboard component with accessibility",
            "Find a skill for Terraform drift detection",
            "Create RAG pipeline with LangGraph and evals",
        ):
            self.assertEqual(pre_inv._select_guide_profile(prompt), "full", f"Expected full profile for {prompt!r}")

    def test_prompts_preserve_phase1_constraints_and_no_extra_dependencies(self) -> None:
        orch = (_PLUGIN_ROOT / "prompts" / "orchestrator.md").read_text(encoding="utf-8")
        routing = (_PLUGIN_ROOT / "prompts" / "skill-routing.md").read_text(encoding="utf-8")

        self.assertIn("Level 1", orch)
        self.assertIn("Level 2", orch)
        self.assertIn("Level 3", orch)
        self.assertIn("Risk overrides apparent size", orch)
        self.assertIn("invoke_subagent", orch)

        self.assertIn("find-skills", routing)
        self.assertIn("skill-security-audit", routing)
        self.assertIn("npx skills add", routing)
        self.assertIn("using-superpowers", routing)
        self.assertIn("task-observer", routing)

        # Ensure scripts remain Python standard-library only (no third-party imports).
        stdlib_names = set(sys.stdlib_module_names)
        local_names = {p.stem for p in _SCRIPTS_DIR.glob("*.py")}
        for script_path in _SCRIPTS_DIR.glob("*.py"):
            src = script_path.read_text(encoding="utf-8")
            for line in src.splitlines():
                s = line.strip()
                if s.startswith("import ") or s.startswith("from "):
                    mod = s.split()[1].split(".")[0]
                    if mod == "__future__":
                        continue
                    self.assertTrue(
                        mod in stdlib_names or mod in local_names,
                        f"Disallowed non-stdlib import {mod!r} in {script_path.name}",
                    )


if __name__ == "__main__":
    unittest.main()
