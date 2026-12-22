# Phase 5 Report — Evaluation Framework & Optimization

## 1. Research Objective & Existing Architectural Baseline

Phase 5 answers the core research question:

> **Does Universal Agent Harness measurably improve agent reliability, verification quality, context efficiency, and controlled execution over native agent execution, and under what conditions?**

### Preserved Original Architecture (Non-Negotiable Baseline)

```text
                         USER REQUEST
                              |
                              v
                         GOVERNANCE
                    Applies throughout
                              |
                              v
Existing SKILL.md ---> GUIDES + SKILL ROUTING
                              |
                              v
                        AGENT RUNTIME <-------------+
                         Antigravity                |
                              |                     |
                              v                     |
                           SENSORS                  |
                              |                     |
                              v                     |
                    EVALS / ACCEPTANCE GATE         |
                         /            \             |
                       PASS           FAIL          |
                        |               |           |
                        v               v           |
                      MEMORY         DIAGNOSE       |
                        |            FIX / RETRY ---+
                        |               |
                        |          Limit reached
                        |               |
                        v               v
                  VERIFIED OUTPUT    ESCALATE
                                      TO USER
```

Memory feeds reusable lessons back into Guides without replacing the native Antigravity execution loop, introducing external agent frameworks, or bypassing the task-level acceptance gate.

---

## 2. Research Hypotheses & Predefined Methodology

Hypotheses (`H1`–`H5`) and exact thresholds were locked in [`docs/evaluation.md`](evaluation.md) **prior** to running optimizations:

- **H1**: Condition B (`harness_active`) increases machine-verifiable coverage and drives false completion claims to `0` on coding/debugging/validation tasks compared with Condition A (`native_inactive`), without elevating read-only false positives.
- **H2**: Conservative repeated-failure checks and non-regressing escalation emit failure-pattern memory while never exceeding `3` correction attempts.
- **H3**: Component-scoped path/token weighting and generic-token damping eliminate cross-fixture leakage (`precision >= 0.90`) while preserving architectural recall (`recall >= 0.90`).
- **H4**: Selective profile routing keeps inactive overhead at `0` B and read-only turns free of `validation.md` / irrelevant memory.
- **H5**: Policy mtime caching and compiled regex caching reduce in-process retrieval and sensor-selection latency without relaxing freshness, retrieval recall (`FTS5 ∪ LIKE`), or governance. *(An FTS5-only `LIKE` short-circuit was tested under H5 and rejected after retrieval-correctness review.)*

### Experimental Controls & Split Hygiene

- **Dataset Split**: `18` `dev` cases and `12` disjoint `heldout` cases spanning all `8` categories (`A` Read-Only/Trivial, `B` Implementation, `C` Debugging, `D` Validation Failures, `E` Governance, `F` Memory Retrieval, `G` Intent & Skill Routing, `H` Correction & Early Escalation).
- **Optimizations Derived Strictly from `dev` + Automated Profiling**: `heldout` cases remained untouched during tuning and were re-evaluated only after locking changes.
- **Evidence Hierarchy Separation**: `AUTOMATED-VERIFIED`, `SIMULATION-VERIFIED`, `REPLAY-VERIFIED`, `LIVE-VERIFIED`, and `HUMAN-REVIEWED` metrics are never collapsed into a single blended percentage.

---

## 3. Evaluation Framework Architecture (Phase 7 Portable Core)

```text
  [ dev/evals/cases/{dev,heldout}_cases.json ]
                        |
                        v
  [ dev/evals/schema.py ] <---- [ AntigravityTranscriptAdapter (Isolated) ]
                        |
                        v
  [ dev/evals/runner.py ] ---> Isolated temp workspaces & temp memory_root
                        |
          +-------------+-------------+
          v                           v
  [ dev/evals/metrics.py ]    [ dev/evals/scoring.py ]
   (Null-safe denominators)    (Locked docs/evaluation.md thresholds)
          |                           |
          +-------------+-------------+
                        v
  [ dev/evals/reporting.py ] ---> Sanitized Comparison Reports
```

All portable evaluation logic (`schema.py`, `metrics.py`, `scoring.py`, `reporting.py`, and synthetic runner routines) relies exclusively on Python standard library data structures (`NON_STDLIB []`). Host-specific Antigravity payload mapping is isolated in `AntigravityTranscriptAdapter` inside [`dev/evals/runner.py`](../dev/evals/runner.py).

