# Universal Agent Harness Architecture (Phases 1–4)

## Overview

Phases 1–4 implement the conversation-scoped governance foundation, Guides orchestration layer, automated validation & bounded correction engine, and persistent project-isolated memory system of the Universal Agent Harness as a native Antigravity plugin (`universal-agent-harness/`), registered strictly at the workspace level via `.agents/plugins.json`. Global installation remains prohibited until native permission precedence is verified.

## Component Responsibilities (Phases 1–4)

| File | Responsibility |
| :--- | :--- |
| `universal-agent-harness/plugin.json` | Antigravity plugin manifest (`name`, `displayName`, `version`, `description`, `suggestedPrompts`). |
| `universal-agent-harness/hooks.json` | Registers synchronous `SessionStart`, `PreInvocation`, narrowed `PreToolUse`, narrowed `PostToolUse`, and `Stop` command hooks (`python -S`). |
| `universal-agent-harness/skills/activate-harness/SKILL.md` | Lightweight `/activate-harness` slash-command entry point. |
| `universal-agent-harness/skills/stop-harness/SKILL.md` | Lightweight `/stop-harness` slash-command entry point. |
| `universal-agent-harness/prompts/core.md` | Minimal Phase 1 active-mode governance and operating constraints (`1,787` bytes). |
| `universal-agent-harness/prompts/orchestrator.md` | Phase 2 Guides orchestration: 3-level complexity triage, proportionate planning, task-specific acceptance criteria, and single-agent delegation fallbacks (`2,811` bytes). |
| `universal-agent-harness/prompts/skill-routing.md` | Phase 2 native `<skills>` routing, conflict resolution, and read-only `find-skills` + `skill-security-audit` guidance (`2,726` bytes). |
| `universal-agent-harness/prompts/validation.md` | Phase 3 validation & bounded correction rules (`1,401` bytes, injected in `full` profile only when validation is required). |
| `universal-agent-harness/prompts/memory.md` | Phase 4 untrusted-data memory rules (injected only when active retrieval injects project memory records). |
| `universal-agent-harness/config/governance_policy.json` | Versioned policy rules for protected directories, sensitive files, high-risk commands, `routine_decision: "allow"`, and delegated execution restrictions (`deny`). |
| `universal-agent-harness/config/sensor_policy.json` | Phase 3 budgets (`max_correction_attempts: 3`, timeouts, byte caps, file scan limits), redaction regexes, zero-test, and all-skipped patterns. |
| `universal-agent-harness/config/memory_policy.json` | Phase 4 schema version, 7 memory categories, 5 statuses, 5 evidence classes, staleness TTLs, retrieval/storage caps, and secret/PII/prompt-injection rejection patterns. |
| `universal-agent-harness/scripts/state.py` | Atomic, advisory-locked, path-validated activation state manager under `<artifactDirectoryPath>/harness/session.json`. |
| `universal-agent-harness/scripts/task_state.py` | Atomic, locked, path-validated task lifecycle manager under `<artifactDirectoryPath>/harness/task_state.json` (`IDLE`, `PLANNING`, `EXECUTING`, `VALIDATING`, `CORRECTING`, `VERIFIED`, `ESCALATED`, `BLOCKED`, `CANCELLED`), turn-intent & `intentConfidence` preservation across unfinished and completed tasks, `attach_receipt_to_task`, `cancel_unfinished_task`, idempotent `memoryAdmittedTaskId` tracking, bounded `lastCompletedTaskSummary`, and bounded workspace stat fingerprinting. |
| `universal-agent-harness/scripts/receipts.py` | Task-scoped receipts under `<artifactDirectoryPath>/harness/receipts/` with secret redaction, byte caps, test-count parsing, zero-test/all-skipped rejection, and source-fingerprint freshness checks. |
| `universal-agent-harness/scripts/sensor_runner.py` | Stack-aware read-only detector and `shell=False` command executor (`py_unittest`, `pytest`, `py_compile`, `ruff`, `mypy`, `npm`, `tsc`, etc.), `--detect` CLI, and 11-category failure classifier (including Windows PowerShell `CommandNotFoundException` detection). |
| `universal-agent-harness/scripts/acceptance_gate.py` | Deterministic gate producing `VERIFIED`, `CORRECTION_REQUIRED`, `BLOCKED`, `ESCALATED`, or `UNVERIFIED` with `humanReviewPending` separation, chronological receipt ordering, machine-verifiable `acceptanceCriteria` enforcement, and output-digest failure signatures. |
| `universal-agent-harness/scripts/memory_store.py` | User-local, project-isolated SQLite store (`WAL` + `FTS5` with parameterized `LIKE` fallback), canonical `resolve_project_identity` (including symlink/junction rejection and multi-root sorting), SHA-256 `content_digest` tampering/quarantine detection, deduplication, conflict/supersession handling, backup/restore, and sanitized export. |
| `universal-agent-harness/scripts/memory_admission.py` | Deterministic evidence gate and terminal learning extractor (`VERIFIED`, `BLOCKED`, `ESCALATED` vs zero learning on `CANCELLED`), secret/PII/injection rejection, path normalization, and size clamping. |
| `universal-agent-harness/scripts/memory_retrieval.py` | Selective, bounded lexical + path + evidence relevance ranker (`<= 5` records, `<= 2,000` UTF-8 bytes), TTL & missing-file staleness evaluator, and data-only prompt formatter. |
| `universal-agent-harness/scripts/memory_maintenance.py` | Local CLI for `inspect`, `list`, `show`, `mark`, `remove`, `clear`, `disable`, `enable`, `export`, `backup`, and `restore`. |
| `universal-agent-harness/scripts/hook_session_start.py` | Initializes missing `session.json` as inactive; preserves valid existing state on restart; warns with minimal `systemMessage` schema on error. |
| `universal-agent-harness/scripts/hook_pre_invocation.py` | Parses exact `/activate-harness` and `/stop-harness`, manages activation & unfinished-only task cancellation (`cancel_unfinished_task`), anchors per-turn deduplication via `transcriptPath`, separates context profiles, runs selective Phase 4 retrieval/user-approved directive admission when active, and injects `validation.md`/`memory.md` selectively. |
| `universal-agent-harness/scripts/hook_pre_tool.py` | Enforces fail-closed `deny` governance on guarded high-risk/sensitive/harness/out-of-workspace operations when active; passes routine operations via `{"decision": "allow"}`; never emits `ask`, `force_ask`, `auto_approve`, or `deny_unless_prior_grant`. |
| `universal-agent-harness/scripts/hook_post_tool.py` | When active, records file mutations (`modifiedFiles`, `currentTurnMutated`, updates `sourceFingerprint`, resets `repeatedFailureCount`), upgrades validation state for unclassified commands only when workspace fingerprint actually changed, infers validation commands from `run_command`, classifies PowerShell missing-tool errors as `BLOCKED`, parses `PostToolUse` `result`/`error`, and writes trusted `provenance="post_tool_use_hook"` receipts. |
| `universal-agent-harness/scripts/hook_stop.py` | Fast `{"decision": "allow"}` when inactive, non-mutated `readonly`/`ambiguous` turn without validation runs, provisional intent without observed obligations, cancelled, or runtime-limited; otherwise evaluates `acceptance_gate`, authorizes up to `3` `{"decision": "continue", "reason": ...}` cycles, and performs idempotent Phase 4 learning on non-cancelled terminal outcomes. |

