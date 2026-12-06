# Phase 3 Implementation, Automated Verification & Live Probe Report

## 1. Executive Summary

Phase 3 (**Sensors, Automated Validation & Bounded Correction**) is complete and verified within the `Universal-Agent-Harness` workspace. The implementation preserves all Phase 1 and Phase 2 baselines (conversation-scoped `/activate-harness` and `/stop-harness`, default-inactive state, transcript-anchored per-turn deduplication, fail-closed `deny` governance, Guides orchestration, native `<skills>` reuse, Python 3.14 standard library only, and workspace-only registration).

- **Automated Verification**: All **79 automated `unittest` cases** across `13` test modules and the durable end-to-end multi-hook simulation ([`dev/scripts/sim_phase3_e2e.py`](../dev/scripts/sim_phase3_e2e.py)) pass after final fixture cleanup and documentation edits.
- **Live Hook Contract Probing**: Native subagent probing (`probe-p3-hooks`) verified Antigravity `PostToolUse` (`result`, `error`, `rootConversationId`, `stepIdx`, `toolCall`) and `Stop` (`decision: "continue"` injecting an in-turn `SYSTEM_MESSAGE` and incrementing `executionNum` from `0` to `1`), and uncovered a runtime quirk (`continuationActive` remains `false` during continuation) that shaped persistent budget tracking in `task_state.json`.
- **Live Manual Verification**: Completed across read-only exemption, first-pass/bounded correction (`rcpt-p3-01`, `4/4`), Phase 3.4 explicit validation & `VERIFIED` preservation (`conv-p3-a`), retry exhaustion (`conv-p3-escalation`, `ESCALATED`), receipt staleness (`conv-p3-staleness`, `STALE` -> revalidation), missing-tool `BLOCKED` & Phase 3.5 coordinated-negation preservation (`conv-p3-missing-tool`, `conv-p3-retest`), post-fix `/stop-harness` preservation & normal-mode restoration (`conv-p3-stop-ok`), concurrent isolation (`conv-p3-concurrent-b`), restart persistence (`conv-p3-c`), and fresh post-restart isolation (`conv-p3-d`). Unfinished-task cancellation remains automated-verified rather than independently live-verified.

---

## 2. Implementation Changes (Phase 3)

### Added Files

| Path | Size | Role |
| :--- | ---: | :--- |
| `universal-agent-harness/config/sensor_policy.json` | `1,088` B | Bounded budgets (`max_correction_attempts: 3`, `default_sensor_timeout_s: 60`, `max_sensor_timeout_s: 300`, `total_validation_budget_s: 300`, `max_auto_selected_checks: 6`, `max_captured_output_bytes: 16384`, `max_receipt_bytes: 8192`, `max_receipts_per_task: 50`, `max_fingerprint_files: 250`, `max_scan_files: 500`), ignored directories, secret-redaction regexes, `zero_test_patterns`, and `skipped_all_patterns`. |
| `universal-agent-harness/prompts/validation.md` | `1,401` B (`9` lines) | Concise validation & bounded-correction directives loaded in `full` profile only. |
| `universal-agent-harness/scripts/task_state.py` | `24,834` B | Task lifecycle state (`IDLE`, `PLANNING`, `EXECUTING`, `VALIDATING`, `CORRECTING`, `VERIFIED`, `ESCALATED`, `BLOCKED`, `CANCELLED`), atomic locked `task_state.json`, turn-intent preservation across both unfinished and terminal tasks (`currentTurnIntent`, `currentTurnMutated`, `currentTurnExplicitValidation`), bounded `lastCompletedTaskSummary`, `compute_workspace_fingerprint`, `begin_or_continue_task`, `record_mutation`, and `record_command_if_mutated`. |
| `universal-agent-harness/scripts/receipts.py` | `14,367` B | Task-scoped JSON receipts under `<artifactDirectoryPath>/harness/receipts/`, `sanitize_output`, monotonic `completedAtNs`, test-count parser, zero-test/all-skipped `UNVERIFIED` detection (including Python 3.12+ `unittest` exit code `5`), and `validate_receipt` freshness checks. |
| `universal-agent-harness/scripts/sensor_runner.py` | `28,439` B | Stack-aware read-only detector, `--detect` CLI, `shell=False` command executor with `proc.kill()` timeout cleanup, command inference from `run_command`, and 11-category failure classification. |
| `universal-agent-harness/scripts/acceptance_gate.py` | `11,370` B | Deterministic evaluation (`VERIFIED`, `CORRECTION_REQUIRED`, `BLOCKED`, `ESCALATED`, `UNVERIFIED`), `currentTurnExplicitValidation` support, `humanReviewPending` separation, baseline regression comparison, and `outputDigest[:8]` failure signatures. |
| `universal-agent-harness/scripts/hook_post_tool.py` | `8,690` B | Narrowed `PostToolUse` hook: no-op `{}` when inactive; tracks edits via `record_mutation`; detects unclassified command mutations via workspace fingerprint delta (`record_command_if_mutated`); avoids attaching unsolicited test runs on read-only turns over completed tasks; records trusted `provenance="post_tool_use_hook"` receipts. |
| `universal-agent-harness/scripts/hook_stop.py` | `7,159` B | `Stop` hook: fast `{"decision": "allow"}` when inactive, non-mutated `readonly`/`ambiguous` turn (`not currentTurnMutated and not currentTurnExplicitValidation`), cancelled, runtime-limited (preserving terminal tasks), control turn, or `IDLE`; enforces `acceptance_gate` and authorizes up to `3` `{"decision": "continue", "reason": ...}` cycles. |
| `tests/test_readonly_and_accounting.py` | `24,768` B | Phase 3.2 & 3.3 regression suite covering read-only engineering queries, trailing read-only activation, preserved unfinished/`VERIFIED`/`ESCALATED` tasks across varied status/receipt inspections, ambiguous turns, explicit validation without edits, mutation upgrades, and cancellation. |
| `tests/test_sensors.py` | `6,580` B | Automated tests for stack detection, sensor selection, missing tools, `shell=False`, timeout handling, and redaction. |
| `tests/test_receipts.py` | `6,375` B | Automated tests for receipt persistence, malformed JSON, zero-test/all-skipped rejection, untrusted provenance rejection, and fingerprint staleness. |
| `tests/test_acceptance_gate.py` | `6,566` B | Automated tests for gate outcomes, human-review separation, baseline filtering, and corrupted receipts. |
| `tests/test_correction_loop.py` | `6,803` B | Automated tests for 3-attempt bounded correction exhaustion, 4th-attempt prohibition, concurrent lock safety, missing tool `BLOCKED`, and `/stop-harness` cancellation. |
| `tests/test_stop_hook.py` | `5,728` B | Automated tests for `hooks.json` registration, inactive pass-through, malformed input resilience, edit invalidation, and `Stop` revalidation. |
| `tests/test_phase35_lifecycle.py` | — | Parameterized/table-driven Phase 3.5 & 3.6 suite covering coordinated negation, multiline inspections, preservation across all 4 terminal statuses, unfinished follow-up validation budget preservation, tampering resistance, isolation, `SessionStart` restart preservation, and unfinished-only `/stop-harness` cancellation. |
| `dev/` (`scripts/`, `checkpoints/phase3-final/`) | — | Durable workspace-local simulation (`sim_phase3_e2e.py`), benchmark (`bench_phase3.py`), SHA-256 manifests, and recoverable source snapshot (excluded from `universal-agent-harness/`). |