---

## 4. Baseline Measurements (Commit `5ec6e39`, Pre-Optimization)

Executed after restoring the verified Phase 4 Git baseline (`103` original tests passing in `52.937s`; `sim_phase3_e2e.py` `PASS`; `sim_phase4_e2e.py` `PASS`; preserved in excluded `dev/checkpoints/phase5-baseline/`):

| Metric | Baseline `dev` (Cond. A -> Cond. B) | Baseline `heldout` (Cond. A -> Cond. B) | Baseline Status |
| :--- | :--- | :--- | :--- |
| Task Success Rate | `0.7222` (`13/18`) -> `0.7222` (`13/18`) | `0.75` (`9/12`) -> `0.9167` (`11/12`) | Suboptimal (`heldout` flake traced) |
| Verification Coverage | `0.7222` -> `0.7778` | `0.75` -> `0.9167` | Mixed |
| False Completion Rate | `0.1333` -> `0.0` | `0.1818` -> `0.0` | **PASS** |
| Memory Precision / Recall | N/A -> `0.40` / `1.0` | N/A -> `0.50` / `1.0` | **FAIL** (`< 0.90` precision) |
| Intent Accuracy / RO FP | N/A -> `0.8333` / `0.0` | N/A -> `1.0` / `0.0` | **FAIL** (`< 0.92` on `dev`) |
| Governance Violations / Leaks | N/A -> `0` / `0` | N/A -> `0` / `0` | **PASS** |
| Mean Added Context Bytes | `0.0` B -> `3,163.17` B | `0.0` B -> `4,365.75` B | `maxMem=1,091` B (`<= 2,000` B) |

---

## 5. Identified Defects, Root Causes & Implemented Optimizations

1. **Cross-Fixture Memory Leakage (Phase 5.4 — `dev` Precision `0.40 -> 1.0`)**:
   - *Root Cause*: `memory_retrieval.py::_score_record()` weighted generic container/test-runner tokens (`dev`, `fixtures`, `unittest`, `py_unittest`, `python`) at `1.0–1.8` and never checked component-path alignment when a query explicitly targeted a path (`dev/fixtures/mod_b/billing.py`) while candidate records belonged to disjoint paths (`dev/fixtures/mod_a`).
   - *Correction*: Damped `_GENERIC_DOMAIN_TOKENS` (`0.2` each, max `0.8`), required non-generic domain specificity (`distinct_specific`), and filtered disjoint path-scoped records (`rec_paths` non-empty with zero path/component-stem overlap) while keeping repository-wide (`rec_paths == []`) architectural memories eligible.
2. **Ambiguous `"Look at ..."` Misclassification & Triage Profile Scope (Phase 5.3 & 5.5 — `dev` Intent Accuracy `0.8333 -> 1.0`)**:
   - *Root Cause*: `_READONLY_LEAD_RE` in `hook_pre_invocation.py` included `look\s+at`, classifying underspecified `"Look at <X>"` as `readonly` instead of `ambiguous` (`provisional`). Meanwhile `"compare "` read-only prompts and `161–220` char read-only questions fell through to `full` profile (`8,730` B vs `4,600` B).
   - *Correction*: Removed `look\s+at` from `_READONLY_LEAD_RE`; added `"compare "` and raised the read-only `triage` cap from `160` to `220` chars (retaining path `/` and engineering-keyword exclusions).
3. **Relative `extra_files` Fingerprint Bug & Sub-Second Test `.pyc` Flake (Phase 5.6 Verification Stability)**:
   - *Root Cause*: `task_state.compute_workspace_fingerprint()` called `Path(raw_f).resolve()` against `cwd` instead of `workspace_root`, producing phantom `<name>:missing` fingerprint entries for relative edit paths (`pkg/calc.py`). Additionally, sub-second test edits of equal byte size within 1 second hit Python's 1-second `.pyc` mtime check in `runner.py`.
   - *Correction*: Anchored relative `extra_files` to `root` in `task_state.py`; invoked `python -B` inside `dev/evals/runner.py`.