## State & Isolation Model

- **Location**: `<artifactDirectoryPath>/harness/session.json` (plus `session.lock`).
- **Default**: Missing `session.json` is treated as `active: false`.
- **No Global/Project Flags**: Activation is strictly keyed to Antigravity's `conversationId` and `artifactDirectoryPath`.
- **Fail-Closed Corruption Handling**: Malformed JSON or mismatched `conversationId` raises `StateCorruptedError`; `PreToolUse` returns `deny` instead of silently bypassing governance.

## Fail-Closed Governance Model (Phase 1.6)

Live runtime diagnostics in the installed Antigravity desktop runtime established that:
- `PreToolUse` `decision: "ask"` executes tools without prompting.
- `PreToolUse` `decision: "force_ask"` stalls (~29–30s in diagnostic probes) and fails open without rendering an approval popup.
- `PreToolUse` `decision: "deny_unless_prior_grant"` is conditional denial rather than interactive approval, and no interactive UI approval path is available in this runtime.
- `PreToolUse` `decision: "deny"` hard-blocks reliably (~1s).

Accordingly, Phase 1 enforces **deterministic deny-by-default (`deny`)** for sensitive files, protected directories, destructive/irreversible/external-install commands, out-of-workspace writes, `BypassSandbox=true`, and error/corruption states while active, while preserving routine reversible in-workspace operations (`{"decision": "allow"}`). Native `Ask` / `Deny` / `Request Review` permission preservation remains **UNVERIFIED** and must be verified before any global installation.

## Subagent & Workflow Governance Limitation

Antigravity hook stdin provides `conversationId` and `artifactDirectoryPath` but omits `parentConversationId`, and querying internal Language Server APIs from sandboxed hook processes is blocked/unverified. Because child `conversationId` governance inheritance cannot be technically enforced in Phase 1, `PreToolUse` denies `invoke_subagent`, `define_subagent`, `run_workflow`, `swarm`, `send_message`, `post_message`, and `schedule` while the harness is active, and leaves them unrestricted when inactive.

## Context Carryover on Deactivation

