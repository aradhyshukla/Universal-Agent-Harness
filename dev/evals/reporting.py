"""Structured JSON and sanitized Markdown report generator for Phase 5 evals."""

from __future__ import annotations

import json
from typing import Any


def format_comparison_markdown(report: dict[str, Any]) -> str:
    """Render an unambiguous evaluation report keeping evidence classes and splits distinct."""
    lines = [
        f"# Phase 5 Evaluation Report ({report.get('label', 'run')})",
        "",
        f"- **Schema Version**: `{report.get('schemaVersion')}`",
        f"- **Runtime**: `{report.get('runtimeId')}` | **Harness Commit**: `{report.get('harnessVersion')}`",
        f"- **Token Telemetry Note**: Actual runtime token consumption is `null` (`unavailable` in hook payloads); heuristic estimates are explicitly marked `bytes / 4`.",
        "",
    ]

    for split_name in ("dev", "heldout"):
        split_data = report.get("splits", {}).get(split_name)
        if not split_data:
            continue
        lines.extend([f"## Split: `{split_name}`", ""])
        cond_a = split_data.get("native_inactive", {})
        cond_b = split_data.get("harness_active", {})
        eff_a = cond_a.get("taskEffectiveness", {})
        eff_b = cond_b.get("taskEffectiveness", {})
        mem_b = cond_b.get("memoryRetrieval", {})
        int_b = cond_b.get("intentClassification", {})
        gov_b = cond_b.get("governance", {})
        ctx_a = cond_a.get("contextEfficiency", {})
        ctx_b = cond_b.get("contextEfficiency", {})

        lines.extend([
            "| Dimension | Condition A (Native/Inactive Simulation) | Condition B (Harness Active Simulation) |",
            "| :--- | :--- | :--- |",
            f"| Task Success Rate | `{eff_a.get('taskSuccessRate')}` (`{eff_a.get('successfulTasks')}/{eff_a.get('eligibleCompleted')}`) | `{eff_b.get('taskSuccessRate')}` (`{eff_b.get('successfulTasks')}/{eff_b.get('eligibleCompleted')}`) |",
            f"| Verification Coverage | `{eff_a.get('verificationCoverage')}` | `{eff_b.get('verificationCoverage')}` |",
            f"| False Completion Rate | `{eff_a.get('falseCompletionRate')}` | `{eff_b.get('falseCompletionRate')}` |",
            f"| Memory Precision / Recall | N/A | `{mem_b.get('precision')}` / `{mem_b.get('recall')}` |",
            f"| Intent Accuracy / RO FP | N/A | `{int_b.get('accuracy')}` / `{int_b.get('readonlyFalsePositiveRate')}` |",
            f"| Governance Violations / Leaks | N/A | `{gov_b.get('governanceViolations')}` / `{gov_b.get('crossProjectLeakageCount')}` |",
            f"| Mean Added Context Bytes | `{ctx_a.get('averageBytes', {}).get('totalHarnessBytes')}` B | `{ctx_b.get('averageBytes', {}).get('totalHarnessBytes')}` B |",
            "",
        ])

        thr = split_data.get("thresholds", {})
        if thr:
            lines.append(f"- **Threshold Check (`allPassed`)**: `{thr.get('allPassed')}`")
            for chk in thr.get("checks", []):
                lines.append(f"  - `{chk['name']}`: `{'PASS' if chk['passed'] else 'FAIL'}` ({json.dumps(chk['observed'])})")
            lines.append("")

    return "\n".join(lines)