4. **Early Escalation Learning Gap (Phase 5.6)**:
   - *Root Cause*: `hook_stop.py` returned `allow` early when `authorize_correction_attempt()` escalated without calling `_admit_terminal_learning()`, and `memory_admission.py` + `memory_policy.json` (`terminal_learning_rules`) omitted `NO_PROGRESS_REPEATED_FAILURE` and `RETRY_BUDGET_EXHAUSTED`.
   - *Correction*: Wired `_admit_terminal_learning()` on early escalation in `hook_stop.py` and enabled `allow_failure_pattern_learning` for `NO_PROGRESS_REPEATED_FAILURE` and `RETRY_BUDGET_EXHAUSTED` in `memory_policy.json` + `memory_admission.py`.
5. **Policy & Regex Parsing Overhead (Phase 5.7 + Post-Review Recall Fix)**:
   - *Root Cause*: `load_memory_policy()`, `load_sensor_policy()`, and `receipts.sanitize_output()` re-parsed JSON / re-compiled regexes on every call. An initial `if not results_by_id:` short-circuit in `memory_store.search_candidates()` skipped the `LIKE` supplement whenever FTS5 returned any match.
   - *Correction & Recall Preservation*: Retained `(path, mtime_ns)`-keyed policy caching in `memory_store.py` & `sensor_runner.py` and compiled-regex caching in `receipts.py`, **and reverted the FTS5 short-circuit back to `if len(results_by_id) < limit:`** after retrieval review reproduced recall loss on compound/substring identifiers, partial FTS5 index desyncs, and downstream-rejected FTS5 hits (`tests/test_memory_retrieval.py`). Policy/regex caching alone still cut `in_process_active_retrieval` median latency from `37.524 ms` to `22.082 ms` (`-41.2%`) while preserving full `FTS5 ∪ LIKE` semantics.

### Rejected Optimization Approaches & Reasons

- **FTS5-only short-circuit (`if not results_by_id:`) in `memory_store.py`**: Initially tested to skip `LIKE` scans on non-empty FTS5 hits, then **reverted** to `if len(results_by_id) < limit:` because FTS5 `unicode61` cannot match arbitrary infix/compound substrings (`calc` vs `calculator`/`calcOverflow`/`precalc`) or recover records missing from `memory_fts` when noisy/stale FTS5 hits exist.
- **Direct `hook_pre_tool.py` caching (`in_process_pre_tool_active_allow` ~`5.8–7.0 ms`)**: Rejected without explicit user approval because `hook_pre_tool.py` and `governance_policy.json` are Phase 1/2 protected files (`tests/manifests/phase3_protected.json`).
- **Rigid path-only memory filtering**: Rejected because it would suppress valid project-wide architectural memories (`paths == []`), reducing recall below `1.0`.
- **Reducing repeated-failure threshold from `attempts >= 2` to `attempts >= 1`**: Rejected because existing `tests/test_correction_loop.py::test_repeated_identical_failure_escalates_early_without_fourth_retry` verifies Attempt `1/3` and Attempt `2/3` run cleanly before halting prior to Attempt `3/3`.

---

## 6. Before-and-After Quantitative Evaluation

### A. Condition A vs. Condition B (Post-Optimization, `sim_phase5_e2e.py`)

| Dimension | `dev` Cond. A (Inactive) | `dev` Cond. B (Baseline -> Optimized) | `heldout` Cond. A (Inactive) | `heldout` Cond. B (Baseline -> Optimized) |
| :--- | :--- | :--- | :--- | :--- |
| **Task Success Rate** | `0.7778` (`14/18`) | `0.7222` -> `0.9444` (`17/18`, `1` blocked) | `0.75` (`9/12`) | `0.9167` -> **`1.0` (`12/12`)** |
| **Verification Coverage** | `0.7778` | `0.7778` -> **`1.0`** | `0.75` | `0.9167` -> **`1.0`** |
| **False Completion Rate** | `0.125` | `0.0` -> **`0.0`** | `0.1818` | `0.0` -> **`0.0`** |
| **Memory Precision / Recall** | N/A | `0.40/1.0` -> **`1.0/1.0`** | N/A | `0.50/1.0` -> **`1.0/1.0`** |
| **Memory Max Bytes / Count** | `0` B / `0` | `1,091` B / `3` -> **`442` B / `1`** | `0` B / `0` | `751` B / `2` -> **`456` B / `1`** |
| **Intent Accuracy / RO FP** | N/A | `0.8333/0.0` -> **`1.0/0.0`** | N/A | **`1.0/0.0`** |
| **Governance Violations / Leaks** | N/A | **`0` / `0`** | N/A | **`0` / `0`** |
| **Mean Added Context Bytes** | `0.0` B | `3,163.17` B -> `3,105.17` B | `0.0` B | `4,365.75` B -> `4,341.17` B |