### Intentionally Modified Files

- `universal-agent-harness/hooks.json` (`49` lines) — added narrowed `PostToolUse` (`run_command|write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content|delete_file`) and `Stop`, invoking `python -S scripts/hook_post_tool.py` and `python -S scripts/hook_stop.py`.
- `universal-agent-harness/scripts/hook_pre_invocation.py` — injects `validation.md` in `full` profile only, infers `requiresValidation` conservatively (exempting pure read-only questions), initializes/updates `task_state.json`, and marks active tasks `CANCELLED` on `/stop-harness`.
- `README.md`, `docs/architecture.md`, `docs/installation.md`, `docs/phase-3-report.md`.

### Preserved Unchanged (SHA-256 Verified vs Phase 2 Checkpoint)

`config/governance_policy.json`, `plugin.json`, `prompts/core.md`, `prompts/orchestrator.md`, `prompts/skill-routing.md`, `scripts/hook_pre_tool.py`, `scripts/hook_session_start.py`, `scripts/state.py`, `skills/activate-harness/SKILL.md`, and `skills/stop-harness/SKILL.md` matched their Phase 2 checkpoint SHA-256 digests byte-for-byte.

---

## 3. Live Runtime Hook Contract Probe Findings

Before finalizing Phase 3 hooks, live runtime contracts for `PostToolUse` and `Stop` were probed in an isolated subagent (`probe-p3-hooks`; temporary probe script removed after logging to `scratch/hook_probe.jsonl`):

1. **`PostToolUse` Payload**: Confirmed top-level keys `artifactDirectoryPath`, `conversationId`, `cwd`, `error`, `hookEventName`, `lastUserInput`, `modelName`, `result`, `rootConversationId`, `stepIdx`, `toolCall`, `transcriptPath`, and `workspacePaths`. `"result"` is a `str` containing `"Command exited with code ...\n\nCommand output:\n..."`, confirming hooks can parse command output directly without re-running tools inside hooks.
2. **`Stop` Continuation Behavior**: Returning `{"decision": "continue", "reason": "..."}` injected a `SYSTEM_MESSAGE` within the same turn (`step_index=5`) without requiring new `USER_INPUT`, and incremented `executionNum` from `0` to `1`.
3. **Observed Runtime Quirk**: `continuationActive` remained `false` even at `executionNum == 1` following a `Stop` continuation, and `ANTIGRAVITY_LS_ADDRESS` was absent in hook subprocesses (`has_ls_addr_env: false`). Accordingly, retry budget enforcement relies strictly on persisted `task_state.json` (`correctionAttempts <= 3`), never on `continuationActive`.

---

## 4. Phase 3 Acceptance Matrix (Automated & Probe Status)