Deactivating via `/stop-harness` immediately sets `active: false` so hooks stop injecting instructions and stop applying active-mode governance. A one-time deactivation `systemMessage` instructs the model to disregard earlier harness instructions from the conversation transcript; however, historical messages already in the model context window cannot be erased retroactively by a state flag.

## Guides Component (Phase 2)

Guides operate strictly when `active == true` and inject concise instructions once per `USER_INPUT` turn via `PreInvocation` selective profiles:
- `minimal` (`core.md` only, `1,787` bytes): bare `/activate-harness` confirmation without a trailing task.
- `triage` (`core.md` + `orchestrator.md`, `4,600` bytes): short read-only questions (`<= 160` chars, no engineering/skill/security terms).
- `full` (`core.md` + `orchestrator.md` + `skill-routing.md` + `validation.md`, `8,730` bytes): standard/complex engineering, debugging, design, ML/data, DB, security, or skill tasks.

Skill discovery reuses Antigravity's native `<skills>` catalog and precedence (`.agents/skills/` > `~/.agents/skills/` > `~/.gemini/config/skills/` > plugins/built-ins) with zero duplicate `SKILL.md` files and zero custom filesystem scanning. Live subagent testing confirmed that workspace `.agents/skills/` additions, modifications, and removals are reflected immediately on the next turn of an existing conversation and in fresh conversations without restart. External capability gaps use existing `find-skills` + `skill-security-audit` in read-only mode without installing packages/skills or bypassing Phase 1 governance. Prompt-based Guides directives remain non-deterministic guidance; `PreToolUse` and native OS sandboxing remain the technical enforcement boundaries.

## Validation, Receipts & Bounded Correction (Phase 3)

Live Antigravity hook probes (`ef736c4c-...`) verified two critical runtime behaviors that shaped Phase 3:
1. `PostToolUse` includes `"result"` (`str`, containing command exit status and output) and `"error"` alongside `"toolCall"`, allowing `hook_post_tool.py` to generate trusted `provenance="post_tool_use_hook"` verification receipts without re-running tools inside hooks.
2. `Stop` honors `{"decision": "continue", "reason": "..."}` by injecting a `SYSTEM_MESSAGE` within the same turn and incrementing `executionNum`, while leaving `continuationActive` as `false` even at `executionNum == 1`. Retry bounding therefore persists in `task_state.json` (`correctionAttempts <= maxCorrectionAttempts == 3`), never via `continuationActive`.

When an active task modifies files or requests validation (`requiresValidation == true`):
- Edits tracked by `PostToolUse` mark `dirtySinceLastReceipt = true` and update `currentSourceFingerprint`, automatically invalidating older receipts as `STALE`.
- On `Stop`, `hook_stop.py` calls `acceptance_gate.evaluate_acceptance`. Fresh passing receipts transition the task to `VERIFIED` and return `{"decision": "allow"}`. Missing, stale, zero-test, or retryable failing checks (`implementation_defect`, `regression`, `invalid_or_stale_receipt`) authorize up to `3` `{"decision": "continue", "reason": ...}` correction cycles (`Diagnose -> Fix -> Retest`).
- Repeated identical failure signatures (`repeatedFailureCount >= 2`) or budget exhaustion (`>= 3`) transition to `ESCALATED` (`{"decision": "allow"}`). Missing tools or governance denials transition to `BLOCKED` (`{"decision": "allow"}`) without futile loops or auto-installation.

## Persistent Project Memory (Phase 4)

See [docs/memory.md](memory.md) for full details on user-local SQLite storage (`%LOCALAPPDATA%\UniversalAgentHarness\memory\projects\<project-id>\`), canonical project identity validation, 7 fixed categories, evidence classes, admission safety gates, bounded retrieval (`<= 5` records, `<= 2,000` UTF-8 bytes), and the `memory_maintenance.py` CLI.

## System Evaluation & Optimization (Phase 5)

Phase 5 adds a workspace-local, portable standard-library evaluation framework under `dev/evals/` (`schema.py`, `metrics.py`, `scoring.py`, `reporting.py`, `runner.py`, and disjoint `dev`/`heldout` benchmark datasets) decoupled from Antigravity-specific evidence adaptation (`AntigravityTranscriptAdapter`), alongside [`docs/evaluation.md`](evaluation.md) and [`docs/phase-5-report.md`](phase-5-report.md). Phase 5 also refined component-scoped memory precision (`memory_retrieval.py`), mtime-cached policy loading (`memory_store.py`, `sensor_runner.py`, `receipts.py`), relative `extra_files` fingerprinting (`task_state.py`), early-escalation failure-pattern admission (`memory_admission.py`, `hook_stop.py`, `memory_policy.json`), and ambiguous/triage boundaries (`hook_pre_invocation.py`) without altering any Phase 1/2 protected governance files.