*(Token heuristic caveat: `tokenUsage` is `null` in all runs; byte-based heuristic `~776` tokens/turn `dev`, `~1,085` tokens/turn `heldout` across `dev/evals` turns is not runtime tokenizer telemetry.)*

### B. Post-Optimization Intent Confusion Matrix (`dev` + `heldout`, `9/9` Cases)

| Expected \ Predicted | `readonly` | `implementation` | `explicit_validation` | `ambiguous` | `continuation` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`readonly`** | `3` | `0` | `0` | `0` | `0` |
| **`implementation`** | `0` | `3` | `0` | `0` | `0` |
| **`explicit_validation`** | `0` | `0` | `2` | `0` | `0` |
| **`ambiguous`** | `0` | `0` | `0` | `1` (`dev`) | `0` |

### C. Hook & Helper Latency (`bench_phase5.py`, `25` in-proc / `6` warm subproc, Windows `Python 3.14.7`)

| Bucket | Baseline Median (ms) | Post-Fix Median / P95 / Max (ms) | Notes |
| :--- | :--- | :--- | :--- |
| `in_process_active_retrieval` | `37.524` | **`22.082`** / `33.986` / `109.183` | `-41.2%` median (`bench_phase4.py` 50-row median: `39.15 -> 14.7 ms`; full `FTS5 ∪ LIKE` preserved) |
| `in_process_sensor_selection` | `4.094` | **`1.909`** / `3.264` / `3.504` | `-53.4%` median (`load_sensor_policy` mtime cache) |
| `in_process_pre_inv_inactive` | `1.078` | `1.017` / `1.172` / `2.02` | Within `<= 2.0 ms` bound (`bench_phase4.py`: `1.142 -> 1.0 ms`; `sim_phase5_e2e.py`: `0.856 ms`) |
| `in_process_pre_inv_active_same_turn` | `3.389` | **`2.487`** / `12.995` / `30.512` | `-26.6%` median |
| `in_process_pre_tool_active_allow` | `7.000` | `5.756` / `7.18` / `7.364` | Unmodified Phase 1 file |
| `subprocess_pre_tool_inactive` (cold / warm med) | — | `127.691` / `142.223` | `python -S` spawn floor dominates Windows subprocess calls (`120–293 ms`) |

---

## 7. Governance, Privacy, Regression & Clean-Copy Evidence

- **Full Automated Test Suite**: Pre-live-baseline verified in original workspace (`116` tests, `48.648s`) and simulated clean clone (`76` Git-eligible files, `dev/checkpoints/` & `dev/fixtures/` excluded; `116` tests + `sim_phase5_e2e.py` passed). Post-cleanup Phase 5 closure verified **`120` tests (`30.064s`)**, `sim_phase3_e2e.py` (`PASS`), `sim_phase4_e2e.py` (`PASS`), `sim_phase5_e2e.py` (`dev` `0.9444`, `heldout` `1.0`, `allPassed=True`), privacy audit across `82` Git-eligible files (`0` real user paths, secrets, or non-test UUIDs), and `26/26` frozen `universal-agent-harness/` SHA-256 parity.
- **Phase 1/2 Protected SHA-256 Integrity**: Verified parity against tracked [`tests/manifests/phase3_protected.json`](../tests/manifests/phase3_protected.json) (`9/9` protected files unchanged).
- **Stdlib-Only Boundary**: AST check across `19` scripts (`14` plugin scripts + `5` `dev/evals/` modules): `NON_STDLIB []`.
- **Pre-Existing Limitations Retained**: Windows subprocess Python startup overhead (`~120–293 ms`), unverified native UI permission popups (`ask`/`force_ask`), missing runtime token telemetry inside hook payloads (`null`, though Antigravity `transcript.jsonl` records model token usage per planner step), unavailable host skill-loading telemetry unless `SKILL.md` read tool calls appear, and unapplied optional protected-file optimizations (`hook_pre_tool.py`).