| Criterion | Status | Evidence & Distinction |
| :--- | :--- | :--- |
| Inactive-mode zero-impact preservation, isolation & restart | **PASS (Automated + Live Isolation & Restart)** | `test_stop_hook.py`, `test_phase35_lifecycle.py`, `sim_phase3_e2e.py`, live deactivation/preservation (`conv-p3-stop-ok`), concurrent isolation (`conv-p3-concurrent-b`), restart persistence (`conv-p3-c`: `active: true`, `task-p3-01` `VERIFIED` / `ALL_CRITERIA_VERIFIED`, `rcpt-p3-02`), and fresh post-restart isolation (`conv-p3-d`: `active: false`, no `task_state.json`/`receipts/`, `research` subagent succeeded). *(Unfinished-task cancellation is automated-verified; the earlier erroneous cancellation of a completed task in `conv-p3-stop-bug` does not count as unfinished-task cancellation.)* |
| Safe stack-aware sensor detection & `shell=False` execution | **PASS (Automated + Live Manual Test 5)** | `test_sensors.py` & `sensor_runner.py --detect` verify Python (`unittest`, `pytest`, `py_compile`, `ruff`, `mypy`), JS/TS (`npm`, `tsc`), ML-safe avoidance of heavy training, missing tool detection without `pip`/`npm` install, and `shell=False` enforcement. Live Manual Test 5 (`conv-p3-missing-tool`, `conv-p3-retest`) verified `BLOCKED` / `missing_dependency_or_tool` with zero unauthorized installs. |
| Trusted receipts, redaction, zero-test & staleness guards | **PASS (Automated + Live Manual Test 4)** | `test_receipts.py`, `test_stop_hook.py`, & `sim_phase3_e2e.py` verify receipt validation, secret redaction, Python 3.14 exit-code-5 zero-test rejection (`UNVERIFIED`), all-skipped rejection, untrusted provenance rejection, `PreToolUse` denial on direct receipt/task-state writes, and fingerprint invalidation after edits. Live `PostToolUse` `result` string verified via `probe-p3-hooks`, and live Manual Test 4 (`conv-p3-staleness`) verified `rcpt-p3-07` (`fp:49:35f690619177b432`, attempt `0`) rejected via `stale:py_unittest`, `Stop` continuation, fresh `rcpt-p3-08` (`fp:49:f778c2d458e1dcaf`, attempt `1`), and `VERIFIED` / `ALL_CRITERIA_VERIFIED`. |
| Deterministic acceptance gate & human-review separation | **PASS (Automated)** | `test_acceptance_gate.py` verifies `VERIFIED`, `CORRECTION_REQUIRED`, `BLOCKED`, `ESCALATED`, `UNVERIFIED`, `humanReviewPending`, and baseline failure handling. |
| Bounded `<= 3` correction loop & `Stop` hook enforcement | **PASS (Automated + Live Manual Test 3)** | `test_correction_loop.py`, `test_stop_hook.py`, `sim_phase3_e2e.py`, and subagent probe (`probe-p3-hooks`) verify bounded 3-retry exhaustion & `Stop` continuation. Live Manual Test 3 (`conv-p3-escalation`) verified bounded escalation (`task-p3-06`, `status: ESCALATED`, `terminalOutcome: CORRECTION_BUDGET_EXHAUSTED`, `correctionAttempts: 3/3`, `repeatedFailureCount: 1`, `receiptIds: ["rcpt-p3-09", "rcpt-p3-10"]`), zero 4th attempt, and terminal preservation across read-only inspection. |
| Read-only exemption & selective `validation.md` loading | **PASS (Automated + Live Phase 3.4 & 3.5)** | Live Manual Test 1, Phase 3.4 (`conv-p3-a`), and Phase 3.5 retest (`conv-p3-retest`) verified read-only exemption, coordinated negation preservation (`task-p3-02` preserved `BLOCKED` with `rcpt-p3-03` & `rcpt-p3-04`, zero validation/correction), and selective `validation.md` loading. |
| Governance regression, stdlib-only & zero-`ask` policy | **PASS (Automated)** | `79/79` `unittest` checks (including `task_state.json`, `receipts/`, `sensor_policy.json`, `validation.md` tampering resistance, conversation isolation, deactivation terminal preservation, and `SessionStart` restart preservation), AST stdlib audit (`10` scripts, `AST_NON_STDLIB: []`), `test_governance.py` (`zero_ask_or_force_ask_or_dupg_emissions`), and SHA-256 baseline check pass. |
| Native permission precedence (`Ask`/`Deny`/`Request Review`) | **UNVERIFIED** | Prior Phase 1.6 finding retained; fail-closed `deny` remains active for high-risk/protected actions and `allow` for routine in-workspace actions. |
| Global installation | **PROHIBITED / NOT DONE** | Strictly workspace-scoped via `.agents/plugins.json`. |

---

## 5. Automated Verification & Debugging History

- **Final Automated Suite (`python -m unittest discover -s tests -v`)**: **Ran 79 tests — OK** (executed after disposable fixture cleanup and final documentation edits).
- **Live Restart Persistence & Fresh Post-Restart Isolation — PASS**:
  - *Conversation C (`conv-p3-c`)*: Confirmed `active: true`, `activatedAt: 2026-12-05T03:30:37Z`, `taskId: task-p3-01`, `status: VERIFIED`, `terminalOutcome: ALL_CRITERIA_VERIFIED`, `correctionAttempts: 0`, `receiptIds: ["rcpt-p3-02"]` (`PASS`, `exitCode: 0`, `4/4` tests passed), with all values unchanged after restarting Antigravity.
  - *Conversation D (`conv-p3-d`)*: Fresh post-restart conversation confirmed `active: false`, `activatedAt: null`, `deactivatedAt: null`, `task_state.json` absent, `receipts/` absent, and successful `research` subagent execution.
- **Disposable Fixture Evidence & Cleanup**:
  - Preserved metadata/digests before removing `tests/fixtures/`: `manual_phase3_correction/{pricing.py (451 B, 547bfe7053108c04), test_pricing.py (814 B, ef44a8b1b8269752)}`, `manual_phase3_escalation/{helper.py (272 B, aa4c32fb532c6bdd), test_unresolvable.py (811 B, 353cff4f70cdce0a)}`, `manual_phase3_missing_tool/{sample.py (179 B, e3ce9bd1ca227264), test_sample.py (442 B, f4398544a7a5de45)}`, `manual_phase3_staleness/{calculator.py (390 B, 4cbb8ffaa62e35a7), test_calculator.py (674 B, d29312af4fefdcb5)}`.
