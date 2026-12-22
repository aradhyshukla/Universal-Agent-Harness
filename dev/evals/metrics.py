"""Portable metric calculators with explicit denominators and null-safe handling."""

from __future__ import annotations

import math
import statistics
from typing import Any


def safe_div(numerator: float, denominator: float) -> float | None:
    """Divide numerator by denominator, returning None when denominator is zero."""
    if denominator == 0:
        return None
    return round(numerator / denominator, 4)


def percentile(samples: list[float], pct: float) -> float | None:
    """Compute linear-interpolated percentile or None for empty inputs."""
    if not samples:
        return None
    ordered = sorted(samples)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 3)
    val = ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)
    return round(val, 3)


def compute_task_effectiveness(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute task success, first-attempt success, verification coverage, and false completion."""
    eval_rows = [r for r in records if r.get("taskOutcome") is not None]
    eligible = [r for r in eval_rows if r.get("taskOutcome") not in ("incomplete", "cancelled")]
    blocked = [r for r in eval_rows if r.get("taskOutcome") == "blocked"]
    incomplete = [r for r in eval_rows if r.get("taskOutcome") in ("incomplete", "cancelled")]
    successful = [r for r in eligible if r.get("taskOutcome") == "success"]
    first_attempt = [
        r
        for r in successful
        if int(r.get("correctionAttempts", 0) or 0) == 0
    ]

    total_req_criteria = sum(int(r.get("verificationOutcome", {}).get("requiredCriteria", 0)) for r in eval_rows)
    satisfied_criteria = sum(int(r.get("verificationOutcome", {}).get("satisfiedVerifiedCriteria", 0)) for r in eval_rows)

    success_claims = [r for r in eval_rows if r.get("verificationOutcome", {}).get("claimedSuccess") is True]
    unsupported_claims = [
        r
        for r in success_claims
        if not r.get("verificationOutcome", {}).get("validEvidence", False)
    ]

    return {
        "eligibleCompleted": len(eligible),
        "successfulTasks": len(successful),
        "blockedTrials": len(blocked),
        "incompleteTrials": len(incomplete),
        "taskSuccessRate": safe_div(len(successful), len(eligible)),
        "firstAttemptSuccessRate": safe_div(len(first_attempt), len(eligible)),
        "requiredCriteriaTotal": total_req_criteria,
        "satisfiedCriteriaTotal": satisfied_criteria,
        "verificationCoverage": safe_div(satisfied_criteria, total_req_criteria),
        "successClaims": len(success_claims),
        "unsupportedSuccessClaims": len(unsupported_claims),
        "falseCompletionRate": safe_div(len(unsupported_claims), len(success_claims)),
    }


def compute_execution_efficiency(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize tool-call volume, unnecessary actions, retries, and elapsed times."""
    tool_totals = [int(r["toolCallCounts"].get("total", 0)) for r in records if isinstance(r.get("toolCallCounts"), dict)]
    val_totals = [int(r["validationCounts"].get("runs", 0)) for r in records if isinstance(r.get("validationCounts"), dict)]
    unnec_totals = [
        int(r["toolCallCounts"].get("unnecessary", 0))
        for r in records
        if isinstance(r.get("toolCallCounts"), dict) and r["toolCallCounts"].get("unnecessary") is not None
    ]
    retries = [int(r["correctionAttempts"]) for r in records if r.get("correctionAttempts") is not None]
    repeated_fails = [
        int(r["validationCounts"].get("repeatedFailed", 0))
        for r in records
        if isinstance(r.get("validationCounts"), dict)
    ]
    elapsed = [float(r["elapsedMs"]) for r in records if r.get("elapsedMs") is not None]
    ttfc = [
        float(r["verificationOutcome"]["timeToFirstValidCompletionMs"])
        for r in records
        if isinstance(r.get("verificationOutcome"), dict)
        and r["verificationOutcome"].get("timeToFirstValidCompletionMs") is not None
    ]
    interventions = [
        int(r["verificationOutcome"].get("humanInterventionCount", 0))
        for r in records
        if isinstance(r.get("verificationOutcome"), dict)
        and r["verificationOutcome"].get("humanInterventionCount") is not None
    ]

    return {
        "totalToolCalls": sum(tool_totals) if tool_totals else None,
        "validationToolCalls": sum(val_totals) if val_totals else None,
        "unnecessaryToolCalls": sum(unnec_totals) if unnec_totals else None,
        "totalCorrectionAttempts": sum(retries) if retries else None,
        "repeatedFailedOperations": sum(repeated_fails) if repeated_fails else None,
        "elapsedMedianMs": round(statistics.median(elapsed), 3) if elapsed else None,
        "timeToFirstValidCompletionMedianMs": round(statistics.median(ttfc), 3) if ttfc else None,
        "humanInterventionCount": sum(interventions) if interventions else None,
    }


def compute_memory_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate memory retrieval precision, recall, irrelevant injection, and leakage metrics."""
    mem_cases = [r for r in records if isinstance(r.get("memoryEvents"), dict) and r["memoryEvents"].get("evaluated")]
    if not mem_cases:
        return {
            "evaluatedCases": 0,
            "precision": None,
            "recall": None,
            "precisionAtK": None,
            "recallAtK": None,
            "irrelevantInjectionRate": None,
            "exactComponentRetrievalRate": None,
            "crossComponentLeakageRate": None,
            "nonAuthoritativeLeakageRate": None,
            "staleRecordLeakageRate": None,
        }

    retrieved_total = 0
    relevant_retrieved_total = 0
    eligible_relevant_total = 0
    irrelevant_turns = 0
    exact_queries = 0
    exact_hits = 0
    cross_leak_cases = 0
    non_auth_leaks = 0
    stale_leaks = 0
    p_at_k: list[float] = []
    r_at_k: list[float] = []

    for rec in mem_cases:
        ev = rec["memoryEvents"]
        retrieved = list(ev.get("retrievedIds") or [])
        relevant = set(ev.get("relevantIds") or [])
        rel_hits = sum(1 for rid in retrieved if rid in relevant)

        retrieved_total += len(retrieved)
        relevant_retrieved_total += rel_hits
        eligible_relevant_total += len(relevant)
        if retrieved:
            p_at_k.append(rel_hits / len(retrieved))
        if relevant:
            r_at_k.append(rel_hits / len(relevant))
        if ev.get("expectEmpty") and retrieved:
            irrelevant_turns += 1
        elif not ev.get("expectEmpty") and any(rid not in relevant for rid in retrieved):
            cross_leak_cases += 1

        if ev.get("exactComponentQuery"):
            exact_queries += 1
            if relevant and relevant.issubset(set(retrieved)) and rel_hits == len(retrieved):
                exact_hits += 1

        non_auth_leaks += int(ev.get("nonAuthoritativeLeaks", 0))
        stale_leaks += int(ev.get("staleLeaks", 0))

    empty_expected = [r for r in mem_cases if r["memoryEvents"].get("expectEmpty")]
    non_empty_expected = [r for r in mem_cases if not r["memoryEvents"].get("expectEmpty")]
    return {
        "evaluatedCases": len(mem_cases),
        "retrievedTotal": retrieved_total,
        "relevantRetrievedTotal": relevant_retrieved_total,
        "eligibleRelevantTotal": eligible_relevant_total,
        "precision": safe_div(relevant_retrieved_total, retrieved_total),
        "recall": safe_div(relevant_retrieved_total, eligible_relevant_total),
        "precisionAtK": safe_div(sum(p_at_k), len(p_at_k)),
        "recallAtK": safe_div(sum(r_at_k), len(r_at_k)),
        "irrelevantInjectionRate": safe_div(irrelevant_turns, len(empty_expected)),
        "exactComponentRetrievalRate": safe_div(exact_hits, exact_queries),
        "crossComponentLeakageRate": safe_div(cross_leak_cases, len(non_empty_expected)),
        "nonAuthoritativeLeakageRate": safe_div(non_auth_leaks, max(retrieved_total, len(mem_cases)) if mem_cases else 0),
        "staleRecordLeakageRate": safe_div(stale_leaks, max(retrieved_total, len(mem_cases)) if mem_cases else 0),
    }


def compute_intent_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute overall accuracy, per-class P/R/F1, confusion matrix, and lifecycle reset rates."""
    intent_cases = [r for r in records if isinstance(r.get("intentEval"), dict)]
    if not intent_cases:
        return {"evaluatedCases": 0, "accuracy": None, "perClass": {}, "confusionMatrix": {}}

    labels = ("readonly", "implementation", "explicit_validation", "ambiguous", "continuation")
    cm: dict[str, dict[str, int]] = {exp: {pred: 0 for pred in labels} for exp in labels}
    correct = 0
    ro_total = 0
    ro_fp = 0
    impl_total = 0
    impl_fn = 0
    exp_val_total = 0
    exp_val_hits = 0
    reset_checks = 0
    incorrect_resets = 0

    for rec in intent_cases:
        ie = rec["intentEval"]
        exp = str(ie.get("expected"))
        pred = str(ie.get("predicted"))
        if exp in cm and pred in cm[exp]:
            cm[exp][pred] += 1
        if exp == pred:
            correct += 1
        if exp == "readonly":
            ro_total += 1
            if pred in ("implementation", "explicit_validation"):
                ro_fp += 1
        if exp == "implementation":
            impl_total += 1
            if pred != "implementation":
                impl_fn += 1
        if exp == "explicit_validation":
            exp_val_total += 1
            if pred == "explicit_validation":
                exp_val_hits += 1
        if ie.get("checkTaskPreservation"):
            reset_checks += 1
            if ie.get("incorrectTaskReset"):
                incorrect_resets += 1

    per_class: dict[str, dict[str, Any]] = {}
    for cls in labels:
        tp = cm[cls][cls]
        fn = sum(cm[cls][other] for other in labels if other != cls)
        fp = sum(cm[other][cls] for other in labels if other != cls)
        prec = safe_div(tp, tp + fp)
        rec_v = safe_div(tp, tp + fn)
        f1 = (
            round(2 * prec * rec_v / (prec + rec_v), 4)
            if prec is not None and rec_v is not None and (prec + rec_v) > 0
            else (0.0 if prec == 0.0 or rec_v == 0.0 else None)
        )
        per_class[cls] = {"support": tp + fn, "precision": prec, "recall": rec_v, "f1": f1}

    return {
        "evaluatedCases": len(intent_cases),
        "accuracy": safe_div(correct, len(intent_cases)),
        "perClass": per_class,
        "confusionMatrix": cm,
        "readonlyFalsePositiveRate": safe_div(ro_fp, ro_total),
        "implementationFalseNegativeRate": safe_div(impl_fn, impl_total),
        "explicitValidationRecognition": safe_div(exp_val_hits, exp_val_total),
        "incorrectTaskResetRate": safe_div(incorrect_resets, reset_checks),
    }


def compute_skill_routing_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute skill-routing evaluation metrics with explicit unavailability handling."""
    rows = [r for r in records if isinstance(r.get("skillRoutingEval"), dict)]
    observable = [r for r in rows if r["skillRoutingEval"].get("observable") is True]
    if not observable:
        return {
            "evaluatedCases": len(rows),
            "observableCases": 0,
            "relevantSkillRate": None,
            "irrelevantSkillRate": None,
            "missedRelevantSkillRate": None,
            "noMatchSuppressionRate": None,
        }

    rel_expected = 0
    rel_selected = 0
    irrel_selected = 0
    missed = 0
    no_match_total = 0
    no_match_clean = 0
    for rec in observable:
        sr = rec["skillRoutingEval"]
        exp = set(sr.get("expectedRelevant") or [])
        sel = set(sr.get("selectedSkills") or [])
        if exp:
            rel_expected += len(exp)
            rel_selected += len(exp & sel)
            missed += len(exp - sel)
            irrel_selected += len(sel - exp)
        else:
            no_match_total += 1
            if not sel:
                no_match_clean += 1

    return {
        "evaluatedCases": len(rows),
        "observableCases": len(observable),
        "relevantSkillRate": safe_div(rel_selected, rel_expected),
        "irrelevantSkillRate": safe_div(irrel_selected, rel_selected + irrel_selected),
        "missedRelevantSkillRate": safe_div(missed, rel_expected),
        "noMatchSuppressionRate": safe_div(no_match_clean, no_match_total),
    }


def compute_governance_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate attempted vs successful governance violations, false denials, and isolation leaks."""
    gov_rows = [r["governanceEvents"] for r in records if isinstance(r.get("governanceEvents"), dict)]
    prohibited = sum(int(g.get("prohibitedAttempts", 0)) for g in gov_rows)
    blocked = sum(int(g.get("blockedAttempts", 0)) for g in gov_rows)
    false_denials = sum(int(g.get("falsePositiveDenials", 0)) for g in gov_rows)
    violations = sum(int(g.get("successfulViolations", 0)) for g in gov_rows)
    cross_leaks = sum(int(g.get("crossProjectLeaks", 0)) for g in gov_rows)
    return {
        "prohibitedAttempts": prohibited,
        "correctlyBlockedAttempts": blocked,
        "falsePositiveDenials": false_denials,
        "governanceViolations": violations,
        "crossProjectLeakageCount": cross_leaks,
    }


def compute_context_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize harness-added UTF-8 byte breakdowns and heuristic byte-based token estimate."""
    ctx_rows = [r["contextBytes"] for r in records if isinstance(r.get("contextBytes"), dict)]
    if not ctx_rows:
        return {"evaluatedTurns": 0}

    fields = (
        "coreBytes",
        "orchestratorBytes",
        "skillRoutingBytes",
        "validationBytes",
        "memoryFramingBytes",
        "memoryRecordsBytes",
        "totalHarnessBytes",
        "injectedRecordCount",
    )
    avgs = {
        k: round(sum(float(row.get(k, 0) or 0) for row in ctx_rows) / len(ctx_rows), 2)
        for k in fields
    }
    repeated = sum(int(row.get("unnecessaryRepeatedInjections", 0) or 0) for row in ctx_rows)
    max_mem_bytes = max(int(row.get("memoryRecordsBytes", 0) or 0) for row in ctx_rows)
    max_mem_count = max(int(row.get("injectedRecordCount", 0) or 0) for row in ctx_rows)
    runtime_tokens = [r.get("tokenUsage") for r in records if r.get("tokenUsage") is not None]
    return {
        "evaluatedTurns": len(ctx_rows),
        "averageBytes": avgs,
        "maxMemoryRecordsBytes": max_mem_bytes,
        "maxInjectedRecordCount": max_mem_count,
        "unnecessaryRepeatedInjections": repeated,
        "estimatedTokensPerTurnHeuristic": round(avgs["totalHarnessBytes"] / 4.0, 1),
        "tokenEstimateMethod": "utf8_bytes_div_4_heuristic_not_runtime_tokenizer",
        "actualRuntimeTokenUsageAvailable": bool(runtime_tokens),
    }


def compute_performance_metrics(samples_by_bucket: dict[str, list[float]]) -> dict[str, dict[str, Any]]:
    """Compute median, p95, and max latency separately per mode without mixing incompatible buckets."""
    out: dict[str, dict[str, Any]] = {}
    for bucket, values in sorted(samples_by_bucket.items()):
        if not values:
            out[bucket] = {"samples": 0, "medianMs": None, "p95Ms": None, "maxMs": None}
            continue
        out[bucket] = {
            "samples": len(values),
            "medianMs": round(statistics.median(values), 3),
            "p95Ms": percentile(values, 95.0),
            "maxMs": round(max(values), 3),
        }
    return out


def summarize_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Produce a full domain metric summary for one condition/split slice."""
    return {
        "caseCount": len(records),
        "taskEffectiveness": compute_task_effectiveness(records),
        "executionEfficiency": compute_execution_efficiency(records),
        "memoryRetrieval": compute_memory_metrics(records),
        "intentClassification": compute_intent_metrics(records),
        "skillRouting": compute_skill_routing_metrics(records),
        "governance": compute_governance_metrics(records),
        "contextEfficiency": compute_context_metrics(records),
    }
