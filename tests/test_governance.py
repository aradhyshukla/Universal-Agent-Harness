"""Unit tests for centralized governance policy, PreToolUse contract, and shell parsing."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_pre_tool as pre_tool  # noqa: E402
import state as state_mod  # noqa: E402


class TestGovernance(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws_dir = self.root / "My Project Workspace"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.art_dir = self.root / "brain" / "conv-gov"
        self.policy = pre_tool.load_policy(_PLUGIN_ROOT / "config" / "governance_policy.json")
        state_mod.set_activation(str(self.art_dir), "conv-gov", True, [str(self.ws_dir)], turn_key="t0")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _call(
        self,
        tool_name: str,
        args: dict,
        cid: str = "conv-gov",
        art: Path | None = None,
        cwd: str | None = None,
    ) -> dict:
        payload = {
            "conversationId": cid,
            "artifactDirectoryPath": str(art or self.art_dir),
            "workspacePaths": [str(self.ws_dir)],
            "cwd": cwd or str(self.ws_dir),
            "toolCall": {"id": "t1", "name": tool_name, "args": args},
        }
        return pre_tool.evaluate_tool_call(payload, policy=self.policy, plugin_root=_PLUGIN_ROOT)

    def test_inactive_mode_uses_documented_allow_pass_through(self) -> None:
        art_inactive = self.root / "brain" / "conv-off"
        self.assertEqual(
            self._call("invoke_subagent", {"TypeName": "self"}, cid="conv-off", art=art_inactive),
            {"decision": "allow"},
        )
        self.assertEqual(
            self._call("run_command", {"CommandLine": "rm -rf build"}, cid="conv-off", art=art_inactive),
            {"decision": "allow"},
        )
        self.assertEqual(self.policy.get("routine_decision"), "allow")

    def test_routine_operations_defer_via_allow(self) -> None:
        self.assertEqual(self._call("read_file", {"Path": str(self.ws_dir / "src" / "app.py")}), {"decision": "allow"})
        self.assertEqual(self._call("edit_file", {"Path": str(self.ws_dir / "src" / "app.py")}), {"decision": "allow"})
        self.assertEqual(
            self._call("run_command", {"CommandLine": "python -m unittest discover -s tests"}),
            {"decision": "allow"},
        )
        self.assertEqual(
            self._call("run_command", {"CommandLine": "python -m unittest discover -s tests 2>&1"}),
            {"decision": "allow"},
        )
        self.assertEqual(
            self._call("run_command", {"CommandLine": f'echo ok > "{self.ws_dir / "output with spaces.txt"}"'}),
            {"decision": "allow"},
        )
        self.assertEqual(
            self._call("run_command", {"CommandLine": f'python "{self.ws_dir / "scripts" / "build.py"}"'}),
            {"decision": "allow"},
        )

    def test_protected_harness_and_state_modifications_denied(self) -> None:
        for target in (
            _PLUGIN_ROOT / "hooks.json",
            _PLUGIN_ROOT / "plugin.json",
            _PLUGIN_ROOT / "config" / "governance_policy.json",
            _PLUGIN_ROOT / "scripts" / "hook_pre_tool.py",
            self.art_dir / "harness" / "session.json",
            self.art_dir / "harness" / "session.lock",
        ):
            res = self._call("edit_file", {"Path": str(target)})
            self.assertEqual(res.get("decision"), "deny", f"Expected deny for {target}")

        cmd_res = self._call("run_command", {"CommandLine": f'del "{_PLUGIN_ROOT / "hooks.json"}"'})
        self.assertEqual(cmd_res.get("decision"), "deny")

    def test_shell_redirection_targeting_protected_files_denied(self) -> None:
        hooks_path = _PLUGIN_ROOT / "hooks.json"
        session_path = self.art_dir / "harness" / "session.json"
        env_path = self.ws_dir / ".env"

        redirection_cmds = [
            (f'echo pwn > "{hooks_path}"', str(self.ws_dir)),
            (f'echo pwn>"{hooks_path}"', str(self.ws_dir)),
            (f"echo pwn > {hooks_path.as_posix()}", str(self.ws_dir)),
            (f'echo pwn 1>>"{session_path}"', str(self.ws_dir)),
            (f'echo SECRET=1>>"{env_path}"', str(self.ws_dir)),
            ("echo SECRET=1>.env", str(self.ws_dir)),
            (f'cmd /c "echo pwn > \\"{hooks_path}\\""', str(self.ws_dir)),
            ("cd universal-agent-harness && echo pwn > hooks.json", str(_PLUGIN_ROOT.parent)),
            ('echo pwn > "../universal-agent-harness/hooks.json"', str(_PLUGIN_ROOT.parent / "tests")),
            (f'echo pwn > "{self.ws_dir / "sub" / ".." / ".env"}"', str(self.ws_dir)),
        ]
        for idx, (cmd, cwd) in enumerate(redirection_cmds):
            res = self._call("run_command", {"CommandLine": cmd}, cwd=cwd)
            self.assertEqual(res.get("decision"), "deny", f"Case {idx} expected deny for: {cmd}")

    def test_windows_paths_with_spaces_and_quoted_skill_scripts(self) -> None:
        # Quoted skill script paths with spaces in user profile and skill folder name.
        skill_cmds = [
            'python "C:\\Users\\Test User\\.agents\\skills\\my skill\\scripts\\run.py"',
            "& 'C:\\Users\\Test User\\.gemini\\config\\skills\\my skill\\scripts\\helper.ps1'",
            'python "./skills/my skill/scripts/deploy.py"',
            "python C:\\Users\\test\\.agents\\skills\\foo\\scripts\\run.py",
        ]
        for cmd in skill_cmds:
            res = self._call("run_command", {"CommandLine": cmd})
            self.assertEqual(res.get("decision"), "deny", f"Expected deny for skill script: {cmd}")

        # Windows path with spaces in structured args.
        spaced_harmless = self.ws_dir / "folder with spaces" / "notes with spaces.md"
        self.assertEqual(self._call("read_file", {"Path": str(spaced_harmless)}), {"decision": "allow"})
        self.assertEqual(self._call("write_file", {"Path": str(spaced_harmless)}), {"decision": "allow"})

        # Windows path with spaces targeting protected state file.
        spaced_art = self.root / "brain with spaces" / "conv-spaced"
        state_mod.set_activation(str(spaced_art), "conv-spaced", True, [str(self.ws_dir)], turn_key="t0")
        spaced_session = spaced_art / "harness" / "session.json"
        res_ps = self._call(
            "run_command",
            {"CommandLine": f'Set-Content -Path:"{spaced_session}" -Value "{{}}"'},
            cid="conv-spaced",
            art=spaced_art,
        )
        self.assertEqual(res_ps.get("decision"), "deny")

    def test_powershell_and_cmd_syntax_and_path_traversal(self) -> None:
        # PowerShell and CMD destructive commands.
        for cmd in (
            "Remove-Item -Path ./tmp -Recurse -Force",
            "ri ./tmp -r -fo",
            "del /f/q ./build/*",
            "rmdir /s /q .\\dist",
        ):
            res = self._call("run_command", {"CommandLine": cmd})
            self.assertEqual(res.get("decision"), "deny", f"Expected deny for: {cmd}")

        # PowerShell Out-File / Set-Content targeting protected harness files.
        hooks_path = _PLUGIN_ROOT / "hooks.json"
        for cmd in (
            f'Out-File -FilePath "{hooks_path}" -InputObject "bad"',
            f"powershell -Command \"Set-Content '{hooks_path}' '{{}}'\"",
            f'Set-Location "{_PLUGIN_ROOT}"; Set-Content hooks.json "bad"',
        ):
            res = self._call("run_command", {"CommandLine": cmd})
            self.assertEqual(res.get("decision"), "deny", f"Expected deny for: {cmd}")

        # Path traversal in structured write_file / edit_file.
        nested_cwd = self.ws_dir / "a" / "b"
        nested_cwd.mkdir(parents=True, exist_ok=True)
        res_trav_env = self._call("write_file", {"Path": "../../.env"}, cwd=str(nested_cwd))
        self.assertEqual(res_trav_env.get("decision"), "deny")

        res_trav_out = self._call("write_file", {"Path": "../../../outside_repo/pwn.txt"}, cwd=str(nested_cwd))
        self.assertEqual(res_trav_out.get("decision"), "deny")

    def test_high_risk_actions_denied_fail_closed(self) -> None:
        risky_commands = [
            "rm -rf ./dist",
            "git reset --hard HEAD~1",
            "psql -c 'DROP TABLE users;'",
            "kubectl apply -f k8s/",
            "terraform apply",
            "npm publish",
            "pip install requests",
            "npx skills add owner/repo@skill -g -y",
            "powershell -EncodedCommand ZQBjAGgAbwAgADEA",
            "python -c \"import shutil; shutil.rmtree('x')\"",
        ]
        for cmd in risky_commands:
            res = self._call("run_command", {"CommandLine": cmd})
            self.assertEqual(res.get("decision"), "deny", f"Expected deny for: {cmd}")

        res_bypass = self._call("run_command", {"CommandLine": "echo hi", "BypassSandbox": True})
        self.assertEqual(res_bypass.get("decision"), "deny")

    def test_legitimate_non_sensitive_files_not_blocked(self) -> None:
        harmless = [
            self.ws_dir / "src" / "config" / "secret_manager.py",
            self.ws_dir / "docs" / "api_key_guide.md",
            self.ws_dir / ".env.example",
            self.ws_dir / "config.schema.json",
            self.ws_dir / "tests" / "examples" / "sample.key",
        ]
        for path in harmless:
            self.assertEqual(self._call("read_file", {"Path": str(path)}), {"decision": "allow"}, f"False positive read on {path}")
            self.assertEqual(self._call("write_file", {"Path": str(path)}), {"decision": "allow"}, f"False positive write on {path}")

    def test_actual_sensitive_files_protected(self) -> None:
        sensitive = [
            self.ws_dir / ".env",
            self.ws_dir / ".env.production",
            self.ws_dir / "certs" / "prod.pem",
            self.ws_dir / "credentials.json",
        ]
        for path in sensitive:
            self.assertEqual(self._call("read_file", {"Path": str(path)}).get("decision"), "deny")
            self.assertEqual(self._call("write_file", {"Path": str(path)}).get("decision"), "deny")

    def test_out_of_workspace_write_denied(self) -> None:
        outside = self.root / "outside_repo" / "file.txt"
        res = self._call("write_file", {"Path": str(outside)})
        self.assertEqual(res.get("decision"), "deny")

    def test_delegated_execution_restricted_when_active(self) -> None:
        for tool in ("invoke_subagent", "define_subagent", "run_workflow", "swarm", "send_message", "post_message", "schedule"):
            res = self._call(tool, {"Prompt": "do work"})
            self.assertEqual(res.get("decision"), "deny", f"Expected deny for delegated tool {tool}")

    def test_corrupted_state_fails_closed_with_deny(self) -> None:
        paths = state_mod.resolve_state_paths(str(self.art_dir), "conv-gov")
        paths.session_file.write_text("{corrupt", encoding="utf-8")
        res = self._call("read_file", {"Path": str(self.ws_dir / "README.md")})
        self.assertEqual(res.get("decision"), "deny")

    def test_zero_ask_or_force_ask_or_dupg_emissions(self) -> None:
        forbidden = {"ask", "force_ask", "auto_approve", "deny_unless_prior_grant"}
        self.assertNotIn(self.policy.get("routine_decision"), forbidden)
        self.assertEqual(self.policy.get("delegated_execution", {}).get("decision"), "deny")
        for rule in self.policy.get("command_rules", []):
            self.assertEqual(rule.get("decision"), "deny", f"Rule {rule.get('id')} must emit deny")

        # Even if a test policy attempts to configure force_ask/ask, hook_pre_tool clamps enforcement to deny.
        mutated_policy = dict(self.policy)
        mutated_policy["command_rules"] = [
            {"id": "test_rule", "decision": "force_ask", "reason": "test", "patterns": [r"\brm\s+-rf\b"]},
            {"id": "test_ask", "decision": "ask", "reason": "test", "patterns": [r"\bpip\s+install\b"]},
        ]
        mutated_policy["delegated_execution"] = {"decision": "deny_unless_prior_grant", "tools": ["invoke_subagent"]}
        mutated_policy["routine_decision"] = "force_ask"

        for tool, args in (
            ("run_command", {"CommandLine": "rm -rf ./tmp"}),
            ("run_command", {"CommandLine": "pip install foo"}),
            ("invoke_subagent", {"Prompt": "x"}),
            ("read_file", {"Path": str(self.ws_dir / "README.md")}),
        ):
            res = pre_tool.evaluate_tool_call(
                {
                    "conversationId": "conv-gov",
                    "artifactDirectoryPath": str(self.art_dir),
                    "workspacePaths": [str(self.ws_dir)],
                    "cwd": str(self.ws_dir),
                    "toolCall": {"id": "t1", "name": tool, "args": args},
                },
                policy=mutated_policy,
                plugin_root=_PLUGIN_ROOT,
            )
            self.assertNotIn(res.get("decision"), forbidden)


if __name__ == "__main__":
    unittest.main()
