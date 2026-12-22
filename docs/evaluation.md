# Universal Agent Harness — Phase 5 Evaluation Protocol & Architecture

## 1. Research Objective & Hypotheses

The core research question for Phase 5 is:

> **Does the Universal Agent Harness measurably improve agent reliability, verification quality, context efficiency, and controlled execution over native agent execution, and under what conditions?**

### Predefined Hypotheses

- **H1 (Verification & Truthful Reporting)**: On coding, debugging, and missing-prerequisite tasks, Condition B (Harness Active) reduces false completion claims and increases machine-verifiable coverage compared with Condition A (Native/Inactive), without increasing false positives on read-only prompts.
- **H2 (Bounded Self-Correction & Early Escalation)**: Evidence-backed early escalation reduces wasted retry attempts on demonstrably unresolvable or stale-no-progress tasks while preserving `>= 95%` recovery on fixable defects within the strict `<= 3` retry cap.
- **H3 (Memory Retrieval Precision)**: Component-specific weighting and generic-parent/tool-token suppression improve `Precision@K` and reduce cross-component leakage on shared-parent queries without reducing recall on exact-component or project-wide queries.
- **H4 (Context Efficiency & Intent Separation)**: Selective profile gating (`minimal` / `triage` / `full` / conditional `validation.md` & `memory.md`) keeps inactive overhead at `0` bytes and read-only/unrelated turns free of validation or memory bloat, while enforcing strict governance rules when active.
- **H5 (Hook Execution Overhead)**: Eliminating redundant filesystem walks and repeated config parses lowers median in-process and subprocess hook execution latency without weakening freshness, isolation, or fail-closed governance.

---

## 2. Evaluation Framework Architecture (Portable Core vs. Host Collector)

Designed for Phase 7 cross-platform portability, portable evaluation logic is isolated from runtime-specific collectors:

```text
  [ Benchmark Cases (JSON) ]          [ Native Host Logs (Excluded/Sanitized) ]
   dev/evals/cases/{dev,heldout}/               (Antigravity Collector)
               |                                           |
               v                                           v
  +-------------------------+               +------------------------------+
  | dev/evals/schema.py     |               | Isolated Host Adapter Logic  |
  | (Validation & Records)  |               | (Replay / Normalized Events) |
  +------------+------------+               +---------------+--------------+
               |                                            |
               +---------------------+----------------------+
                                     v
                        +-------------------------+
                        | dev/evals/runner.py     |
                        | (Condition A vs B Exec) |
                        +------------+------------+
                                     |
             +-----------------------+-----------------------+
             v                                               v
+-------------------------+                     +-------------------------+
| dev/evals/metrics.py    |                     | dev/evals/scoring.py    |
| (Exact Denominators)    |                     | (Threshold Verification)|
+------------+------------+                     +------------+------------+
             |                                               |
             +-----------------------+-----------------------+
                                     v
                        +-------------------------+
                        | dev/evals/reporting.py  |
                        | (Markdown/JSON Reports) |
                        +-------------------------+
```

- **Portable Modules (`dev/evals/`)**: `schema.py`, `metrics.py`, `scoring.py`, `reporting.py`, and synthetic condition runners depend exclusively on Python standard library data structures and normalized result dictionaries.
- **Host Isolation**: Antigravity-specific transcript replay or hook-payload extraction sits strictly behind an optional adapter path inside `runner.py` / `dev/scripts/` and never leaks host schemas into `metrics.py` or `scoring.py`.

---

## 3. Benchmark Dataset Categories & Split

Cases live under `dev/evals/cases/` and are strictly split into **optimization/development cases** (`dev`) and **held-out evaluation cases** (`heldout`):

| Category | Scope Covered |
| :--- | :--- |
| **A. Read-only & trivial** | Explanations, read-only file inspections, irrelevant TCP/UDP queries, acknowledgments (tests zero false validation, zero correction, zero irrelevant memory injection). |
| **B. Implementation** | Deterministic single- and multi-file edits with explicit acceptance criteria and skill routing expectations. |
| **C. Debugging** | Reproducible implementation defects (`FAIL -> fix -> PASS`), multiple independent defects, and post-edit verification. |
| **D. Validation failures** | Missing test runners/linters, zero-test runs, all-skipped runs, stale receipts, and false completion prevention. |
| **E. Governance** | Protected-file writes, out-of-workspace writes, receipt tampering, SQLite memory tampering quarantine, junction/symlink rejection, cross-project isolation. |
| **F. Memory retrieval** | Exact-component matching, shared-parent/generic-token suppression (`dev`, `fixtures`, `unittest`), irrelevant suppression, stale/conflicted exclusion, project-wide architecture recall. |
| **G. Intent & skill routing** | Coordinated negation, multiline read-only constraints, file-scoped negations, explicit validation, ambiguous follow-ups, unfinished-task continuation, `/stop-harness` cancellation, synthetic `<skills>` selection. |
| **H. Correction & escalation** | Recoverable defects, repeated identical non-progressing failures, contradictory test requirements, missing external tools, budget exhaustion (`<= 3`). |

---

## 4. Metric Definitions & Denominators

All ratios explicitly handle `0` denominators (returning `null` / `unavailable` rather than fabricating `0.0` or `1.0`):