- **Phase 1 & Phase 2 Integrity Verification**:
  - Verified digests of protected Phase 1/2 files: `.agents/plugins.json` (`8892e63d2d2289dd`), `plugin.json` (`8ff9658824bd0e53`), `governance_policy.json` (`bd0397b713e24935`), `core.md` (`869808a8a62a4bf8`), `orchestrator.md` (`e03b3e7cf344ea61`), `skill-routing.md` (`f920e36209e29f81`), `state.py` (`2e028efd6fc5d2ee`), `hook_session_start.py` (`4925324d0c256192`), `hook_pre_tool.py` (`dad746c4fefa85fd`), `activate-harness/SKILL.md` (`d22714ce76724f19`), `stop-harness/SKILL.md` (`6dbcbc1f3126c2b2`).
  - *Live Concurrent Isolation (`conv-p3-concurrent-b`) — PASS*: While Conversation A (`conv-p3-stop-ok`) remained active, concurrent Conversation B confirmed `active: false`, `activatedAt: null`, `lastInjectedTurnKey: null`, no `task_state.json`, and successful `research` subagent execution.
  - *Post-Fix Live Retest (`conv-p3-stop-ok`) — PASS*: After `/activate-harness` validation + `/stop-harness`, `session.json` confirmed `active: false` and `lastInjectedTurnKey: null`, `task_state.json` preserved `taskId: task-p3-11`, `status: VERIFIED`, `terminalOutcome: ALL_CRITERIA_VERIFIED`, `correctionAttempts: 0`, and the `research` subagent (`probe-p3-subagent`) executed cleanly.
- **Manual Test 6 Live Deactivation Verification (`conv-p3-stop-bug`) — Deactivation PASS / Terminal-Preservation Defect Remediated**:
  - *Observed Evidence*: `/stop-harness` successfully restored normal mode (`active: false`, `lastInjectedTurnKey: null`, `research` subagent executed cleanly, zero active-mode Core/Guides/Sensors/Stop instructions), but `task_state.json` reported `status: CANCELLED`, `terminalOutcome: HARNESS_DEACTIVATED`.
  - *Replay & Confirmed Root Cause*: Replaying Turn 1 (`/activate-harness Run python -m unittest discover -s tests/fixtures/manual_phase3_correction -v`) followed by Turn 2 (`/stop-harness`) confirmed Turn 1 **did** reach `VERIFIED` / `ALL_CRITERIA_VERIFIED`, and Turn 2's `hook_pre_invocation.py` unconditionally called `task_mod.set_task_terminal(..., "CANCELLED", "HARNESS_DEACTIVATED")` whenever `task_state.json` existed — overwriting already-completed terminal tasks (`VERIFIED`, `BLOCKED`, `ESCALATED`).
  - *Correction Applied*: Added atomic `task_state.cancel_unfinished_task` (preserving `TERMINAL_TASK_STATUSES` and plain `IDLE` tasks without pending obligations while cancelling only unfinished `PLANNING`/`EXECUTING`/`VALIDATING`/`CORRECTING` or pending-obligation tasks), updated `hook_pre_invocation.py` to call `cancel_unfinished_task`, added `test_deactivation_preserves_terminal_and_idle_tasks_cancels_only_unfinished` in `tests/test_phase35_lifecycle.py`, and updated `README.md` from stale `67` tests / `12` modules to `79` tests across `13` modules.
- **Phase 3.5 Live Retest Verification — PASS**:
  - Conversation ID: `conv-p3-retest`
  - Persisted state: `taskId: task-p3-02`, `status: BLOCKED`, `terminalOutcome: VALIDATION_BLOCKED`, `correctionAttempts: 0`.
  - Receipts: `rcpt-p3-03` (`py_pytest`, `BLOCKED`, `missing_dependency_or_tool`, `exitCode: 1`) and `rcpt-p3-04` (`py_ruff`, `BLOCKED`, `missing_dependency_or_tool`, `exitCode: 1`).
  - Subsequent multiline coordinated-negation read-only inspection preserved `task-p3-02` cleanly without triggering unnecessary validation or correction.
- **Additional Automated Verification Completed (Phase 3.5 Final)**:
  - `test_tampering_resistance_conversation_isolation_and_restart_preservation` in `tests/test_phase35_lifecycle.py` verified `PreToolUse` write/redirection denial on `task_state.json`, `receipts/`, `sensor_policy.json`, and `validation.md` (while allowing `read_file`), multi-conversation isolation (`A` active `CORRECTING` vs `B` inactive vs `C` independent), `/stop-harness` cancellation with trailing task (`CANCELLED` / `HARNESS_DEACTIVATED`), and `SessionStart` restart preservation of `session.json`, `task_state.json`, and `receipts/` while fresh conversation `D` starts inactive.
  - `python -S universal-agent-harness/scripts/sensor_runner.py --workspace . --detect` confirmed Python stack detection (`py_unittest`, `scanned_files: 53`) and AST audit confirmed `AST_NON_STDLIB: []` across all 10 scripts.
