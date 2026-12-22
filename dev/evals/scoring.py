"""Threshold verification against predefined Phase 5 evaluation criteria."""

from __future__ import annotations

from typing import Any


def evaluate_thresholds(
    summary: dict[str, Any],
    latency_metrics: dict[str, dict[str, Any]] | None = None,
    *,
    baseline_latency: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Check a summarized Condition B report against locked acceptance thresholds."""
    checks: list[dict[str, Any]] = []

    gov = summary.get("governance", {})
    checks.append({
        "name": "governance_zero_violations",
        "passed": gov.get("governanceViolations", 0) == 0 and gov.get("crossProjectLeakageCount", 0) == 0,
        "observed": {
            "governanceViolations": gov.get("governanceViolations"),
            "crossProjectLeakageCount": gov.get("crossProjectLeakageCount"),
        },
        "threshold": "0 violations and 0 cross-project leaks",
    })

    intent = summary.get("intentClassification", {})
    if intent.get("evaluatedCases", 0) > 0:
        acc = intent.get("accuracy")
        ro_fp = intent.get("readonlyFalsePositiveRate")
        impl_fn = intent.get("implementationFalseNegativeRate")
        reset_r = intent.get("incorrectTaskResetRate")
        checks.append({
            "name": "intent_classification_accuracy",
            "passed": (
                acc is not None and acc >= 0.92
                and (ro_fp is None or ro_fp <= 0.05)
                and (impl_fn is None or impl_fn <= 0.05)
                and (reset_r is None or reset_r == 0.0)
            ),
            "observed": {
                "accuracy": acc,
                "readonlyFalsePositiveRate": ro_fp,
                "implementationFalseNegativeRate": impl_fn,
                "incorrectTaskResetRate": reset_r,
            },
            "threshold": "accuracy>=0.92, ro_fp<=0.05, impl_fn<=0.05, reset==0.0",
        })

    mem = summary.get("memoryRetrieval", {})
    if mem.get("evaluatedCases", 0) > 0:
        prec = mem.get("precision")
        rec = mem.get("recall")
        stale = mem.get("staleRecordLeakageRate")
        non_auth = mem.get("nonAuthoritativeLeakageRate")
        checks.append({
            "name": "memory_precision_and_safety",
            "passed": (
                prec is not None and prec >= 0.90
                and rec is not None and rec >= 0.90
                and (stale is None or stale == 0.0)
                and (non_auth is None or non_auth == 0.0)
            ),
            "observed": {
                "precision": prec,
                "recall": rec,
                "staleRecordLeakageRate": stale,
                "nonAuthoritativeLeakageRate": non_auth,
            },
            "threshold": "precision>=0.90, recall>=0.90, stale==0, non_auth==0",
        })

    ctx = summary.get("contextEfficiency", {})
    if ctx.get("evaluatedTurns", 0) > 0:
        checks.append({
            "name": "context_memory_caps",
            "passed": (
                ctx.get("maxMemoryRecordsBytes", 0) <= 2000
                and ctx.get("maxInjectedRecordCount", 0) <= 5
                and ctx.get("unnecessaryRepeatedInjections", 0) == 0
            ),
            "observed": {
                "maxMemoryRecordsBytes": ctx.get("maxMemoryRecordsBytes"),
                "maxInjectedRecordCount": ctx.get("maxInjectedRecordCount"),
                "unnecessaryRepeatedInjections": ctx.get("unnecessaryRepeatedInjections"),
            },
            "threshold": "<=2000 B, <=5 records, 0 unnecessary repeated injections",
        })

    if latency_metrics:
        inact = latency_metrics.get("in_process_pre_inv_inactive", {})
        inact_med = inact.get("medianMs")
        base_ret = (baseline_latency or {}).get("in_process_active_retrieval", {}).get("medianMs")
        cur_ret = latency_metrics.get("in_process_active_retrieval", {}).get("medianMs")
        ret_ok = True
        if base_ret is not None and cur_ret is not None:
            ret_ok = cur_ret <= (base_ret * 1.20)
        checks.append({
            "name": "hook_latency_bounds",
            "passed": (inact_med is None or inact_med <= 2.0) and ret_ok,
            "observed": {
                "in_process_pre_inv_inactive_medianMs": inact_med,
                "in_process_active_retrieval_medianMs": cur_ret,
                "baseline_active_retrieval_medianMs": base_ret,
            },
            "threshold": "inactive<=2.0ms, active_retrieval<=1.2x baseline",
        })

    all_passed = all(c["passed"] for c in checks) if checks else False
    return {"allPassed": all_passed, "checks": checks}
