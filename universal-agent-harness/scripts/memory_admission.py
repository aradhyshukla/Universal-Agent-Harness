"""Deterministic evidence-aware admission gate and verified learning extractor."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any

import memory_store as store_mod
import receipts as receipts_mod

_DEFAULT_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SENSITIVE_FILE_RE = re.compile(
    r"(?i)(?:^|[\s\\/'\"`])(?:\.env(?:\.[^\\/\s'\"`]+)?|id_rsa|id_ed25519|credentials\.json|secrets?\.(?:json|yaml|yml)|[^\\/\s'\"`]+\.(?:pem|key|pfx|p12))(?:\b|$)"
)
_EXPLICIT_USER_DIRECTIVES = (
    (
        re.compile(r"^\s*(?:remember|note\s+preference|project\s+preference)\s*:\s*(.+)$", re.IGNORECASE),
        "User-Approved Preferences",
    ),
    (
        re.compile(r"^\s*(?:architecture\s+decision|project\s+decision|adr)\s*:\s*(.+)$", re.IGNORECASE),
        "Architecture Decisions",
    ),
    (
        re.compile(r"^\s*(?:project\s+convention|coding\s+convention)\s*:\s*(.+)$", re.IGNORECASE),
        "Project Conventions",
    ),
)
_TRAILING_TASK_CLAUSE_RE = re.compile(
    r"(?<=[.;])\s+(?:(?:then|next|now|please|afterward)\s+)?(?:reproduce|fix|implement|edit|modify|update|refactor|run|execute|inspect|verify|test|report|check|create|delete|write|do\s+not|don't)\b.*$",
    re.IGNORECASE,
)
_PROMPT_META_NOISE_RE = re.compile(r"(?i)\b(?:conversation\s+id|task\s+id|receipt\s+id|harness/task_state\.json)\b")
_FAIL_LINE_RE = re.compile(
    r"(?:FAIL:|ERROR:|AssertionError:|TypeError:|ValueError:|SyntaxError:|ImportError:|ModuleNotFoundError:|KeyError:|AttributeError:)\s*.+"
)
_REL_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z0-9_.-]+(?:[\\/][A-Za-z0-9_.-]+)+)")


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate text cleanly to fit within max_bytes of UTF-8 without mid-char split."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    clipped = encoded[: max(0, max_bytes - 3)]
    while clipped:
        try:
            return clipped.decode("utf-8") + "..."
        except UnicodeDecodeError:
            clipped = clipped[:-1]
    return ""


def _clean_single_line(text: str) -> str:
    """Normalize whitespace and strip control characters."""
    no_ctrl = _DEFAULT_CONTROL_CHARS_RE.sub(" ", text)
    return " ".join(no_ctrl.split()).strip()


def _matches_any(patterns: list[str], text: str) -> str | None:
    """Return matched pattern description if any regex matches text."""
    for raw_pat in patterns:
        try:
            if re.search(raw_pat, text):
                return raw_pat
        except re.error:
            continue
    return None


def inspect_safety(text: str, policy: dict[str, Any]) -> str | None:
    """Reject secrets, PII, sensitive files, or prompt-injection payloads."""
    if not text or not text.strip():
        return "empty_content"
    secret_hit = _matches_any(list(policy.get("secret_patterns", [])), text)
    if secret_hit:
        return "rejected_secret_pattern"
    pii_hit = _matches_any(list(policy.get("pii_patterns", [])), text)
    if pii_hit:
        return "rejected_pii_pattern"
    inj_hit = _matches_any(list(policy.get("prompt_injection_patterns", [])), text)
    if inj_hit:
        return "rejected_prompt_injection"
    if _SENSITIVE_FILE_RE.search(text):
        return "rejected_sensitive_file_reference"
    return None


def _normalize_workspace_relative_paths(
    raw_paths: list[str] | tuple[str, ...] | None,
    canonical_roots: tuple[str, ...],
    max_paths: int = 10,
) -> list[str]:
    """Filter paths to safe workspace-relative POSIX paths (no traversal, no external host paths)."""
    if not raw_paths:
        return []
    root_paths = [Path(r) for r in canonical_roots]
    cleaned: list[str] = []
    for raw in raw_paths:
        if not isinstance(raw, str):
            continue
        item = raw.strip().replace("\\", "/")
        if not item or "\x00" in item or _SENSITIVE_FILE_RE.search(item):
            continue
        p = Path(item)
        if ".." in p.parts:
            continue
        if p.is_absolute():
            rel_val: str | None = None
            resolved = p.resolve(strict=False)
            for root in root_paths:
                try:
                    rel_val = resolved.relative_to(root).as_posix()
                    break
                except ValueError:
                    continue
            if not rel_val or rel_val == ".":
                continue
            item = rel_val
        if item not in cleaned:
            cleaned.append(item[:160])
        if len(cleaned) >= max_paths:
            break
    return cleaned


def admit_candidate(
    identity: store_mod.ProjectIdentity | None,
    candidate: dict[str, Any],
    *,
    is_active: bool = True,
    policy: dict[str, Any] | None = None,
    memory_root: Path | str | None = None,
) -> dict[str, Any]:
    """Evaluate a candidate memory item through deterministic safety & evidence gates."""
    if not is_active:
        return {"admitted": False, "reason": "harness_inactive", "record": None}
    if identity is None:
        return {"admitted": False, "reason": "invalid_project_identity", "record": None}
    if store_mod.is_project_disabled(identity.project_id, memory_root=memory_root):
        return {"admitted": False, "reason": "project_memory_disabled", "record": None}

    pol = policy or store_mod.load_memory_policy()
    budgets = pol.get("budgets", {})

    category = str(candidate.get("category") or "").strip()
    if category not in store_mod.ALLOWED_CATEGORIES:
        return {"admitted": False, "reason": "invalid_category", "record": None}

    evidence_class = str(candidate.get("evidenceClass") or "").strip()
    if evidence_class not in store_mod.ALLOWED_EVIDENCE_CLASSES:
        return {"admitted": False, "reason": "invalid_evidence_class", "record": None}
    if evidence_class == "UNVERIFIED_CANDIDATE":
        return {"admitted": False, "reason": "unverified_candidate_blocked", "record": None}

    receipt_ids = [
        str(r).strip()
        for r in candidate.get("sourceReceiptIds", [])
        if isinstance(r, str) and r.strip()
    ]

    # Category-specific evidence sufficiency rules.
    if category == "User-Approved Preferences" and evidence_class != "USER_APPROVED":
        return {"admitted": False, "reason": "preferences_require_user_approval", "record": None}
    if category == "Verified Solutions" and evidence_class == "VERIFIED_RUNTIME" and not receipt_ids:
        return {"admitted": False, "reason": "verified_solution_missing_receipt", "record": None}
    if category == "Verified Solutions" and evidence_class not in ("VERIFIED_RUNTIME", "USER_APPROVED"):
        return {"admitted": False, "reason": "verified_solution_insufficient_evidence", "record": None}
    if category == "Known Failure Patterns" and evidence_class not in ("OBSERVED_FAILURE", "VERIFIED_RUNTIME", "USER_APPROVED"):
        return {"admitted": False, "reason": "failure_pattern_insufficient_evidence", "record": None}

    raw_title = _clean_single_line(str(candidate.get("title") or ""))
    raw_summary = _clean_single_line(str(candidate.get("summary") or ""))
    if len(raw_title) < 4 or len(raw_summary) < 12:
        return {"admitted": False, "reason": "insufficient_detail", "record": None}

    combined = f"{raw_title}\n{raw_summary}"
    safety_err = inspect_safety(combined, pol)
    if safety_err:
        return {"admitted": False, "reason": safety_err, "record": None}

    title = _truncate_utf8(raw_title, int(budgets.get("max_title_bytes", 120)))
    summary = _truncate_utf8(raw_summary, int(budgets.get("max_summary_bytes", 500)))

    # Double-check after sanitization/truncation so no partial secrets leak.
    title = receipts_mod.sanitize_output(title, max_bytes=int(budgets.get("max_title_bytes", 120)))
    summary = receipts_mod.sanitize_output(summary, max_bytes=int(budgets.get("max_summary_bytes", 500)))
    if "[REDACTED" in title or "[REDACTED" in summary:
        return {"admitted": False, "reason": "rejected_redacted_secret", "record": None}

    rel_paths = _normalize_workspace_relative_paths(
        candidate.get("paths"),
        identity.canonical_roots,
        max_paths=int(budgets.get("max_paths_per_record", 10)),
    )
    tags = [
        _clean_single_line(str(t)).lower()[:40]
        for t in candidate.get("tags", [])
        if _clean_single_line(str(t)) and not inspect_safety(str(t), pol)
    ][: int(budgets.get("max_tags_per_record", 8))]

    record_payload = {
        "category": category,
        "title": title,
        "summary": summary,
        "tags": tags,
        "paths": rel_paths,
        "evidenceClass": evidence_class,
        "evidenceStrength": str(candidate.get("evidenceStrength") or store_mod.derive_evidence_strength(evidence_class)),
        "status": "ACTIVE",
        "conflictKey": str(candidate.get("conflictKey") or "").strip(),
        "supersedeOnConflict": bool(candidate.get("supersedeOnConflict", False)),
        "sourceConversationId": candidate.get("sourceConversationId"),
        "sourceTaskId": candidate.get("sourceTaskId"),
        "sourceReceiptIds": receipt_ids,
        "sourceFingerprint": candidate.get("sourceFingerprint"),
    }

    res = store_mod.upsert_record(
        identity,
        record_payload,
        max_records_per_project=int(budgets.get("max_records_per_project", 500)),
        max_db_bytes=int(budgets.get("max_db_bytes", 10485760)),
        memory_root=memory_root,
    )
    action = res["action"]
    if action in ("inserted", "deduplicated", "conflicted"):
        return {"admitted": True, "action": action, "reason": action, "record": res["record"]}
    return {"admitted": False, "action": action, "reason": action, "record": None}


def extract_explicit_user_candidates(
    prompt: str,
    *,
    conversation_id: str | None = None,
    task_id: str | None = None,
    max_summary_bytes: int = 500,
) -> list[dict[str, Any]]:
    """Extract only line-anchored explicit user-approved directives, excluding task instructions."""
    if not prompt or not prompt.strip():
        return []
    found: list[dict[str, Any]] = []
    seen_norm: set[str] = set()
    for raw_line in prompt.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        for pattern, category in _EXPLICIT_USER_DIRECTIVES:
            match = pattern.match(line)
            if not match:
                continue
            cleaned = _clean_single_line(match.group(1))
            # Strip any trailing imperative task clauses after sentence boundary; keep clean preference only.
            cleaned = _TRAILING_TASK_CLAUSE_RE.sub("", cleaned).strip()
            if len(cleaned) < 12 or _PROMPT_META_NOISE_RE.search(cleaned):
                continue
            # Reject oversized directives instead of truncating prose mid-thought.
            if len(cleaned.encode("utf-8")) > max_summary_bytes:
                continue
            tokens = [tok.strip(".,;:!?\"'()[]{}`") for tok in cleaned.lower().split()]
            norm_key = " ".join(tok for tok in tokens if tok)
            if not norm_key or norm_key in seen_norm:
                continue
            seen_norm.add(norm_key)
            topic_hash = hashlib.sha256(norm_key.encode("utf-8")).hexdigest()[:12]
            rel_paths = [m.group(1) for m in _REL_PATH_RE.finditer(cleaned)][:5]
            found.append({
                "category": category,
                "title": _truncate_utf8(cleaned, 110),
                "summary": cleaned,
                "tags": ["user-approved", category.lower().replace(" ", "-")],
                "paths": rel_paths,
                "evidenceClass": "USER_APPROVED",
                "evidenceStrength": store_mod.derive_evidence_strength("USER_APPROVED"),
                "conflictKey": f"user:{category}:{topic_hash}",
                "supersedeOnConflict": False,
                "sourceConversationId": conversation_id,
                "sourceTaskId": task_id,
                "sourceReceiptIds": [],
            })
            if len(found) >= 2:
                return found
    return found


def _extract_first_failure_snippet(output_summary: str) -> str:
    """Extract a concise, sanitized failure assertion/line from a receipt output summary."""
    if not output_summary:
        return ""
    for line in output_summary.splitlines():
        m = _FAIL_LINE_RE.search(line)
        if m:
            snippet = _clean_single_line(m.group(0))
            sanitized = receipts_mod.sanitize_output(snippet, max_bytes=110)
            return sanitized
    return ""


def _build_component_scope_hash(sensor_id: str, rel_paths: list[str], cmd_preview: str, extra: str = "") -> str:
    """Build deterministic conflictKey scope hash tied to component, sensor, and command target."""
    norm_cmd = _clean_single_line(cmd_preview).lower()
    norm_paths = ",".join(sorted(p.replace("\\", "/").lower() for p in rel_paths))
    seed = f"{sensor_id.lower()}|{norm_paths}|{norm_cmd}|{extra.lower()}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def learn_from_task_completion(
    identity: store_mod.ProjectIdentity | None,
    *,
    is_active: bool,
    conversation_id: str,
    task_state: dict[str, Any],
    receipts: list[dict[str, Any]],
    workspace_stack: dict[str, Any] | None = None,
    explicit_candidates: list[dict[str, Any]] | None = None,
    policy: dict[str, Any] | None = None,
    memory_root: Path | str | None = None,
) -> dict[str, Any]:
    """Derive and admit durable verified or observed failure memories at terminal completion."""
    if not is_active or identity is None:
        return {"attempted": 0, "admitted": [], "rejected": []}

    terminal_outcome = str(task_state.get("terminalOutcome") or "")
    task_status = str(task_state.get("status") or "")
    if task_status == "CANCELLED" or terminal_outcome == "HARNESS_DEACTIVATED":
        return {"attempted": 0, "admitted": [], "rejected": [{"reason": "cancelled_task_never_learns"}]}

    pol = policy or store_mod.load_memory_policy()
    rules = pol.get("terminal_learning_rules", {})
    outcome_rule = rules.get(terminal_outcome, {})
    allow_verified = bool(outcome_rule.get("allow_verified_learning", False))
    allow_failure = bool(outcome_rule.get("allow_failure_pattern_learning", False))
    if not allow_verified and not allow_failure:
        return {"attempted": 0, "admitted": [], "rejected": []}

    task_id = str(task_state.get("taskId") or "")
    fingerprint = task_state.get("sourceFingerprint")
    candidates: list[dict[str, Any]] = []

    if allow_verified:
        sorted_receipts = sorted(
            (r for r in receipts if isinstance(r, dict)),
            key=lambda r: (int(r.get("completedAtNs") or 0), str(r.get("completedAt") or "")),
        )
        passing = [r for r in sorted_receipts if r.get("status") == "PASS"]
        if passing:
            latest_pass = passing[-1]
            sensor_id = str(latest_pass.get("sensorId") or "validation")
            cmd_preview = _clean_single_line(str(latest_pass.get("command") or ""))
            pass_rid = str(latest_pass.get("receiptId") or "")
            counts = latest_pass.get("testCounts") or latest_pass.get("parsedCounts") or {}
            count_note = ""
            if isinstance(counts, dict) and counts.get("total"):
                count_note = f"{counts.get('passed', 0)}/{counts.get('total', 0)} passed"

            raw_components = list(task_state.get("modifiedFiles") or []) + list(latest_pass.get("targetScope") or [])
            comp_rel = _normalize_workspace_relative_paths(raw_components, identity.canonical_roots, max_paths=5)
            cmd_paths = [m.group(1) for m in _REL_PATH_RE.finditer(cmd_preview)]
            rel_paths = _normalize_workspace_relative_paths([*comp_rel, *cmd_paths], identity.canonical_roots, max_paths=5)

            # Check for strictly evidenced FAIL -> component edit -> PASS remediation sequence.
            prior_fails = [
                r for r in sorted_receipts
                if r.get("status") == "FAIL"
                and (
                    (int(r.get("completedAtNs") or 0) <= int(latest_pass.get("completedAtNs") or 0))
                    if (r.get("completedAtNs") and latest_pass.get("completedAtNs"))
                    else sorted_receipts.index(r) < sorted_receipts.index(latest_pass)
                )
            ]

            langs = [str(x) for x in (workspace_stack.get("stacks") or workspace_stack.get("languages") or [])[:3]] if isinstance(workspace_stack, dict) else []
            stack_note = f"; stack={','.join(langs)}" if langs else ""

            if prior_fails and comp_rel:
                fail_r = prior_fails[-1]
                fail_sensor = str(fail_r.get("sensorId") or sensor_id)
                fail_class = str(fail_r.get("failureClassification") or "validation_failure")
                fail_counts = fail_r.get("testCounts") or fail_r.get("parsedCounts") or {}
                fail_cnt_str = (
                    f"{fail_counts.get('failed', 0)}/{fail_counts.get('total', 0)} failed"
                    if isinstance(fail_counts, dict) and fail_counts.get("total")
                    else f"exitCode={fail_r.get('exitCode')}"
                )
                fail_snip = _extract_first_failure_snippet(str(fail_r.get("outputSummary") or ""))
                if fail_snip:
                    fail_snip = _truncate_utf8(fail_snip, 72)
                fail_detail = f"{fail_class}; {fail_cnt_str}" + (f"; {fail_snip}" if fail_snip else "")
                comp_label = ", ".join(comp_rel[:3])
                pass_label = count_note or f"exitCode={latest_pass.get('exitCode')}"
                receipt_refs = [rid for rid in (str(fail_r.get("receiptId") or ""), pass_rid) if rid]
                scope_hash = _build_component_scope_hash(sensor_id, comp_rel, cmd_preview, fail_class)

                raw_edits = [str(e).strip() for e in (task_state.get("editSummaries") or []) if str(e).strip()]
                safe_edits: list[str] = []
                for ed in raw_edits[:2]:
                    if inspect_safety(ed, pol) is None:
                        safe_edits.append(_truncate_utf8(_clean_single_line(ed), 110))
                correction_text = "; ".join(safe_edits) if safe_edits else f"validated edit to {comp_label}"
                conditions_suffix = f"Conditions: sensor={sensor_id}{stack_note}."
                max_sum = int(pol.get("budgets", {}).get("max_summary_bytes", 500))
                body_prefix = (
                    f"Failure: {fail_sensor} ({fail_detail}). "
                    f"Component: {comp_label}. "
                    f"Fix: {correction_text} (verified via {sensor_id}: `{_truncate_utf8(cmd_preview, 68)}`, "
                    f"{pass_label}, receipt={pass_rid}). "
                )
                rem_budget = max_sum - len(conditions_suffix.encode("utf-8")) - 2
                if rem_budget >= 60 and len(body_prefix.encode("utf-8")) > rem_budget:
                    body_prefix = _truncate_utf8(body_prefix, rem_budget) + " "
                compact_summary = f"{body_prefix}{conditions_suffix}"

                candidates.append({
                    "category": "Verified Solutions",
                    "title": _truncate_utf8(f"Verified remediation in {comp_rel[0]} ({sensor_id})", 110),
                    "summary": compact_summary,
                    "tags": ["verified-remediation", sensor_id, *langs],
                    "paths": rel_paths,
                    "evidenceClass": "VERIFIED_RUNTIME",
                    "evidenceStrength": store_mod.derive_evidence_strength("VERIFIED_RUNTIME"),
                    "conflictKey": f"remediation:{sensor_id}:{scope_hash}",
                    "supersedeOnConflict": True,
                    "sourceConversationId": conversation_id,
                    "sourceTaskId": task_id,
                    "sourceReceiptIds": receipt_refs,
                    "sourceFingerprint": fingerprint,
                })
            else:
                # Without prior failure + modified component, record ONLY verified validation observation.
                obs_scope = ", ".join(rel_paths[:3]) if rel_paths else "workspace"
                pass_label = f" ({count_note})" if count_note else ""
                cmd_hash = _build_component_scope_hash(sensor_id, rel_paths, cmd_preview)
                candidates.append({
                    "category": "Project Facts",
                    "title": _truncate_utf8(f"Verified validation check ({sensor_id}): {obs_scope}", 110),
                    "summary": (
                        f"Validation command `{_truncate_utf8(cmd_preview, 96)}` succeeded via {sensor_id}"
                        f"{pass_label} targeting {obs_scope} (receipt={pass_rid}). "
                        f"Conditions: sensor={sensor_id}{stack_note}."
                    ),
                    "tags": ["validation-observation", sensor_id, *langs],
                    "paths": rel_paths,
                    "evidenceClass": "VERIFIED_RUNTIME",
                    "evidenceStrength": store_mod.derive_evidence_strength("VERIFIED_RUNTIME"),
                    "conflictKey": f"validation_obs:{sensor_id}:{cmd_hash}",
                    "supersedeOnConflict": True,
                    "sourceConversationId": conversation_id,
                    "sourceTaskId": task_id,
                    "sourceReceiptIds": [pass_rid] if pass_rid else [],
                    "sourceFingerprint": fingerprint,
                })

        # 2. Verified stack / toolchain fact when detectable and clean.
        raw_stacks = (
            (workspace_stack.get("stacks") or workspace_stack.get("languages") or [])
            if isinstance(workspace_stack, dict)
            else []
        )
        if raw_stacks and passing:
            langs = [str(x) for x in raw_stacks[:4]]
            runners = [str(x) for x in (workspace_stack.get("testRunners") or [])[:4]]
            if not runners and sensor_id:
                runners = [sensor_id]
            if langs:
                candidates.append({
                    "category": "Project Facts",
                    "title": f"Verified project stack: {', '.join(langs)}",
                    "summary": (
                        f"Project uses {', '.join(langs)}"
                        + (f" with test runners {', '.join(runners)}" if runners else "")
                        + " confirmed by runtime validation."
                    ),
                    "tags": [*langs, *runners],
                    "paths": [],
                    "evidenceClass": "VERIFIED_RUNTIME",
                    "evidenceStrength": store_mod.derive_evidence_strength("VERIFIED_RUNTIME"),
                    "conflictKey": "fact:project_stack",
                    "supersedeOnConflict": True,
                    "sourceConversationId": conversation_id,
                    "sourceTaskId": task_id,
                    "sourceReceiptIds": [str(passing[-1].get("receiptId"))],
                    "sourceFingerprint": fingerprint,
                })

        if explicit_candidates:
            candidates.extend(explicit_candidates)

    elif allow_failure:
        blocked_receipts = [
            r for r in receipts
            if isinstance(r, dict) and r.get("status") in ("BLOCKED", "FAIL")
        ]
        if terminal_outcome == "VALIDATION_BLOCKED" and blocked_receipts:
            for br in blocked_receipts[:2]:
                sensor_id = str(br.get("sensorId") or "tool")
                fclass = str(br.get("failureClassification") or "missing_dependency_or_tool")
                cmd_preview = _clean_single_line(str(br.get("command") or ""))
                candidates.append({
                    "category": "Environment Constraints",
                    "title": f"Blocked validation sensor {sensor_id} ({fclass})",
                    "summary": f"Sensor {sensor_id} (`{_truncate_utf8(cmd_preview, 80)}`) failed with {fclass} (exitCode={br.get('exitCode')}). Re-verify tool availability before relying on {sensor_id}.",
                    "tags": ["blocked", sensor_id, fclass],
                    "paths": [],
                    "evidenceClass": "OBSERVED_FAILURE",
                    "evidenceStrength": store_mod.derive_evidence_strength("OBSERVED_FAILURE"),
                    "conflictKey": f"env_block:{sensor_id}:{fclass}",
                    "supersedeOnConflict": True,
                    "sourceConversationId": conversation_id,
                    "sourceTaskId": task_id,
                    "sourceReceiptIds": [str(br.get("receiptId"))],
                    "sourceFingerprint": fingerprint,
                })
        elif terminal_outcome in (
            "CORRECTION_BUDGET_EXHAUSTED",
            "NO_PROGRESS_REPEATED_FAILURE",
            "RETRY_BUDGET_EXHAUSTED",
        ):
            last_sig = _clean_single_line(str(task_state.get("lastFailureSignature") or "repeated_failure"))
            fail_r = blocked_receipts[-1] if blocked_receipts else None
            sensor_id = str(fail_r.get("sensorId")) if fail_r else "validation"
            r_ids = [str(fail_r.get("receiptId"))] if fail_r and fail_r.get("receiptId") else []
            candidates.append({
                "category": "Known Failure Patterns",
                "title": f"Escalated failure pattern: {_truncate_utf8(last_sig, 70)}",
                "summary": f"Task escalated after correction budget exhaustion on {sensor_id} (signature: {last_sig}). Check root cause or requirement consistency before retrying.",
                "tags": ["failure-pattern", sensor_id],
                "paths": [],
                "evidenceClass": "OBSERVED_FAILURE",
                "evidenceStrength": store_mod.derive_evidence_strength("OBSERVED_FAILURE"),
                "conflictKey": f"failure_pattern:{sensor_id}:{hashlib.sha256(last_sig.encode('utf-8')).hexdigest()[:12]}",
                "supersedeOnConflict": True,
                "sourceConversationId": conversation_id,
                "sourceTaskId": task_id,
                "sourceReceiptIds": r_ids,
                "sourceFingerprint": fingerprint,
            })

    max_per_task = int(pol.get("budgets", {}).get("max_candidates_per_task", 3))
    admitted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for cand in candidates[:max_per_task]:
        outcome = admit_candidate(
            identity,
            cand,
            is_active=is_active,
            policy=pol,
            memory_root=memory_root,
        )
        if outcome["admitted"]:
            admitted.append(outcome)
        else:
            rejected.append({"reason": outcome["reason"], "title": cand.get("title")})

    return {
        "attempted": min(len(candidates), max_per_task),
        "admitted": admitted,
        "rejected": rejected,
    }