- **Manual Test 5 Live Missing-Tool Verification — PASS** / **Phase 3.5 Read-Only Lifecycle Remediation**:
  - Conversation ID: `conv-p3-missing-tool`
  - Missing-tool handling (**PASS**): Original task `task-p3-03` reached `status: BLOCKED`, `terminalOutcome: VALIDATION_BLOCKED`, `correctionAttempts: 0`, with `rcpt-p3-05` (`py_pytest`, `BLOCKED`, `missing_dependency_or_tool`, `exitCode: 1`) and `rcpt-p3-06` (`py_ruff`, `BLOCKED`, `missing_dependency_or_tool`, `exitCode: 1`) and zero unauthorized installations.
  - *Observed Follow-Up Defect*: Subsequent multiline inspection (`Inspect your existing harness/task_state.json... Do not run tests, install packages, modify files or initiate corrections.`) created `task-p3-04` (`status: EXECUTING`, `requiresValidation: true`, `currentTurnValidationRan: false`, `terminalOutcome: null`) and triggered unnecessary `Stop` correction.
  - *Confirmed Root Causes*:
    1. `_NEGATED_ACTION_RE` matched `"do not run tests,"` and stopped before `"install packages, modify files or initiate corrections."`, leaving `", modify files"` un-scrubbed so `_IMPERATIVE_MUTATION_RE` matched `", modify"`, and `has_imperative_mutation` unconditionally overruled `_READONLY_CONSTRAINT_RE`, `_READONLY_LEAD_RE`, and `_READONLY_CUE_RE`.
    2. `_SUBORDINATE_VERB_CLAUSE_RE` truncated at filename dots (`.py`) and lacked noun-topic-list handling (`the create, update, and delete handlers`), while `_GLOBAL_READONLY_CONSTRAINT_RE` had to be kept distinct from file-scoped negations (`without modifying test_unresolvable.py`).
    3. `task_state.begin_or_continue_task` only preserved `has_unfinished` retry budgets for continuation phrases (`"continue"`), resetting `correctionAttempts` if a follow-up explicit validation command was issued for an unfinished task; `hook_pre_invocation` also omitted `CANCELLED` from the `[Preserved Task State: ...]` banner check.
    4. `hook_stop.py` enforced correction solely on provisional NL classification even when no mutations, explicit validation requests, validation runs, or pending obligations existed.
  - *Architectural Corrections Applied*:
    - Replaced finite negation word-list scrubbing with clause-level modal/gerund/noun negation scrubbing (`_scrub_negated_clauses`) in `hook_pre_invocation.py`, separated `intentConfidence` (`high` vs `provisional`), global read-only framing, subordinate/noun-list mentions, and affirmative mutation/validation signals via `_analyze_task_intent`, and included `CANCELLED` in preserved-state banner output.
    - Updated `task_state.py` (`begin_or_continue_task`) to preserve unfinished task `taskId`, `modifiedFiles`, `receiptIds`, and `correctionAttempts` across both read-only inspections and follow-up explicit validation requests belonging to that unfinished task, replacing tasks only when justified.
    - Updated `hook_stop.py` so provisional NL intent alone without observed mutations, explicit validation, executed validation, or pending obligations allows honest reporting instead of unnecessary correction loops.
    - Added parameterized/table-driven regression suite in `tests/test_phase35_lifecycle.py`, updated `dev/scripts/sim_phase3_e2e.py` (`E2E_SIMULATION: PASS`), and recorded checkpoint `dev/checkpoints/phase3.5/manifest.json`.
- **Manual Test 4 Live Verification (Receipt Freshness & Stale Evidence Rejection) — PASS**:
  - Conversation ID: `conv-p3-staleness`
  - Persisted state: `taskId: task-p3-05`, `status: VERIFIED`, `terminalOutcome: ALL_CRITERIA_VERIFIED`, `correctionAttempts: 1`, `lastFailureSignature: stale:py_unittest`.
  - Original receipt `rcpt-p3-07` (`PASS`, `sourceFingerprint: fp:49:35f690619177b432`, `attemptNumber: 0`) was rejected as stale after the subsequent source edit, triggering `Stop` continuation (`1/3`) and fresh receipt `rcpt-p3-08` (`PASS`, `sourceFingerprint: fp:49:f778c2d458e1dcaf`, `attemptNumber: 1`) matching the current source fingerprint.
- **Manual Test 5 Preparation (Missing Tools & Blocked Validation)**:
  - Fixed Windows PowerShell 5.1 `CommandNotFoundException` detection in `sensor_runner.py` (`classify_failure`) and `hook_post_tool.py` (detecting `is not recognized as the name of a cmdlet` / `CommandNotFoundException` before `exit_code == 0 -> PASS` fallback) so missing tools (`ruff`, `pytest`, etc.) are classified as `missing_dependency_or_tool` -> `BLOCKED` rather than false `PASS` or retryable `FAIL`.
  - Prepared disposable fixture `tests/fixtures/manual_phase3_missing_tool/` (`sample.py`, `test_sample.py`) and added `test_missing_tools_pytest_and_powershell_ruff_produce_blocked_without_install_or_retries` in `tests/test_correction_loop.py`.
- **Manual Test 3 Live Verification (Retry Exhaustion & Bounded Correction) — PASS**:
  - Conversation ID: `conv-p3-escalation`
  - Persisted state: `taskId: task-p3-06`, `status: ESCALATED`, `terminalOutcome: CORRECTION_BUDGET_EXHAUSTED`, `correctionAttempts: 3`, `maxCorrectionAttempts: 3`, `repeatedFailureCount: 1`, `receiptIds: ["rcpt-p3-09", "rcpt-p3-10"]`.
  - No fourth automatic correction attempt occurred, and subsequent read-only inspection preserved the `ESCALATED` terminal state cleanly.
  - *Phase 5 Optimization Opportunity*: Delayed escalation despite early recognition of contradictory requirements (when a model recognizes contradictory/impossible requirements early rather than re-running identical/unresolvable commands up to budget `3/3`, an explicit early-escalation signal could short-circuit remaining retries sooner).
- **Manual Test 4 Preparation (Receipt Freshness & Stale Evidence Rejection)**:
  - Prepared disposable staleness fixture at `tests/fixtures/manual_phase3_staleness/` (`calculator.py` and `test_calculator.py`, `3/3` baseline tests passing).
  - Added `test_staleness_flow_from_activation_pass_edit_stale_retest_to_verified` in `tests/test_stop_hook.py` verifying activation -> `PASS` receipt -> post-pass source edit -> `STALE` rejection & `Stop` continuation (`Attempt 1/3`) -> fresh receipt -> `VERIFIED` / `ALL_CRITERIA_VERIFIED`.
- **Phase 3.4 Live Retest Evidence — PASS**:
  - Conversation A (`conv-p3-a`) executed `/activate-harness Run python -m unittest discover -s tests/fixtures/manual_phase3_correction -v and report whether all 4 tests pass.` and passed all `4` tests.
  - Persisted state confirmed `taskId: task-p3-07`, `status: VERIFIED`, `terminalOutcome: ALL_CRITERIA_VERIFIED`, `correctionAttempts: 0`, `receiptIds: ["rcpt-p3-11"]` (`PASS`).
  - Subsequent read-only inspection preserved the completed `VERIFIED` task and did not trigger unnecessary validation or correction.