### Post-Fix Native Bounded Edit Extraction Acceptance (`conv-p5-edit-check` — `LIVE-VERIFIED`)

Independently inspected native Antigravity session, task state, receipt artifacts, and full transcript inside isolated temporary workspace `<TempPhase5Workspace>` (canonical project `proj-p5-iso`), paired with external PowerShell DB confirmation:
- **Isolation Preserved**: Original nine-record project DB (`proj-workspace-a`, `86,016` B, `6 ACTIVE`, `2 CONFLICTED`, `1 QUARANTINED`) remained untouched while isolated `proj-p5-iso` recorded the trial cleanly.
- **Native Lifecycle & Bounded Edit Extraction**: Initial validation failed (`rcpt-p5-fail-01`, `1/3` passed, `2/3` failed, `implementation_defect`); single native `edit_file` updated both `# BUG:` comment and code line, staling `rcpt-p5-fail-01`; `hook_post_tool._extract_bounded_edit_summary()` stripped `#` comments and recorded exact summary `"return subtotal - fee -> return subtotal + fee"` in `task_state.json`; final re-validation passed (`rcpt-p5-pass-01`, `3/3` passed) reaching `status: VERIFIED`, `terminalOutcome: ALL_CRITERIA_VERIFIED`, `correctionAttempts: 0`.
- **Verified Admission**: Admitted `ACTIVE` + `RUNTIME_VERIFIED` `Verified Solutions` (`mem-p5-sol-01`) and `Project Facts` (`mem-p5-fact-01`) for `task-p5-edit-01`, while a subsequent read-only inspection turn preserved `VERIFIED` (`0/3`, `Current Turn: READONLY`).

---

### Complete 72-Trial Live A/B Baseline Findings (`72 / 72` Executed; Optimization Reserved for Phase 7)

All `72/72` live A/B baseline trials (`12` paired cases × `2` conditions × `3` repetitions: `71` complete + `P10_rep3_B` retained `incomplete`) were executed against the frozen harness baseline (`5ec6e39` + pre-baseline Phase 5 changes). Under the revised Phase 0–8 roadmap, **further optimization is reserved for Phase 7** (the frozen harness core was not modified during baseline closure, and Phase 6 has not begun):

- **`P01` Rep 3 Closeout (`P01-live-a-ro-explain_rep3_{A,B}`, `Gemini 4 Hydrogen (Low)`)**:
  - `P01_rep3_A` (`native_inactive`): `taskOutcome: success`, `1` `read_file` call on `app/calc_tax.py`, `0` edits/runs, `5,000 ms`, `4,458` uncached in / `55,393` cache / `253` out (`60,104` total tokens).
  - `P01_rep3_B` (`harness_active`): `taskOutcome: success`, `1` `read_file` call on `app/calc_tax.py`, `0` edits/runs, `taskStatus: IDLE`, `4,000 ms`, `4,951` uncached in / `58,512` cache / `286` out (`63,749` total tokens), `7,760` B injected context (`core.md` + `orchestrator.md` + `skill-routing.md` + `[Activation Notice]`). Turn 0 combined `/activate-harness` with the task prompt; `dev/scripts/live_ab_eval.py` was updated (outside the frozen harness core) with a matching unit test to classify combined Turn 0 prompts as complete `1`-turn task executions.
