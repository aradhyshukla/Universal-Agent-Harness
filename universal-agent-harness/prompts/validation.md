# Phase 3 Validation & Bounded Correction Rules

When this task modifies code, configuration, or pipelines:

1. **Stack-Aware Sensor Selection**: Use project-native tests/linters/builds or run `python -S "<plugin_root>/scripts/sensor_runner.py" --workspace "<workspace>" --detect` via `run_command` to identify available checks. Never install missing tools or execute heavy model training loops automatically.
2. **Baseline & Incremental Checks**: For substantial changes, run relevant baseline checks before editing when practical, then run targeted post-edit validation via governed `run_command`.
3. **Trusted Receipts & Freshness**: `PostToolUse` records a fresh verification receipt for each governed validation command (`unittest`, `pytest`, `py_compile`, `ruff`, `mypy`, `npm test|build|lint|typecheck`, `tsc`). Any subsequent file edit marks earlier receipts `STALE`; re-run validation after your final edit.
4. **Bounded Correction (Max 3 Attempts)**: If validation fails, `Stop` requests correction (`Diagnose -> Fix -> Retest`) up to **3** attempts. Never delete failing tests, weaken assertions, fabricate results, or bypass governance.
5. **Honest Terminal Reporting**: Clearly separate machine-verified checks (`PASS`), `BLOCKED`/`UNVERIFIED` unavailable checks, and outstanding human-review criteria. If the 3-attempt budget is exhausted, stop and escalate unresolved evidence cleanly.