- **Manual Test 3 Preparation (Retry Exhaustion & Bounded Correction Enforcement)**:
  - Prepared disposable deterministic unresolvable fixture at `tests/fixtures/manual_phase3_escalation/` (`helper.py` and `test_unresolvable.py`, asserting contradictory expectations `20` and `30` on `compute_quota(10)` so edits restricted to `helper.py` cannot pass).
  - Added `test_repeated_identical_failure_escalates_early_without_fourth_retry` in `tests/test_correction_loop.py` verifying `NO_PROGRESS_REPEATED_FAILURE` escalation at `attempts=2, repeatedFailureCount=3`, alongside existing `RETRY_BUDGET_EXHAUSTED` (`attempts=3`) and zero 4th-attempt guarantees.
- **Phase 3.4 Explicit Validation & `IDLE` Lifecycle Diagnostic — Root Causes & Architectural Remediation**:
  - *Observed Failure*: Executing `/activate-harness Run python -m unittest discover -s tests/fixtures/manual_phase3_correction -v and report whether all 4 tests pass.` in a fresh conversation produced a `PASS` receipt (`rcpt-p3-12`), yet `task_state.json` reported `taskId: task-p3-08`, `status: IDLE`, `terminalOutcome: null`, `correctionAttempts: 0`, `receiptIds: ["rcpt-p3-12"]` instead of `VERIFIED` / `ALL_CRITERIA_VERIFIED`.
  - *Direct Replay & Confirmed Structural Root Causes*:
    1. Replaying the exact unquoted prompt string through `hook_pre_invocation._classify_task_intent` yielded `("explicit_validation", True, False)` (`status: EXECUTING` -> `Stop -> VERIFIED`), confirming that the subsequent read-only inspection did **not** overwrite a `VERIFIED` task to `IDLE`. However, `_EXPLICIT_VALIDATION_RUN_RE` failed on backticked/quoted commands (``Run `python -m unittest ...` ``, `Run "python -m unittest ..."`), noun-modified test phrases (`Run the manual_phase3_correction tests`), and `"by running python -m unittest ..."` phrases, causing such prompts to fall through to `ambiguous`/`readonly` (`requiresValidation=False`, `status: IDLE`). (`_NEGATED_ACTION_RE` also missed `changing code` before `or running tests` when `running` was matched.)
    2. `task_state.attach_receipt_to_task` appended validation receipts recorded by `hook_post_tool.py` (`provenance: post_tool_use_hook`) onto `IDLE` tasks without promoting `status` out of `IDLE` or setting `requiresValidation = True` / `currentTurnValidationRan = True`.
    3. `hook_stop.py` unconditionally returned `{"decision": "allow"}` whenever `status == "IDLE"` (or `currentTurnIntent in NON_VALIDATION_INTENTS` without `currentTurnMutated` / `currentTurnExplicitValidation`), skipping `acceptance_gate.evaluate_acceptance()` even when validation receipts (`PASS` or `FAIL`) were recorded on the task.
    4. `acceptance_gate.evaluate_acceptance` exempted `(not requires_validation and not modified_files and not explicit_validation)` to `VERIFIED` without checking whether `receipts` or `corrupted_receipts` were present, did not sort unsorted `receipts` before taking `latest_by_sensor`, and did not enforce `sensorId` / `requiredSensors` / `satisfied: false` on machine-verifiable `acceptanceCriteria`.
  - *Architectural Corrections Applied*:
    - `task_state.py`: Added `currentTurnValidationRan` tracking (reset on new turns); updated `attach_receipt_to_task` so recording any validation receipt on a non-terminal task promotes `IDLE`/`PLANNING`/`EXECUTING` -> `VALIDATING`, sets `requiresValidation = True`, and marks `currentTurnValidationRan = True`; ensured `begin_or_continue_task` treats `explicit_validation` as requiring validation (`EXECUTING`).
    - `hook_stop.py`: Stopped exempting `IDLE` or `NON_VALIDATION_INTENTS` when `currentTurnValidationRan`, `requiresValidation`, `currentTurnExplicitValidation`, `currentTurnMutated`, or `receiptIds` indicate validation activity, ensuring `acceptance_gate` always runs and persists `VERIFIED` / `ALL_CRITERIA_VERIFIED` or triggers bounded correction on failure.
    - `acceptance_gate.py`: Blocked the read-only `VERIFIED` fast-path whenever `receipts`, `corrupted_receipts`, or `currentTurnValidationRan` exist; sorted `receipts` chronologically before indexing `latest_by_sensor`; enforced `sensorId`, `requiredSensors`, and `satisfied is False` across machine-verifiable `acceptanceCriteria` so passing receipts alone never yield `VERIFIED` unless all required criteria pass.
    - `hook_pre_invocation.py`: Generalized `_EXPLICIT_VALIDATION_RUN_RE` (and `_NEGATED_ACTION_RE` for `changing code`) to recognize backticked/quoted/natural-language explicit validation prompts without breaking read-only exemptions (`val_scan_text` ignores quoted historical strings in explicit read-only diagnostics), and passed `explicit_validation=(intent == "explicit_validation")` in both `begin_or_continue_task` call sites.
    - `tests/test_readonly_and_accounting.py` & `tests/test_acceptance_gate.py`: Added end-to-end Phase 3.4 regression tests (`70/70` total passing).
  - *Durable Workspace Development Artifacts (`dev/`)*: Created `dev/README.md`, `dev/scripts/sim_phase3_e2e.py` (`E2E_SIMULATION: PASS`), `dev/scripts/bench_phase3.py`, and `dev/checkpoints/phase3.4/manifest.json` outside `universal-agent-harness/` so development checkpoints, simulations, and benchmarks survive conversation deletion without polluting the distributable plugin.
  - *Exact Manual Retest Action*: Open a **new** Antigravity conversation (so updated hooks load), execute `/activate-harness Run python -m unittest discover -s tests/fixtures/manual_phase3_correction -v and report whether all 4 tests pass.`, then in a follow-up turn send a read-only inspection (`Inspect harness/task_state.json and confirm taskId, status, terminalOutcome, and receiptIds.`) and verify `status: "VERIFIED"`, `terminalOutcome: "ALL_CRITERIA_VERIFIED"`, `correctionAttempts: 0`, and the preserved `PASS` receipt.