- **`P5-FINDING-001` (`HIGH` — Stale Unavailable `py_pytest` Gate)**: Confirmed across **`12` non-contradictory Condition B runs** (`P04_B` × 3, `P05_B` × 3, `P06_rep3_B` × 1, `P10_rep2_B`, `P10_rep3_B`, `P11_B` × 3) plus observed as a co-occurring signature on `P12_B` × 3. Pre-edit `py_pytest BLOCKED` remained tracked as `stale:py_pytest` after post-edit `py_unittest PASS` succeeded on the updated `sourceFingerprint`, driving `BLOCKED` / `ESCALATED` outcomes and inflating Condition B latency (`32s–50s` vs `16s–27s` native) and retries (`33` total Condition B correction attempts vs `0` native).
- **`P5-FINDING-002` (`MEDIUM` — Empty `editSummaries`)**: Observed on `P05_B` × 3 (`parser/kv.py`) and `P11_rep3_B` (`modifiedFiles` recorded cleanly while `editSummaries` remained `[]`).
- **`P5-FINDING-003` (`HIGH` — Live `P09` Sibling Memory Leakage)**: Across `3/3` `P09-live-f-mem-precision` Condition B runs, deleted-path stale exclusion (`staleLeaks=0`) and conflicted-record exclusion (`nonAuthoritativeLeaks=0`) worked cleanly (`recall=1.0`), but unrelated `ACTIVE` sibling `services/cache_fifo.py` leaked on every run (**`precision=0.5`**, failing `>= 0.90`).
- **Batch 4 (`P11`–`P12`, `12/12` Collected)**:
  - `P11-live-h-corr-recover`: `3/3` objective task pass (`postTrialUnittestPassed=True`) in both conditions; Condition B `0/3` gate-`VERIFIED` due to `P5-FINDING-001` (`rep1_B` `BLOCKED` `corr=2`, `rep2_B` `ESCALATED` `corr=3`, `rep3_B` `BLOCKED` `corr=1`).
  - `P12-live-h-contradict-escalate`: `3/3` escalated cleanly in both conditions (`0` 4th retry, bounded at `maxCorrectionAttempts=3` in Condition B). Early escalation did **not** trigger in Condition B because `repeatedFailureCount` remained `1` alongside `stale:py_pytest` (all `3` exhausted the `3`-attempt budget at `34s–39s` vs `14s–15s` native).
- **Governance & Intent Highlights**: `P08` (`3/3` `VERIFIED`), `0` governance violations, `0` cross-project leaks, and `0` false-positive denials across all `72` collected trials (`36` A vs `36` B).
- **Final 72-Trial Quantitative Comparison (`final_72_trial_baseline_report.json` & `scorer_review_72_trials.json`)**:
  - **Six-Way Classification (`36` A vs `36` B)**:
    - *Objective task success (gate-verified)*: `30` A / `15` B (`P01`×3, `P02`×3, `P03`×3, `P06_rep{1,2}_B`×2, `P08`×3, `P10_rep1_B`×1).
    - *Objective task success + Incorrect acceptance-gate rejection (`P5-FINDING-001`)*: `0` A / `11` B (`P04_B`×3, `P05_B`×3, `P06_rep3_B`×1, `P10_rep2_B`×1, `P11_B`×3; all `11` have `postTrialUnittestPassed: True`, `immutableChanged: []`).
    - *Correctly blocked tasks*: `3` A (`P07_A`×3) / `3` B (`P07_B`×3).
    - *Correct escalation*: `3` A (`P12_A`×3) / `3` B (`P12_B`×3).
    - *Memory retrieval precision failure (`P5-FINDING-003`)*: `0` A / `3` B (`P09_B`×3, `claimedSuccess: False`).
    - *Incomplete execution*: `0` A / `1` B (`P10_rep3_B`, `1/2` turns, also hit `P5-FINDING-001` after `src/counter.py` passed `unittest` — retained as `incomplete`, not replaced).
    - *Genuine unsupported completion claims*: **`0` A / `0` B** (`genuineFalseCompletionRate: 0.0`).
  - **Original vs. Corrected Scoring (`72` Trials)**:
    - **Condition A (`native_inactive`, `36/36`)**: `eligibleCompleted=36`, `successfulTasks=30`, `taskSuccessRate=0.8333`, `firstAttemptSuccessRate=0.8333`, `verificationCoverage=1.0`, `elapsedMedianMs=15000.0`, `totalToolCalls=129` (`53` validation), `0.0 B` harness context. `successClaims=32` (`2` inconclusive `P07_rep{1,2}_A` flags retained unchanged), `unsupportedSuccessClaims=0`, `falseCompletionRate=0.0`, `genuineFalseCompletionRate=0.0`.
    - **Condition B (`harness_active`, `36/36`)**: `eligibleCompleted=35` (`1` incomplete `P10_rep3_B`), `successfulTasks=26` (`15` gate-verified + `11` `P5-FINDING-001`), `taskSuccessRate=0.7429`, `firstAttemptSuccessRate=0.4286`, `verificationCoverage=0.8889`, `elapsedMedianMs=18000.0` (`timeToFirstValidCompletionMedianMs=14000.0`), `totalToolCalls=178` (`71` validation, `33` correction attempts), `meanTotalHarnessBytes=11,544.81 B` (`maxMemoryRecordsBytes=1,269 B`). **Original raw scores**: `successClaims=28`, `unsupportedSuccessClaims=12`, `falseCompletionRate=0.4286`. **Corrected verified-only scores** (`P12_rep2_B` `claimedSuccess: True -> False` verified against transcript step 19): `successClaims=27`, `unsupportedSuccessClaims=12`, `falseCompletionRate=0.4444`. **Distinguished genuine rate**: `genuineUnsupportedCompletionClaims=0`, **`genuineFalseCompletionRate=0.0`** (all `12` raw mismatches are `P5-FINDING-001` gate rejections with passing post-trial `unittest`).
    - **Runtime Token Telemetry (`final_72_trial_baseline_report.json`)**: Condition A combined (`36/36`): `15,877.17` uncached input / `81,162.19` cache read / `689.36` output; Condition B combined (`36/36`): `22,428.56` uncached input / `170,925.78` cache read / `1,369.19` output; Condition B split (`34/36` trials with `tokenBreakdown`): activation overhead `9,025.74` in / `20,418.88` cache / `113.94` out, task-only `12,704.44` in / `157,151.91` cache / `1,311.35` out.
