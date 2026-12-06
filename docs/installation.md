# Workspace Installation & Rollback Guide

## Workspace-Scoped Registration

This repository registers `universal-agent-harness` strictly within the workspace via `.agents/plugins.json`:

```json
{
  "entries": [
    {
      "path": ".",
      "include_only": ["universal-agent-harness"]
    }
  ]
}
```

### Verification Notes

1. Open this workspace (`Universal-Agent-Harness`) in Antigravity 2.0, Antigravity IDE, or `agy`.
2. Start a **new** conversation so Antigravity discovers `.agents/plugins.json` and loads `hooks.json` + the `/activate-harness` and `/stop-harness` skills.
3. Confirm via `/` menu or `<skills>` that `activate-harness` and `stop-harness` are available and no existing global skills or `config.json` entries were modified.
4. **Python & `PATH` Requirement**: `hooks.json` invokes `python -S scripts/...` (`Python 3.10+` required for stdlib type annotations; tested on `Python 3.14`), so `python` must be present on `PATH`.
   - **Windows**: Windows Store `python3.exe` alias failed in local testing (`The system cannot execute the specified program`), so `python` is used explicitly.
   - **macOS / Linux**: Ensure a `python` executable or symlink pointing to Python `3.10+` is on `PATH` (if your OS ships only `python3`, add a `python` -> `python3` shim on `PATH`).
5. **Windows Cross-Workspace `.agents/plugins.json` Path Rule**: When registering `universal-agent-harness` from another Windows workspace via `.agents/plugins.json`, use an explicit drive-qualified forward-slash path (for example `"path": "C:/Users/<Username>/.gemini/Universal-Agent-Harness"`). Home-relative `"~/.gemini/..."` failed plugin discovery in Antigravity `hub-2.38.0` on Windows (`GetAllPlugins` omitted the plugin and `/activate-harness` returned `"No matching results"`).
5. **Global Installation Prohibited**: **Not performed** in Phase 1 or Phase 2. Do not copy to `~/.gemini/config/plugins/` until native `Ask` / `Deny` / `Request Review` permission precedence is verified in a supported UI/CLI surface and global installation is explicitly approved.
6. **Active Governance Mode**: While `/activate-harness` is active, high-risk, sensitive, destructive, external-install, `BypassSandbox=true`, and out-of-workspace operations are hard-denied (`deny`) rather than interactively prompted, because `ask`/`force_ask` did not prompt in the tested Antigravity runtime.
7. **Phase 2 & 3 Dynamic Prompts / Hooks**: `prompts/orchestrator.md`, `prompts/skill-routing.md`, and `prompts/validation.md` are loaded dynamically by `hook_pre_invocation.py` only when active; `hooks.json` registers `SessionStart`, `PreInvocation`, narrowed `PreToolUse`, narrowed `PostToolUse`, and `Stop`. Because Antigravity captures `hooks.json` for a conversation at start, changes to `hooks.json` take effect in **new** conversations.

## Enabling & Emergency Rollback

Because Phase 1 makes zero changes outside this workspace and never modifies `~/.gemini/config/config.json` or existing skills:

1. **Manual re-enablement** (when temporarily disabled as `.agents/plugins.json.disabled`): Rename `.agents/plugins.json.disabled` back to `.agents/plugins.json`, then start a **new** conversation so Antigravity loads the plugin.
2. **Emergency rollback / disable immediately**: Rename `.agents/plugins.json` to `.agents/plugins.json.disabled` (or delete `.agents/plugins.json`) and/or toggle `Universal Agent Harness` off in Antigravity's Customizations page, then start a new conversation.
3. **Full workspace cleanup**: Remove `.agents/plugins.json` (and optionally delete `universal-agent-harness/`, `tests/`, `dev/`, `docs/`, `README.md` if removing the entire repository; `dev/` is workspace-local development tooling excluded from the distributable `universal-agent-harness/` plugin).
4. **Per-conversation runtime files**: Individual conversations that ran `/activate-harness` store `<artifactDirectoryPath>/harness/session.json`, `session.lock`, `task_state.json`, `task_state.lock`, and `receipts/*.json`; removing that `harness/` directory resets those conversations cleanly.
5. **Persistent project memory (Phase 4)**: Project-isolated SQLite databases live outside the workspace and outside `brain/` at `%LOCALAPPDATA%\UniversalAgentHarness\memory\projects\<project-id>\` on Windows (`~/.local/share/universal-agent-harness/memory/projects/<project-id>/` on POSIX). Inspect, disable, export, backup, restore, or clear memory using `universal-agent-harness/scripts/memory_maintenance.py`; see [docs/memory.md](memory.md).