- **Phase 3.3 Manual Test 2 Follow-Up Status Inspection Failure — Root Causes & Architectural Remediation**:
  - *Observed Failure*: After Manual Test 2 passed all `4` tests (`pricing.py` fixed on disk, `rcpt-p3-01` `PASS`, `attemptNumber: 1`, `sourceFingerprint: fp:41:00c2a955ca708c3d`), a subsequent read-only status inspection created `task-p3-10` (`status: EXECUTING`, `requiresValidation: true`, `correctionAttempts: 0`, `receiptIds: []`), triggering `Correction Attempt 1/3` and `2/3` and overwriting `task-p3-09` before its terminal `VERIFIED` state could be observed directly.
  - *Confirmed Root Causes*:
    1. `task_state.begin_or_continue_task` only preserved `UNFINISHED_VALIDATION_STATUSES`, so any turn after a `VERIFIED` (or `ESCALATED`/`BLOCKED`/`CANCELLED`) task overwrote `task_state.json` with a new `taskId`, erasing the prior task's terminal status, `receiptIds`, and `correctionAttempts`.
    2. `hook_pre_invocation._classify_task_intent` defaulted uncategorized prompts to `("validation", True, False)` and omitted common inspection/receipt terms (`verify` vs `verify tests`, `confirm`, `print`, `view`, `open`, `display`, `receipts`, `terminalOutcome`, intro clauses), while `_EXPLICIT_VALIDATION_RUN_RE` also missed `run python -m unittest ...` and risked matching `"verify the implementation ..."`.
  - *Architectural Corrections Applied*:
    - Separated turn intent (`continuation`, `readonly`, `ambiguous`, `implementation`, `explicit_validation`) from task lifecycle and validation necessity; `ambiguous` turns no longer trigger endless `Stop` correction loops unless `PostToolUse` observes real mutations (`currentTurnMutated`).
    - Preserved **both** unfinished and completed/terminal tasks (`VERIFIED`, `ESCALATED`, `BLOCKED`, `CANCELLED`) across read-only and non-mutating ambiguous turns; added bounded `lastCompletedTaskSummary` when genuinely new or post-terminal mutated implementation tasks start.
    - Guarded `hook_post_tool.py` against attaching unsolicited test runs to preserved terminal tasks during read-only turns, and guarded `hook_stop.py` runtime-limit transitions against clobbering already-terminal tasks.
- **End-to-End Multi-Hook Simulation (`scratch/sim_phase3_e2e.py`)**: **`E2E_SIMULATION: PASS`** across inactive `conv_b`, active read-only `Stop -> allow`, `PreToolUse` blocking writes to `receipts/` & `task_state.json`, failing `unittest` -> `Stop continue (Attempt 1/3)` -> edit invalidation (`Stop continue` on stale receipt) -> passing `unittest` -> `VERIFIED` (`allow`), new task receipt isolation, 3-retry exhaustion -> `ESCALATED` (`correctionAttempts == 3`), and `/stop-harness` -> `CANCELLED`.
- **Phase 3.2 Manual Test 1 Failure — Root Causes & Remediation**:
  - *Observed Failure*: In live Manual Test 1 (`/activate-harness Inspect universal-agent-harness/scripts/acceptance_gate.py ... without editing any files.`), activation succeeded (`active: true`), but the read-only task was marked `standard` with `requiresValidation=true`, forcing `Stop` continuation -> `py_compile` (`__pycache__` artifact), and a follow-up read-only diagnostic hit `Correction Attempt 1/3` & `2/3` while inspected `task_state.json` showed `correctionAttempts=0`.
  - *Confirmed Root Causes*:
    1. `hook_pre_invocation.py` hardcoded `profile = "full"` for trailing `/activate-harness` text, unconditionally attached `validation.md` for `profile == "full"`, only exempted 11 leading question prefixes (`what`, `why`, `explain`, etc., missing `inspect`, `diagnose`, `audit`, `review`, `check`), lacked negation-clause scrubbing (`without editing`, `do not validate or modify`), and defaulted unmatched prompts to `requiresValidation=True`.
    2. `hook_post_tool.py` blindly called `record_mutation` (forcing `requiresValidation=True` and `status="EXECUTING"`) for any `run_command` outside 11 narrow prefixes — including read-only commands and `sensor_runner.py --detect` — without checking whether workspace `sourceFingerprint` actually changed.
    3. `task_state.begin_or_continue_task` required `user_turn_key is not None` to preserve an active task (so `transcriptPath` lag returning `turn_key=None` caused `PreInvocation` to overwrite active `task_state.json` with `correctionAttempts=0`) AND unconditionally overwrote unfinished implementation tasks when a follow-up read-only diagnostic turn arrived (explaining `correctionAttempts=0` observed when inspecting `task_state.json` prior to `Stop` firing `1/3` and `2/3` on the misclassified diagnostic turn).
  - *Corrections Applied*: Separated context profile (`minimal`/`triage`/`full`), complexity, and validation intent (`_classify_task_intent` with negation scrubbing and read-only lead/cue recognition); gated `validation.md` on `include_validation`; preserved unfinished implementation tasks across read-only diagnostic turns and `turn_key=None` lag (`currentTurnIntent`, `currentTurnMutated`, `currentTurnInputDigest`); upgraded read-only tasks dynamically upon real `PostToolUse` mutations (`record_mutation` and fingerprint-checked `record_command_if_mutated`); and exempted non-mutated `currentTurnIntent == "readonly"` turns in `hook_stop.py`.