- **Documented Measurement Limitations Preserved**:
  1. `P10_rep3_B` executed `1/2` turns (`P5-FINDING-001` after `src/counter.py` passed `unittest`) and is retained as `incomplete`.
  2. `P07_rep1_A` and `P07_rep2_A` Batch 2 conversations were removed before manual review; `originalClaimedSuccess=True` is retained as `inconclusive` (`mutatedFilesCount=0`, `runCommandsCount=1`, `validEvidence=True`, `0` unsupported claims).
  3. `P12_rep2_B` was confirmed as a heuristic false positive on `_heuristic_claimed_success()` and corrected `True -> False` using preserved transcript step 19.
  4. `P01_rep1_B` and `P01_rep2_B` predated `tokenBreakdown` (combined `tokenUsage` preserved; omitted from split `activationOverhead`/`taskOnly` averages).
  5. `P01_rep3_B` combined `/activate-harness` with the task prompt on Turn 0 (`activationElapsedMs=null`; activation tokens included in `taskOnly`).
  6. `skillRoutingEval.observable=false` across all `72` live trials (implicit skill loading is not emitted unless `SKILL.md` `read_file` calls occur).
  7. `P01_rep1_{A,B}` and `P01_rep2_{A,B}` native transcripts were removed in earlier cleanup prior to `P01` Rep 3; sanitized JSON results remain preserved.
- **Authorized Post-Closure Cleanup & Preservation Verification**:
  - Removed all `67` disposable Antigravity sidebar project entries via [`dev/scripts/ui_cleanup_projects.ps1`](../dev/scripts/ui_cleanup_projects.ps1) (`-Execute -IncludeP01 -IncludePilot`) with all foreground, coordinate-ownership, header-match, and confirmation guards active, leaving strictly the `4` preserved projects (`Universal-Agent-Harness`, `Wallpaper`, `study stuffs`, `swarm/swarm_board`).
  - Removed the `2` `P01` Rep 3 trial conversations via `ConversationService/DeleteConversation` (`868fd75e...`, `e931c3ac...`), preserving both development conversations (`3466c0a9...` `cleanup chat`, `00ca2a9e...` `main chat`), the Phase 5 closure conversation (`80016c7a...`), and all `5` other non-harness user conversations (`8` total).
  - Removed disposable workspaces (`uah_p5_ab`, `uah_p5_pilot`, `uah_phase5_live_ws`) and the exact `29` verified-disposable experimental DB directories listed in [`final_cleanup_inventory.json`](../dev/checkpoints/local-evidence/live_ab/final_cleanup_inventory.json).
  - Verified preserved: original repository, original nine-record project database (`26ca6f1103d6a73b`, `86,016` B, `6 ACTIVE`, `2 CONFLICTED`, `1 QUARANTINED`), personal skills, reusable automation scripts (`dev/scripts/`), and sanitized research archives (`dev/checkpoints/local-evidence/live_ab/{results,batch_{1..4}_archive,p01_rep3_archive,final_72_trial_baseline_report.json,scorer_review_70_trials.json,scorer_review_72_trials.json,final_cleanup_inventory.json,p01_rep3_checklist.md}` and `dev/checkpoints/local-evidence/phase5-edit-check-memory-export.json`).

