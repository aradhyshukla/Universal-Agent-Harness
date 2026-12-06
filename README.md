# Universal Agent Harness (Phases 1–4 Verified; Phase 5 Gated)

A lightweight, conversation-scoped governance, orchestration, validation, bounded correction, and persistent project memory plugin built around the native Google Antigravity runtime.

## Implemented Scope (Phases 1–4)

- **Native Antigravity plugin packaging** (`universal-agent-harness/`, registered strictly at the workspace level via `.agents/plugins.json`; global installation remains prohibited)
- **Conversation-scoped activation** (`/activate-harness`, `/stop-harness`), disabled by default for every new conversation
- **Deterministic lifecycle hooks** (`SessionStart`, `PreInvocation`, narrowed `PreToolUse`, narrowed `PostToolUse`, `Stop`) implemented with Python standard library only
- **Fail-closed deny-by-default governance** protecting harness internals (`session.json`, `task_state.json`, `receipts/`, `prompts/`, `scripts/`, `config/`), global Antigravity config, existing skills, and sensitive resources while active
- **Phase 2 Guides & Existing Skill Integration** (`prompts/orchestrator.md`, `prompts/skill-routing.md`) with selective context loading (`minimal` / `triage` / `full`), 3-level complexity triage, structured planning, and native `<skills>` routing without skill duplication
- **Phase 3 Sensors, Receipts & Bounded Correction**:
  - Stack-aware sensor detection & safe execution (`scripts/sensor_runner.py`, `config/sensor_policy.json`) with `shell=False` and no auto-installations
  - Task-scoped verification receipts (`<artifactDirectoryPath>/harness/receipts/`) and task lifecycle state (`task_state.json`) with source-fingerprint staleness detection and zero-test/all-skipped guards
  - Deterministic acceptance gate (`scripts/acceptance_gate.py`) enforced on `PostToolUse` and `Stop` with a bounded **3-attempt** `Diagnose -> Fix -> Retest` correction loop and honest `ESCALATED` / `BLOCKED` / `UNVERIFIED` reporting
  - Selective `prompts/validation.md` (`full` profile with validation intent only) preserving `minimal`, `triage`, and read-only `full` fast paths
- **Phase 4 Persistent Project Memory, Selective Retrieval & Verified Learning**:
  - User-local, project-isolated SQLite store (`%LOCALAPPDATA%\UniversalAgentHarness\memory\projects\<project-id>\memory.sqlite3` on Windows; XDG data directory on POSIX) using `WAL`, FTS5 with parameterized `LIKE` fallback, canonical workspace identity validation (`memory_store.py`), and `content_digest` tampering quarantine
  - Deterministic safety & evidence admission (`memory_admission.py`, `config/memory_policy.json`) blocking secrets, PII, prompt injections, unverified candidates, and cancelled/deactivated tasks while learning from `VERIFIED`, `BLOCKED`, `ESCALATED`, and explicit `USER_APPROVED` directives
  - Selective, bounded retrieval (`memory_retrieval.py`: `<= 5` records, `<= 2,000` UTF-8 bytes, zero injection when inactive/trivial/unrelated) paired with conditional `prompts/memory.md`
  - Standalone inspection & maintenance CLI (`scripts/memory_maintenance.py`: `inspect`, `list`, `show`, `mark`, `remove`, `clear`, `disable`, `enable`, `export`, `backup`, `restore`)
- **Normal-mode preservation** when inactive and zero duplication or modification of existing skills

## Directory Layout

- `universal-agent-harness/` — Antigravity plugin bundle (`plugin.json`, `hooks.json`, activation skills, governance/sensor/memory policies, Phase 1–4 prompts, Python stdlib hook, validation, & memory scripts)
- `tests/` — Standard-library `unittest` suite (`103` tests across `18` test modules covering Phases 1–4)
- `dev/` — Workspace-local development artifacts (`scripts/sim_phase3_e2e.py`, `scripts/sim_phase4_e2e.py`, `scripts/bench_phase3.py`, `scripts/bench_phase4.py`, `checkpoints/` with SHA-256 manifests and recoverable source snapshots), excluded from the distributable `universal-agent-harness/` plugin
- `docs/` — Architecture, installation/rollback instructions, [Phase 4 memory guide](docs/memory.md), and Phase 1–4 verification reports

## Requirements & Running Tests

- **Runtime**: Python `3.10+` standard library only (zero third-party packages; tested on Python `3.14`).
- **`PATH` Requirement**: `universal-agent-harness/hooks.json` executes `python -S scripts/...`, so a `python` binary/symlink (`3.10+`) must be available on `PATH` (on macOS/Linux systems with only `python3`, ensure `python` resolves to `python3`).

```powershell
python -m unittest discover -s tests -v
```

See [docs/installation.md](docs/installation.md) for workspace registration and rollback instructions, [docs/memory.md](docs/memory.md) for memory maintenance CLI usage, and [docs/phase-4-report.md](docs/phase-4-report.md) for the consolidated Phase 4 verification results, benchmarks, limitations, and live evidence matrix.