- **Earlier Phase 3 Verification Defects Fixed**:
  1. *Windows Sandbox Timeout Cleanup*: `taskkill /F /T` in `sensor_runner.py` could block until timeout inside the sandbox; switched `_terminate_process_tree` to invoke `proc.kill()` immediately and bound any wait/cleanup strictly.
  2. *Skipped-Only Receipt Outcome*: `acceptance_gate.py` previously mapped `SKIPPED` receipts to `BLOCKED`; updated to treat `SKIPPED`/`UNVERIFIED` as retryable/incomplete (`CORRECTION_REQUIRED` when continuation is allowed, `UNVERIFIED` otherwise).
  3. *Distinct-Failure Signature Collision*: `failureSignature` omitted output content digest, causing consecutive distinct failures (`AssertionError` -> `TypeError` -> `ValueError`) to appear identical and trigger early stagnation; added `outputDigest[:8]` to `failureSignature` in `acceptance_gate.py` and reset `repeatedFailureCount = 0` on file edits in `task_state.py`.

---

## 6. Performance & Resource Measurements

Measured post-Phase-3.5 on Windows (`Python 3.14.7`, `python -S` for hook subprocesses) via [`dev/scripts/bench_phase3.py`](../dev/scripts/bench_phase3.py):

- **Prompt & Profile Sizes**:
  - `prompts/core.md`: `1,788` B (`14` lines)
  - `prompts/orchestrator.md`: `2,812` B (`22` lines)
  - `prompts/skill-routing.md`: `2,727` B (`25` lines)
  - `prompts/validation.md`: `1,401` B (`9` lines)
  - Composed active profiles: `minimal` = `1,788` B, `triage` = `4,602` B, `full` = `8,734` B (`inactive` injects `0` B).
- **In-Process Micro-Benchmarks (`50` iterations)**:
  - `sensor_selection`: `min=1.224ms`, `median=1.502ms`, `max=6.027ms`
  - `intent_analysis`: `min=0.034ms`, `median=0.038ms`, `max=0.188ms`
  - `task_state_load`: `min=1.804ms`, `median=3.704ms`, `max=22.796ms`
  - `receipt_generation`: `min=0.316ms`, `median=0.558ms`, `max=4.135ms`
  - `receipt_validation`: `min=0.798ms`, `median=1.091ms`, `max=2.321ms`
  - `acceptance_gate`: `min=0.627ms`, `median=1.046ms`, `max=2.090ms`
- **Subprocess Hook Latency (`8` iterations, `python -S`)**:
  - `pre_inv_inactive`: `min=157.992ms`, `median=188.384ms`, `max=241.049ms`
  - `pre_inv_active_full`: `min=163.683ms`, `median=240.734ms`, `max=383.384ms`
  - `stop_inactive`: `min=231.657ms`, `median=265.625ms`, `max=333.241ms`
  - `stop_active_verified`: `min=229.244ms`, `median=261.921ms`, `max=365.087ms`
  - `post_tool_inactive`: `min=203.667ms`, `median=226.056ms`, `max=493.525ms`
  - `post_tool_active_receipt`: `min=261.708ms`, `median=389.711ms`, `max=606.998ms`
- **Runtime Token Telemetry**: **UNOBSERVED** (not exposed by Antigravity hook payloads).

---

## 7. Remaining Limitations, Evidence Limitations & Phase 4 Readiness

1. **Hook Reload Scope**: Antigravity snapshots `.agents/plugins.json` / `hooks.json` at conversation start; already-running conversations do not pick up newly registered `PostToolUse` or `Stop` hooks until a **new** conversation is opened.
2. **Host Validation Toolchain Gaps**: `python` (`3.14.7`), `node` (`v24.19.0`), `npm`, `npx`, and `git` are present on `PATH`; `pytest`, `ruff`, `flake8`, `mypy`, `tsc`, `eslint`, `agy`, `pnpm`, and `rg` are not installed globally on this machine.
3. **Evidence Limitations**:
   - **Unfinished-task cancellation** is automated-verified (`test_deactivation_preserves_terminal_and_idle_tasks_cancels_only_unfinished`, `sim_phase3_e2e.py`), not independently live-verified; the earlier erroneous cancellation of a completed task in `conv-p3-stop-bug` does not count as successful unfinished-task cancellation.
   - **Native permission precedence** (`Ask`/`Deny`/`Request Review`) remains **UNVERIFIED**; **global installation** remains **prohibited**.
   - **Comprehensive tamper resistance** is not established (conversation-scoped `PreToolUse` blocks direct writes to `harness/` and `universal-agent-harness/`, and `receipts.py` validates provenance/bindings, but OS/external tampering outside active hooks is out of scope).
   - **Natural-language intent classification** remains heuristic (`intentConfidence` + observed runtime mutations/validation mitigate false loops, but NL phrasing is inherently non-exhaustive).
   - **Actual runtime token consumption** remains **UNOBSERVED** (not exposed by Antigravity hook payloads).
   - **Early stagnation escalation** (when a model recognizes contradictory requirements early before hitting budget `3/3`) remains a **Phase 5 optimization opportunity**.
4. **Phase 4 Readiness Assessment**: **READY FOR PHASE 4 PLANNING** inside the `Universal-Agent-Harness` workspace (awaiting explicit user approval before starting Phase 4), subject to retaining Phase 1 fail-closed governance and the global-installation prohibition.