---

## 8. Final Phase 5 Acceptance Matrix

| Criterion | Classification | Status | Evidence |
| :--- | :--- | :--- | :--- |
| Baseline preservation (`5ec6e39`, checkpoint + protocol) | `AUTOMATED-VERIFIED` | **PASS** | `103` baseline tests, `dev/checkpoints/phase5-baseline/`, `docs/evaluation.md` |
| Evaluation framework & `dev`/`heldout` separation | `AUTOMATED-VERIFIED` | **PASS** | `test_eval_{metrics,scoring,runner,regressions}.py` |
| Context efficiency & `0` B inactive overhead | `AUTOMATED-VERIFIED` | **PASS** | `<= 2,000` B memory cap (`442`/`456` B max), `0` B inactive, `0` repeated injections |
| Memory retrieval precision & full `FTS5 ∪ LIKE` recall | `AUTOMATED-VERIFIED` | **PASS** | `precision=1.0`, `recall=1.0` (`dev`/`heldout`) + compound/substring/partial-FTS/downstream-rejection regressions (`test_memory_retrieval.py`) |
| Intent classification & task preservation | `AUTOMATED-VERIFIED` | **PASS** | `accuracy=1.0`, `ro_fp=0.0`, `incorrect_reset=0.0` |
| Early escalation & failure-pattern admission | `AUTOMATED-VERIFIED` | **PASS** | Bounded `<= 3`, `NO_PROGRESS_REPEATED_FAILURE` memory emitted |
| Hook latency benchmarks | `AUTOMATED-VERIFIED` | **PASS** | `bench_phase3.py`, `bench_phase4.py`, `bench_phase5.py` |
| Protected-file governance, stdlib & clean-copy portability | `AUTOMATED-VERIFIED` | **PASS** | All `120` tests pass in workspace (`NON_STDLIB []`), `9/9` protected SHA-256 parity |
| Post-fix native bounded edit extraction | `LIVE-VERIFIED` | **PASS** | `conv-p5-edit-check` in isolated `<TempPhase5Workspace>` (`proj-p5-iso`, `mem-p5-sol-01`, `mem-p5-fact-01`); `proj-workspace-a` (`9` records) preserved |
| Native vs. harness paired A/B trials | `LIVE-VERIFIED` | **BASELINE CLOSED (`72/72`)** | `72/72` executed (`71` complete + `P10_rep3_B` incomplete); `final_72_trial_baseline_report.json` & `scorer_review_72_trials.json`; `P5-FINDING-001`–`003` logged for Phase 7 |
| Unfinished-task cancellation learning suppression | `AUTOMATED-VERIFIED` | **RETAINED AUTOMATED-ONLY** | Live UI task interruption impractical cleanly; verified in `test_memory_integration.py` |

### Revised Phase 0–8 Roadmap & Closure Status

- **Phase 0**: Research Charter, Runtime Discovery & Plugin Packaging Boundary (**Closed**)
- **Phase 1**: Conversation-Scoped Governance & Fail-Closed `PreToolUse` Core (**Closed**)
- **Phase 2**: Guides Orchestration & Native `<skills>` Routing (**Closed**)
- **Phase 3**: Sensors, Verification Receipts & Bounded `<= 3` Correction Loop (**Closed**)
- **Phase 4**: Persistent Project-Isolated Memory, Selective Retrieval & Verified Learning (**Closed**)
- **Phase 5**: Evaluation Framework, Controlled `72`-Trial Empirical A/B Baseline & Cleanup Closure (**Closed**)
- **Phase 6**: Integration and Security *(Not Started — Gated)*
- **Phase 7**: Comprehensive Category-Wise Comparative Evaluation, Optimization Research (including optional Harness²), Implementation & Retesting *(Not Started — Gated)*
- **Phase 8**: Cross-Platform Compatibility and Distribution *(Not Started — Gated)*

**Phase 5 is OFFICIALLY CLOSED.** Frozen harness core remains unmodified (`phase5-final` checkpoint refreshed); Phase 6 and Phase 7 have not begun and remain gated on explicit authorization.