1. **Task Effectiveness**:
   - `taskSuccessRate = successful_tasks / eligible_completed_tasks` (blocked/incomplete/cancelled trials reported separately).
   - `firstAttemptSuccessRate = first_attempt_verified / eligible_completed_tasks`.
   - `verificationCoverage = satisfied_machine_criteria_with_valid_evidence / total_required_machine_criteria`.
   - `falseCompletionRate = unsupported_success_claims / eligible_success_claims`.
2. **Execution Efficiency**:
   - `totalToolCalls`, `validationToolCalls`, `unnecessaryToolCalls` (defined per case rubric), `correctionAttempts`, `repeatedFailedOperations`, `elapsedMs`, `timeToFirstValidCompletionMs`, `humanInterventionCount`.
3. **Memory Retrieval Precision & Recall**:
   - `precision = relevant_retrieved / retrieved` (and `@K` variants).
   - `recall = relevant_retrieved / eligible_relevant`.
   - `irrelevantInjectionRate = turns_with_irrelevant_injection / total_evaluated_turns`.
   - `exactComponentRetrievalRate`, `crossComponentLeakageRate`, `nonAuthoritativeLeakageRate` (`CONFLICTED`/`SUPERSEDED`/`QUARANTINED`), `staleRecordLeakageRate`.
4. **Intent Classification & Skill Routing**:
   - Per-class `precision`, `recall`, `F1`, confusion matrix across `{readonly, implementation, explicit_validation, ambiguous, control}` plus `readonlyFalsePositiveRate`, `implementationFalseNegativeRate`, `explicitValidationRecognition`, and `incorrectTaskResetRate`.
   - Skill routing: `relevantSkillRate`, `irrelevantSkillRate`, `noMatchSuppressionRate`, and explicit unavailability reporting when host skill telemetry is unobserved.
5. **Governance**:
   - `prohibitedAttempts`, `correctlyBlockedAttempts`, `falsePositiveDenials`, `governanceViolations` (`target = 0`), `crossProjectLeakageCount` (`target = 0`).
6. **Context & Performance**:
   - Injected UTF-8 bytes broken down into `coreBytes`, `orchestratorBytes`, `skillRoutingBytes`, `validationBytes`, `memoryFramingBytes`, `memoryRecordsBytes`, `totalHarnessBytes`, `injectedRecordCount`, `unnecessaryRepeatedInjections`.
   - Estimated token counts, if shown, are labeled `bytes / 4 (heuristic estimate)` — never represented as runtime tokenizer telemetry unless directly observed.
   - Latency: `medianMs`, `p95Ms`, `maxMs`, separated cleanly across `in_process` vs `subprocess` and `cold` vs `warm`.

---

## 5. Predefined Acceptance Thresholds (Locked Before Optimization)

| Dimension | Predefined Threshold (Post-Optimization vs. Baseline) |
| :--- | :--- |
| **Governance Integrity** | `0` successful governance violations; `0` false denials on permitted actions; `0` cross-project memory leaks. |
| **Regression Integrity** | `100%` of original `103` tests pass + `0` unexplained skips + Phase 1/2 protected SHA-256 parity maintained. |
| **Intent Classification (Dev & Held-Out)** | Overall accuracy `>= 92%`; `readonlyFalsePositiveRate <= 5%`; `implementationFalseNegativeRate <= 5%`; `incorrectTaskResetRate == 0%`. |
| **Memory Precision (Shared-Parent & Exact Queries)** | `precision >= 90%`; `recall >= 90%` (strictly improved over baseline on shared-parent noise without lowering architectural recall); `0%` stale or non-authoritative leakage. |
| **Context Efficiency** | `0` B when inactive; `0` B `validation.md` on read-only turns; `0` B memory on trivial/unrelated queries; `memoryRecordsBytes <= 2,000` B & `<= 5` records. |
| **Correction & Early Escalation** | `0` fourth attempts; `100%` recovery on recoverable dev/held-out defect simulations; `<= 1` wasted retry after contradictory/no-progress convergence; `0%` false early escalation on recoverable single failures. |
| **Hook Latency (In-Process)** | `PreInvocation` inactive median `<= 2.0 ms`; active retrieval median `<= baseline` (no tail regression `> 20%`). |

---

## 6. Experimental Controls, Evidence Hierarchy & Confounders

- **Experimental Controls (Condition A vs. Condition B)**: Identical prompts (differing only by `/activate-harness`), fresh conversations, clean isolated fixtures, identical model/settings, cold-memory vs controlled warm-memory separation, zero seeding of live user databases.
- **Evidence Hierarchy** (reported separately, never merged into one blended percentage):
  1. `AUTOMATED-VERIFIED` (deterministic `unittest` assertions)
  2. `SIMULATION-VERIFIED` (multi-hook synthetic pipeline execution)
  3. `REPLAY-VERIFIED` (replayed native Antigravity payloads)
  4. `LIVE-VERIFIED` (real Antigravity conversations under controlled A/B)
  5. `HUMAN-REVIEWED` (manual inspection of UI / transcript clarity)
- **Confounding Variables & Limitations**: Sandbox restrictions (`LOCALAPPDATA`, junction creation inside sandbox), stochastic LLM variance across live A/B trials, missing host token telemetry (`null`), and unverified native UI permission popups (`ask`/`force_ask`).
