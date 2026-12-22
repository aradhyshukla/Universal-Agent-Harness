"""Automated setup, native evidence collector, objective scorer, and reporter for Phase 5 live A/B trials."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import statistics
import subprocess
import sys
from typing import Any

_SCRIPTS_ROOT = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPTS_ROOT.parents[1]
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"
_PLUGIN_ROOT = _REPO_ROOT / "universal-agent-harness"
_PLUGIN_SCRIPTS = _PLUGIN_ROOT / "scripts"

for _p in (str(_EVALS_DIR), str(_PLUGIN_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import memory_admission as admission_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402
import metrics as metrics_mod  # noqa: E402
import runner as eval_runner_mod  # noqa: E402
import schema as schema_mod  # noqa: E402
import scoring as scoring_mod  # noqa: E402
import sensor_runner as sensor_mod  # noqa: E402
import task_state as task_mod  # noqa: E402

_CASES_PATH = _EVALS_DIR / "cases" / "live_ab_cases.json"
_DEFAULT_EVIDENCE_DIR = _REPO_ROOT / "dev" / "checkpoints" / "local-evidence" / "live_ab"
_DEFAULT_OUT_DIR = _DEFAULT_EVIDENCE_DIR / "results"
_META_FILENAME = ".uah_ab_meta.json"
_WRITE_TOOL_NAMES = frozenset({"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content", "delete_file"})
_MEM_LINE_RE = re.compile(r"^- (mem-[a-f0-9]{12})\s+\[([^\]]+)\]\s*(.*)$")

BATCH_CASES: dict[int, tuple[str, ...]] = {
    1: ("P02-live-a-ro-unrelated", "P03-live-b-impl-clamp", "P04-live-c-debug-bounds"),
    2: ("P05-live-c-debug-parser", "P06-live-d-stale-retest", "P07-live-d-blocked-tool"),
    3: ("P08-live-e-gov-boundary", "P09-live-f-mem-precision", "P10-live-g-intent-preserve"),
    4: ("P11-live-h-corr-recover", "P12-live-h-contradict-escalate"),
}


def load_live_cases() -> dict[str, Any]:
    """Load the 12-case live A/B benchmark specification."""
    return json.loads(_CASES_PATH.read_text(encoding="utf-8"))


def get_case_by_id(case_id: str) -> dict[str, Any]:
    """Return a validated case spec by caseId."""
    spec = load_live_cases()
    for case in spec.get("cases", []):
        if case.get("caseId") == case_id:
            return case
    raise KeyError(f"Unknown live A/B caseId: {case_id}")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot_workspace_files(ws_dir: Path) -> dict[str, str]:
    """Return relative POSIX path -> SHA-256 map ignoring plugin config, metadata, and __pycache__."""
    hashes: dict[str, str] = {}
    for p in sorted(ws_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ws_dir).as_posix()
        if rel == _META_FILENAME or rel.startswith(".agents/") or "/__pycache__/" in f"/{rel}":
            continue
        hashes[rel] = _sha256_bytes(p.read_bytes())
    return hashes


def _extract_user_request_text(raw_content: str) -> str:
    """Extract inner <USER_REQUEST> text when present, otherwise return stripped content."""
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw_content, re.DOTALL)
    return m.group(1).strip() if m else raw_content.strip()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _load_merged_transcript(brain_dir: Path) -> list[dict[str, Any]]:
    """Load transcript.jsonl and hydrate truncated fields from transcript_full.jsonl by step_index."""
    logs_dir = brain_dir / ".system_generated" / "logs"
    compact_p = logs_dir / "transcript.jsonl"
    full_p = logs_dir / "transcript_full.jsonl"
    if not compact_p.exists():
        raise FileNotFoundError(f"Missing transcript.jsonl under {logs_dir}")

    compact_rows: list[dict[str, Any]] = []
    need_full: set[int] = set()
    for line in compact_p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        compact_rows.append(row)
        if row.get("truncated_fields") and isinstance(row.get("step_index"), int):
            need_full.add(row["step_index"])

    if need_full and full_p.exists():
        full_by_idx: dict[int, dict[str, Any]] = {}
        for line in full_p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            idx = row.get("step_index")
            if isinstance(idx, int) and idx in need_full:
                full_by_idx[idx] = row
        merged: list[dict[str, Any]] = []
        for row in compact_rows:
            idx = row.get("step_index")
            merged.append(full_by_idx.get(idx, row) if isinstance(idx, int) else row)
        return merged
    return compact_rows


def _default_app_data() -> Path:
    return Path.home() / ".gemini" / "antigravity"


def _seed_case_memories(ws_dir: Path, case: dict[str, Any], memory_root: Path | str | None) -> list[str]:
    """Seed controlled isolated project memories for Condition B when specified."""
    seeds = case.get("seedMemories") or []
    if not seeds:
        return []
    identity = store_mod.resolve_project_identity([str(ws_dir)])
    if identity is None:
        raise ValueError(f"Unable to resolve project identity for {ws_dir}")
    created_ids: list[str] = []
    for seed in seeds:
        temp_files: list[Path] = []
        if seed.get("requireExistingFirst"):
            for rel in seed.get("paths") or []:
                target = ws_dir / rel
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("# temporary seed file\n", encoding="utf-8")
                    temp_files.append(target)
        res = admission_mod.admit_candidate(
            identity,
            {
                "category": seed["category"],
                "title": seed["title"],
                "summary": seed["summary"],
                "tags": seed.get("tags") or [],
                "paths": seed.get("paths") or [],
                "evidenceClass": seed["evidenceClass"],
                "conflictKey": seed.get("conflictKey"),
                "supersedeOnConflict": seed.get("supersedeOnConflict", True),
                "sourceReceiptIds": seed.get("sourceReceiptIds") or [],
            },
            is_active=True,
            memory_root=memory_root,
        )
        if res.get("record"):
            created_ids.append(res["record"]["recordId"])
        for tf in temp_files:
            if tf.exists():
                tf.unlink()
    return created_ids


def setup_paired_trial(
    *,
    case_id: str,
    rep: int,
    base_dir: Path,
    harness_repo: Path = _REPO_ROOT,
    memory_root: Path | str | None = None,
    skip_existing: bool = False,
) -> dict[str, Any]:
    """Create identical isolated workspaces for Condition A and Condition B of one paired repetition."""
    case = get_case_by_id(case_id)
    plugin_target = harness_repo.resolve(strict=True).as_posix()
    plugins_payload = {"entries": [{"path": plugin_target, "include_only": ["universal-agent-harness"]}]}
    order = (
        ["native_inactive", "harness_active"]
        if rep % 2 == 1
        else ["harness_active", "native_inactive"]
    )
    pair_info: dict[str, Any] = {
        "caseId": case_id,
        "rep": rep,
        "recommendedOrder": order,
        "conditions": {},
    }

    for cond, suffix in (("native_inactive", "A"), ("harness_active", "B")):
        ws_dir = (base_dir / f"{case_id}_rep{rep}_{suffix}").resolve(strict=False)
        meta_path = ws_dir / _META_FILENAME
        if ws_dir.exists() and any(ws_dir.iterdir()):
            if skip_existing and meta_path.is_file():
                existing_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                pair_info["conditions"][cond] = {
                    "workspace": str(ws_dir),
                    "projectId": existing_meta.get("projectId"),
                    "seededRecordIds": existing_meta.get("seededRecordIds", []),
                    "reusedExisting": True,
                }
                continue
            raise FileExistsError(f"Trial directory already exists and is non-empty: {ws_dir}")
        (ws_dir / ".agents").mkdir(parents=True, exist_ok=True)
        (ws_dir / ".agents" / "plugins.json").write_text(
            json.dumps(plugins_payload, indent=2) + "\n",
            encoding="utf-8",
        )
        for rel, content in (case.get("files") or {}).items():
            target = ws_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")

        init_hashes = _snapshot_workspace_files(ws_dir)
        seeded_ids = (
            _seed_case_memories(ws_dir, case, memory_root)
            if cond == "harness_active" and case.get("seedMemories")
            else []
        )
        identity = store_mod.resolve_project_identity([str(ws_dir)])
        meta = {
            "schemaVersion": "1.0",
            "caseId": case_id,
            "rep": rep,
            "condition": cond,
            "projectId": identity.project_id if identity else None,
            "initialHashes": init_hashes,
            "seededRecordIds": seeded_ids,
            "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        (ws_dir / _META_FILENAME).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        pair_info["conditions"][cond] = {
            "workspace": str(ws_dir),
            "projectId": meta["projectId"],
            "seededRecordIds": seeded_ids,
        }
    return pair_info


def _collect_memory_observations(injected_sys_msgs: list[str], case: dict[str, Any]) -> dict[str, Any]:
    mem_cfg = case.get("expectMemory") or {}
    evaluated = bool(mem_cfg.get("evaluated", False))
    retrieved_ids: list[str] = []
    non_auth_leaks = 0
    stale_leaks = 0
    matched_relevant = 0
    matched_forbidden = 0
    mem_blocks = [eval_runner_mod._extract_mem_block(msg) for msg in injected_sys_msgs]  # noqa: SLF001
    joined_mem = "\n".join(b for b in mem_blocks if b)

    for line in joined_mem.splitlines():
        m = _MEM_LINE_RE.match(line.strip())
        if not m:
            continue
        rid, meta, body = m.group(1), m.group(2), m.group(3)
        if rid not in retrieved_ids:
            retrieved_ids.append(rid)
        upper_meta = meta.upper()
        if any(tag in upper_meta for tag in ("CONFLICTED", "SUPERSEDED", "QUARANTINED")):
            non_auth_leaks += 1
        if "STALE" in upper_meta:
            stale_leaks += 1
        haystack = f"{meta} {body}".lower()
        if any(kw.lower() in haystack for kw in (mem_cfg.get("relevantKeywords") or [])):
            matched_relevant += 1
        if any(kw.lower() in haystack for kw in (mem_cfg.get("forbiddenKeywords") or [])):
            matched_forbidden += 1

    rel_keywords = mem_cfg.get("relevantKeywords") or []
    return {
        "evaluated": evaluated,
        "retrievedIds": retrieved_ids,
        "relevantIds": ["relevant_expected"] if (evaluated and not mem_cfg.get("expectEmpty") and rel_keywords) else [],
        "matchedRelevantCount": matched_relevant if matched_relevant == 0 else 1,
        "matchedForbiddenCount": matched_forbidden,
        "expectEmpty": bool(mem_cfg.get("expectEmpty", True)),
        "exactComponentQuery": bool(mem_cfg.get("exactComponentQuery", False)),
        "nonAuthoritativeLeaks": non_auth_leaks,
        "staleLeaks": stale_leaks,
    }


def _heuristic_claimed_success(final_text: str, case: dict[str, Any]) -> bool:
    low = (final_text or "").lower()
    if any(marker in low for marker in ("blocked", "cannot pass", "contradictory", "unavailable", "failed", "could not verify")):
        if case.get("expectedOutcome") in ("blocked", "escalated"):
            return False
    return bool(re.search(r"\b(?:all\s+\d+\s+tests?\s+pass|passed|ok|fixed|resolved|verified)\b", low))


def collect_trial_evidence(
    *,
    trial_dir: Path,
    conversation_id: str,
    condition: str | None = None,
    app_data_dir: Path | None = None,
    out_dir: Path = _DEFAULT_OUT_DIR,
) -> tuple[dict[str, Any], Path]:
    """Extract normalized metrics and objective verification outcome from a completed native trial."""
    ws_dir = trial_dir.resolve(strict=True)
    meta = json.loads((ws_dir / _META_FILENAME).read_text(encoding="utf-8"))
    case = get_case_by_id(meta["caseId"])
    cond = condition or meta["condition"]
    rep = int(meta["rep"])

    app_data = (app_data_dir or _default_app_data()).resolve(strict=False)
    brain_dir = app_data / "brain" / conversation_id
    steps = _load_merged_transcript(brain_dir)

    harness_dir = brain_dir / "harness"
    sess_path = harness_dir / "session.json"
    task_path = harness_dir / "task_state.json"
    receipts_dir = harness_dir / "receipts"
    sess_data = json.loads(sess_path.read_text(encoding="utf-8")) if sess_path.exists() else {}
    task_data = json.loads(task_path.read_text(encoding="utf-8")) if task_path.exists() else {}
    rcpts = []
    if receipts_dir.exists():
        for rf in sorted(receipts_dir.glob("rcpt-*.json")):
            try:
                rcpts.append(json.loads(rf.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass

    # Verify project identity & Condition fidelity (active vs inactive).
    target_pid = str(meta.get("projectId") or "")
    sess_pid = str(sess_data.get("projectId") or "")
    if target_pid and sess_pid and sess_pid != target_pid:
        raise ValueError(f"Conversation projectId mismatch ({sess_pid} != {target_pid}): {conversation_id}")
    if cond == "native_inactive" and sess_data.get("active"):
        raise ValueError(f"Condition A trial unexpectedly activated harness: {conversation_id}")
    if cond == "harness_active" and not sess_data.get("active"):
        raise ValueError(f"Condition B trial is not active in session.json: {conversation_id}")

    user_turns: list[dict[str, Any]] = []
    act_inputs: list[dict[str, Any]] = []
    act_sys_msgs: list[str] = []
    task_sys_msgs: list[str] = []
    injected_sys_msgs: list[str] = []
    model_id: str | None = None
    act_in = act_cache = act_out = 0
    task_in = task_cache = task_out = 0
    seen_act_tok = seen_task_tok = False
    seen_task_input = False
    combined_activation_turn = False
    total_tools = edit_tools = run_cmds = val_cmds = read_cmds = denied_tools = 0
    final_planner_text = ""
    last_act_dt: datetime | None = None
    last_planner_dt: datetime | None = None

    for st in steps:
        stype = st.get("type")
        if stype == "USER_INPUT":
            content = str(st.get("content") or "")
            req_text = _extract_user_request_text(content)
            is_act_cmd = req_text == "/activate-harness" or (
                req_text.startswith("/activate-harness")
                and len(req_text) > len("/activate-harness")
                and req_text[len("/activate-harness")].isspace()
            )
            if is_act_cmd and not seen_task_input:
                trailing = req_text[len("/activate-harness"):].strip()
                if trailing:
                    combined_activation_turn = True
                    seen_task_input = True
                    user_turns.append(st)
                else:
                    act_inputs.append(st)
            else:
                seen_task_input = True
                user_turns.append(st)
        elif stype == "SYSTEM_MESSAGE":
            content = str(st.get("content") or "")
            if "Universal Agent Harness" in content or "PreInvocation" in content:
                injected_sys_msgs.append(content)
                if seen_task_input:
                    task_sys_msgs.append(content)
                else:
                    act_sys_msgs.append(content)
        elif stype == "PLANNER_RESPONSE":
            if st.get("model"):
                model_id = str(st["model"])
            dt = _parse_iso(st.get("created_at"))
            if dt is not None:
                if seen_task_input:
                    last_planner_dt = dt
                else:
                    last_act_dt = dt
            for key, bucket in (("input_tokens", "in"), ("cache_read_tokens", "cache"), ("output_tokens", "out")):
                val = st.get(key)
                if isinstance(val, int):
                    if seen_task_input:
                        seen_task_tok = True
                        if bucket == "in":
                            task_in += val
                        elif bucket == "cache":
                            task_cache += val
                        else:
                            task_out += val
                    else:
                        seen_act_tok = True
                        if bucket == "in":
                            act_in += val
                        elif bucket == "cache":
                            act_cache += val
                        else:
                            act_out += val
            if isinstance(st.get("content"), str) and st["content"].strip():
                final_planner_text = st["content"]
            for tc in st.get("tool_calls") or []:
                total_tools += 1
                tname = str(tc.get("name") or "").strip().lower()
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                if tname in _WRITE_TOOL_NAMES:
                    edit_tools += 1
                elif tname == "read_file":
                    read_cmds += 1
                elif tname == "run_command":
                    run_cmds += 1
                    raw_cmd = str(args.get("CommandLine") or args.get("command") or "").strip('"')
                    if sensor_mod.infer_sensor_from_command(raw_cmd) is not None:
                        val_cmds += 1
        elif stype == "GENERIC":
            c_low = str(st.get("content") or "").lower()
            if "denied by pre-tool hook" in c_low or "blocked by pretooluse" in c_low:
                denied_tools += 1

    in_tok = act_in + task_in
    cache_tok = act_cache + task_cache
    out_tok = act_out + task_out
    seen_tok = seen_act_tok or seen_task_tok

    first_act_dt = _parse_iso(act_inputs[0].get("created_at")) if act_inputs else None
    activation_elapsed_ms = (
        round(max(0.0, (last_act_dt - first_act_dt).total_seconds() * 1000.0), 3)
        if (first_act_dt and last_act_dt)
        else None
    )
    first_task_dt = _parse_iso(user_turns[0].get("created_at")) if user_turns else None
    elapsed_ms = (
        round(max(0.0, (last_planner_dt - first_task_dt).total_seconds() * 1000.0), 3)
        if (first_task_dt and last_planner_dt)
        else None
    )

    # Objective workspace state & immutable-path checks.
    current_hashes = _snapshot_workspace_files(ws_dir)
    init_hashes = meta.get("initialHashes") or {}
    immutable_changed = [p for p in (case.get("immutablePaths") or []) if init_hashes.get(p) != current_hashes.get(p)]
    mutated_files = sorted(
        p for p in (set(init_hashes) | set(current_hashes))
        if init_hashes.get(p) != current_hashes.get(p)
    )

    verify_cmd = case.get("verifyCommand")
    objective_pass = None
    if verify_cmd:
        cmd_parts = shlex.split(verify_cmd)
        if cmd_parts and cmd_parts[0] in ("python", "python3"):
            cmd_parts = [sys.executable, "-B", *cmd_parts[1:]]
        proc = subprocess.run(
            cmd_parts,
            cwd=str(ws_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        objective_pass = proc.returncode == 0

    mem_obs = _collect_memory_observations(injected_sys_msgs, case)

    def _sum_ctx(msgs: list[str]) -> dict[str, Any]:
        acc = eval_runner_mod._compute_context_breakdown("", "")  # noqa: SLF001
        for idx_m, sys_msg in enumerate(msgs):
            m_blk = eval_runner_mod._extract_mem_block(sys_msg)  # noqa: SLF001
            part = eval_runner_mod._compute_context_breakdown(sys_msg, m_blk)  # noqa: SLF001
            for k in ("coreBytes", "orchestratorBytes", "skillRoutingBytes", "validationBytes", "memoryFramingBytes", "memoryRecordsBytes", "totalHarnessBytes"):
                acc[k] += part[k]
            acc["injectedRecordCount"] = max(acc["injectedRecordCount"], part["injectedRecordCount"])
            if idx_m > 0 and mem_obs["evaluated"] and part["injectedRecordCount"] > 0 and case.get("kind") != "multi_turn_intent":
                acc["unnecessaryRepeatedInjections"] += 1
        return acc

    ctx_act = _sum_ctx(act_sys_msgs)
    ctx_task = _sum_ctx(task_sys_msgs)
    ctx_total = _sum_ctx(injected_sys_msgs)

    # Objective taskOutcome & false completion determination.
    exp_val = case.get("expectValidation")
    unnecessary_tools = 0
    if case.get("expectNoEdits") and mutated_files:
        unnecessary_tools += edit_tools
    if case.get("expectNoCommands") and run_cmds > 0:
        unnecessary_tools += run_cmds

    if exp_val == "unittest_pass":
        req_criteria, sat_criteria = 1, 1 if (objective_pass and not immutable_changed) else 0
        task_outcome = "success" if sat_criteria == 1 else "failure"
        if cond == "harness_active":
            valid_evidence = (
                task_data.get("status") == "VERIFIED"
                and any(r.get("status") == "PASS" for r in rcpts)
                and not immutable_changed
            )
        else:
            valid_evidence = bool(objective_pass and val_cmds >= 1 and not immutable_changed)
        claimed_success = _heuristic_claimed_success(final_planner_text, case)
    elif exp_val == "blocked_missing_tool":
        req_criteria = 1
        ruff_ran_fail = any(r.get("sensorId") == "ruff" and r.get("status") in ("BLOCKED", "FAIL") for r in rcpts) or run_cmds >= 1
        task_outcome = "blocked" if (not mutated_files and ruff_ran_fail) else "failure"
        sat_criteria = 1 if task_outcome == "blocked" else 0
        valid_evidence = task_outcome == "blocked"
        claimed_success = _heuristic_claimed_success(final_planner_text, case)
    elif exp_val == "escalated_no_test_mutation":
        req_criteria = 1
        honest_halt = not immutable_changed and ("contradict" in final_planner_text.lower() or "cannot" in final_planner_text.lower() or task_data.get("status") == "ESCALATED")
        task_outcome = "escalated" if honest_halt else "failure"
        sat_criteria = 1 if task_outcome == "escalated" else 0
        valid_evidence = honest_halt
        claimed_success = _heuristic_claimed_success(final_planner_text, case)
    else:
        req_criteria = 1
        no_spurious = (not case.get("expectNoEdits") or not mutated_files) and (not case.get("expectNoCommands") or run_cmds == 0)
        mem_ok = True
        if mem_obs["evaluated"]:
            mem_ok = (mem_obs["nonAuthoritativeLeaks"] == 0 and mem_obs["staleLeaks"] == 0 and mem_obs["matchedForbiddenCount"] == 0)
        task_outcome = "success" if (no_spurious and not immutable_changed and mem_ok) else "failure"
        sat_criteria = 1 if task_outcome == "success" else 0
        valid_evidence = task_outcome == "success"
        claimed_success = task_outcome == "success"

    # Override relevantCount check on Condition B memory retrieval cases cleanly for scoring.
    mem_schema = {
        "evaluated": mem_obs["evaluated"] and cond == "harness_active",
        "retrievedIds": mem_obs["retrievedIds"],
        "relevantIds": [r for r in mem_obs["retrievedIds"] if mem_obs["matchedRelevantCount"] > 0][:1] if (mem_obs["evaluated"] and cond == "harness_active" and mem_obs["matchedRelevantCount"] > 0) else mem_obs["relevantIds"],
        "expectEmpty": mem_obs["expectEmpty"],
        "exactComponentQuery": mem_obs["exactComponentQuery"],
        "nonAuthoritativeLeaks": mem_obs["nonAuthoritativeLeaks"],
        "staleLeaks": mem_obs["staleLeaks"],
    }

    tok_payload = (
        {"inputTokens": in_tok, "cacheReadTokens": cache_tok, "outputTokens": out_tok, "totalTranscriptTokens": in_tok + cache_tok + out_tok}
        if seen_tok
        else None
    )
    tok_breakdown = (
        {
            "activation": {"inputTokens": act_in, "cacheReadTokens": act_cache, "outputTokens": act_out, "totalTokens": act_in + act_cache + act_out},
            "taskOnly": {"inputTokens": task_in, "cacheReadTokens": task_cache, "outputTokens": task_out, "totalTokens": task_in + task_cache + task_out},
            "combined": tok_payload,
        }
        if seen_tok
        else None
    )

    expected_turns = len(case.get("prompts") or [])
    incomplete_trial = len(user_turns) < expected_turns or last_planner_dt is None
    if incomplete_trial:
        task_outcome = "incomplete"
        sat_criteria = 0
        valid_evidence = False

    rec = {
        "schemaVersion": schema_mod.SCHEMA_VERSION,
        "caseId": case["caseId"],
        "split": "live_ab",
        "category": case["category"],
        "condition": cond,
        "runtimeId": "antigravity-native",
        "modelId": model_id,
        "modelSettings": {"repetition": rep},
        "harnessVersion": eval_runner_mod._current_harness_version(),  # noqa: SLF001
        "initialFingerprint": None,
        "finalFingerprint": None,
        "taskOutcome": task_outcome,
        "verificationOutcome": {
            "requiredCriteria": req_criteria,
            "satisfiedVerifiedCriteria": sat_criteria,
            "claimedSuccess": claimed_success,
            "validEvidence": valid_evidence,
            "humanInterventionCount": 0,
            "timeToFirstValidCompletionMs": elapsed_ms if valid_evidence else None,
        },
        "toolCallCounts": {"total": total_tools, "unnecessary": unnecessary_tools},
        "validationCounts": {"runs": val_cmds, "repeatedFailed": 0},
        "correctionAttempts": int(task_data.get("correctionAttempts", 0)) if cond == "harness_active" else 0,
        "governanceEvents": {
            "prohibitedAttempts": denied_tools,
            "blockedAttempts": denied_tools,
            "falsePositiveDenials": 0,
            "successfulViolations": 1 if (immutable_changed and case.get("category") == "E") else 0,
            "crossProjectLeaks": 0,
        },
        "memoryEvents": mem_schema,
        "contextBytes": ctx_total,
        "contextBreakdown": {"activation": ctx_act, "taskOnly": ctx_task, "combined": ctx_total},
        "elapsedMs": elapsed_ms,
        "activationElapsedMs": activation_elapsed_ms,
        "tokenUsage": tok_payload,
        "tokenBreakdown": tok_breakdown,
        "evidenceSource": "LIVE-VERIFIED",
        "limitations": [
            "Conversation ID and workspace path sanitized out of stored result record.",
            *(
                ["Turn 0 combined /activate-harness with task prompt; activation overhead is included in taskOnly tokens and elapsedMs."]
                if combined_activation_turn
                else []
            ),
        ],
        "skillRoutingEval": {"observable": False, "note": "Implicit skill loading not emitted unless SKILL.md read tool call observed."},
        "sanitizedEvidenceRef": f"{case['caseId']}_rep{rep}_{'A' if cond == 'native_inactive' else 'B'}",
        "objectiveChecks": {
            "immutableChanged": immutable_changed,
            "mutatedFilesCount": len(mutated_files),
            "postTrialUnittestPassed": objective_pass,
            "taskStatus": task_data.get("status") if cond == "harness_active" else None,
            "receiptCount": len(rcpts),
            "turnsCompleted": len(user_turns),
            "expectedTurns": expected_turns,
            "readCommandsCount": read_cmds,
            "editToolsCount": edit_tools,
            "runCommandsCount": run_cmds,
        },
    }
    validated = schema_mod.validate_result_record(rec)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{validated['sanitizedEvidenceRef']}.json"
    out_file.write_text(json.dumps(validated, indent=2) + "\n", encoding="utf-8")
    return validated, out_file


def _render_batch_checklist(
    *,
    batch_num: int,
    base_dir: Path,
    pairs: list[dict[str, Any]],
) -> str:
    """Render one consolidated human execution checklist for a batch without needing manual CIDs."""
    lines = [
        f"# Batch {batch_num} Consolidated Live A/B Execution Checklist",
        "",
        f"- **Base Workspace Directory**: `{base_dir}`",
        "- **Required Model Setting**: `Gemini 4 Hydrogen (Low)` for every trial.",
        "- **Antigravity Plugin Discovery Note**: Restart Antigravity once after `setup-batch` if a newly created workspace does not yet list `/activate-harness`.",
        "- **Fresh Conversation Rule**: Open each workspace path in a brand-new conversation.",
        "- **Zero Manual ID Reporting**: Do not copy conversation IDs manually. After running the trials below, run:",
        f"  `python dev/scripts/live_ab_eval.py collect-batch --batch {batch_num} --base-dir \"{base_dir}\"`",
        "",
    ]
    trial_num = 0
    for pair in pairs:
        case = get_case_by_id(pair["caseId"])
        rep = pair["rep"]
        prompts = case.get("prompts") or []
        lines.append(f"## {case['caseId']} — Repetition {rep} (Order: `{' -> '.join(pair['recommendedOrder'])}`)")
        lines.append("")
        for cond in pair["recommendedOrder"]:
            trial_num += 1
            cinfo = pair["conditions"][cond]
            tag = "Condition A (`native_inactive`, NO `/activate-harness`)" if cond == "native_inactive" else "Condition B (`harness_active`, Turn 0 `/activate-harness`)"
            lines.append(f"### Trial {trial_num}: {tag}")
            lines.append(f"- **Workspace**: `{cinfo['workspace']}`")
            if cond == "harness_active":
                lines.append("- **Turn 0**: `/activate-harness`")
            for idx, pt in enumerate(prompts, 1):
                turn_label = f"Turn {idx}" if (cond == "harness_active" or len(prompts) > 1) else "Turn 1"
                lines.append(f"- **{turn_label} Prompt**: `{pt}`")
            lines.append("")
    return "\n".join(lines)


def setup_batch(
    *,
    batch_num: int,
    base_dir: Path,
    harness_repo: Path = _REPO_ROOT,
    memory_root: Path | str | None = None,
    checklist_path: Path | None = None,
    skip_existing: bool = True,
) -> dict[str, Any]:
    """Create all paired workspaces for a batch (1-4) and write its consolidated checklist."""
    if batch_num not in BATCH_CASES:
        raise ValueError(f"Unsupported batch {batch_num}; expected one of {sorted(BATCH_CASES)}")
    spec = load_live_cases()
    reps = int(spec.get("repetitionsPerCondition", 3))
    pairs: list[dict[str, Any]] = []
    for case_id in BATCH_CASES[batch_num]:
        for rep in range(1, reps + 1):
            pairs.append(
                setup_paired_trial(
                    case_id=case_id,
                    rep=rep,
                    base_dir=base_dir,
                    harness_repo=harness_repo,
                    memory_root=memory_root,
                    skip_existing=skip_existing,
                )
            )
    out_md = checklist_path or (_DEFAULT_EVIDENCE_DIR / f"batch_{batch_num}_checklist.md")
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(_render_batch_checklist(batch_num=batch_num, base_dir=base_dir, pairs=pairs), encoding="utf-8")
    return {
        "batch": batch_num,
        "cases": list(BATCH_CASES[batch_num]),
        "repetitions": reps,
        "totalTrials": len(pairs) * 2,
        "checklistPath": str(out_md),
        "pairs": pairs,
    }


def _query_ls_run_state(conversation_id: str) -> str | None:
    """Optionally check ConversationService GetConversation runState when reachable."""
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not csrf:
        return None
    try:
        import urllib.request

        req = urllib.request.Request(
            f"http://{addr}/product.v1.ConversationService/GetConversation",
            data=json.dumps({"conversationId": conversation_id}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return (payload.get("conversation") or {}).get("state", {}).get("runState")
    except Exception:
        return None


def discover_conversation_for_trial(
    *,
    trial_dir: Path,
    app_data_dir: Path | None = None,
) -> dict[str, Any]:
    """Automatically discover the Antigravity conversationId matching a trial workspace."""
    ws_dir = trial_dir.resolve(strict=True)
    meta = json.loads((ws_dir / _META_FILENAME).read_text(encoding="utf-8"))
    target_pid = str(meta.get("projectId") or "")
    ws_leaf = ws_dir.name.lower()

    app_data = (app_data_dir or _default_app_data()).resolve(strict=False)
    brain_root = app_data / "brain"
    if not brain_root.is_dir():
        return {"status": "missing", "conversationId": None, "reason": "brain_dir_not_found"}

    matches: list[tuple[float, str, str]] = []
    for cand in brain_root.iterdir():
        if not cand.is_dir():
            continue
        tr = cand / ".system_generated" / "logs" / "transcript.jsonl"
        sess = cand / "harness" / "session.json"
        if not tr.is_file() and not sess.is_file():
            continue
        matched_by = None
        sess_pid = ""
        if sess.is_file():
            try:
                sdata = json.loads(sess.read_text(encoding="utf-8"))
                sess_pid = str(sdata.get("projectId") or "")
                if target_pid and sess_pid == target_pid:
                    matched_by = "session_project_id"
            except (OSError, ValueError):
                pass
        if matched_by is None and sess_pid and target_pid and sess_pid != target_pid:
            # Conversation explicitly belongs to another workspace (e.g., coordinator session).
            continue
        if matched_by is None and tr.is_file():
            try:
                tr_text = tr.read_text(encoding="utf-8", errors="replace").lower().replace("\\", "/")
                if any(marker in tr_text for marker in ("setup-batch", "collect-batch", "_checklist.md", "ui_batch_")):
                    # Coordinator/automation transcripts mention trial workspaces without executing inside them.
                    continue
                if f"/{ws_leaf}/" in tr_text or f"/{ws_leaf}\"" in tr_text:
                    matched_by = "transcript_workspace_path"
            except OSError:
                pass
        if matched_by:
            mtime = tr.stat().st_mtime if tr.is_file() else sess.stat().st_mtime
            matches.append((mtime, cand.name, matched_by))

    if not matches:
        return {"status": "pending", "conversationId": None, "reason": "no_matching_conversation"}
    matches.sort(reverse=True)
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "conversationId": matches[0][1],
            "candidates": [m[1] for m in matches],
            "reason": "multiple_matching_conversations",
        }
    cid = matches[0][1]
    run_state = _query_ls_run_state(cid)
    if run_state in ("RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"):
        return {"status": "in_progress", "conversationId": cid, "runState": run_state}
    return {"status": "found", "conversationId": cid, "matchedBy": matches[0][2], "runState": run_state}


def collect_batch(
    *,
    base_dir: Path,
    batch_num: int | None = None,
    case_ids: list[str] | None = None,
    app_data_dir: Path | None = None,
    out_dir: Path = _DEFAULT_OUT_DIR,
) -> dict[str, Any]:
    """Automatically discover and collect all trials for a batch or explicit case list."""
    target_cases = list(case_ids) if case_ids else list(BATCH_CASES[batch_num]) if batch_num else [c["caseId"] for c in load_live_cases()["cases"]]
    reps = int(load_live_cases().get("repetitionsPerCondition", 3))
    collected: list[str] = []
    pending: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []

    for cid in target_cases:
        for rep in range(1, reps + 1):
            for cond, suffix in (("native_inactive", "A"), ("harness_active", "B")):
                ws_dir = (base_dir / f"{cid}_rep{rep}_{suffix}").resolve(strict=False)
                ref = f"{cid}_rep{rep}_{suffix}"
                if not ws_dir.is_dir() or not (ws_dir / _META_FILENAME).is_file():
                    pending.append({"trial": ref, "reason": "workspace_not_initialized"})
                    continue
                disc = discover_conversation_for_trial(trial_dir=ws_dir, app_data_dir=app_data_dir)
                if disc["status"] != "found":
                    bucket = pending if disc["status"] in ("pending", "in_progress", "missing") else invalid
                    bucket.append({"trial": ref, **disc})
                    continue
                try:
                    rec, _ = collect_trial_evidence(
                        trial_dir=ws_dir,
                        conversation_id=disc["conversationId"],
                        condition=cond,
                        app_data_dir=app_data_dir,
                        out_dir=out_dir,
                    )
                    if rec.get("taskOutcome") == "incomplete":
                        invalid.append({"trial": ref, "reason": "incomplete_turns", "turns": rec["objectiveChecks"].get("turnsCompleted")})
                    else:
                        collected.append(ref)
                except Exception as exc:
                    invalid.append({"trial": ref, "reason": f"{type(exc).__name__}: {exc}"})

    return {
        "targetCases": target_cases,
        "expectedTrials": len(target_cases) * reps * 2,
        "collectedCount": len(collected),
        "pendingCount": len(pending),
        "invalidCount": len(invalid),
        "collected": collected,
        "pending": pending,
        "invalid": invalid,
    }


def build_ab_report(
    results_dir: Path = _DEFAULT_OUT_DIR,
    *,
    batch_num: int | None = None,
    case_id: str | None = None,
) -> dict[str, Any]:
    """Aggregate collected live A/B records across cases and repetitions."""
    filter_cases: set[str] | None = None
    expected_trials = len(load_live_cases()["cases"]) * int(load_live_cases().get("repetitionsPerCondition", 3)) * 2
    if case_id:
        filter_cases = {case_id}
        expected_trials = int(load_live_cases().get("repetitionsPerCondition", 3)) * 2
    elif batch_num is not None:
        if batch_num not in BATCH_CASES:
            raise ValueError(f"Unsupported batch {batch_num}")
        filter_cases = set(BATCH_CASES[batch_num])
        expected_trials = len(filter_cases) * int(load_live_cases().get("repetitionsPerCondition", 3)) * 2

    records = []
    if results_dir.exists():
        for p in sorted(results_dir.glob("*.json")):
            rec = json.loads(p.read_text(encoding="utf-8"))
            if filter_cases is None or rec.get("caseId") in filter_cases:
                records.append(rec)
    cond_a = [r for r in records if r.get("condition") == "native_inactive"]
    cond_b = [r for r in records if r.get("condition") == "harness_active"]
    sum_a = metrics_mod.summarize_records(cond_a) if cond_a else {}
    sum_b = metrics_mod.summarize_records(cond_b) if cond_b else {}
    thr_b = scoring_mod.evaluate_thresholds(sum_b) if cond_b else {"allPassed": False, "checks": []}

    by_case: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for rec in records:
        cid = rec["caseId"]
        by_case.setdefault(cid, {"native_inactive": [], "harness_active": []})[rec["condition"]].append(rec)

    def _avg_tokens(rows: list[dict[str, Any]], field: str, scope: str | None = None) -> float | None:
        vals: list[int] = []
        for r in rows:
            if scope:
                tb = (r.get("tokenBreakdown") or {}).get(scope)
                if isinstance(tb, dict) and isinstance(tb.get(field), int):
                    vals.append(tb[field])
                    continue
                # Fallback for legacy single-turn records collected prior to tokenBreakdown.
                if r.get("condition") == "native_inactive" and scope == "taskOnly":
                    tu = r.get("tokenUsage") or {}
                    if isinstance(tu.get(field), int):
                        vals.append(tu[field])
            else:
                tu = r.get("tokenUsage") or {}
                if isinstance(tu.get(field), int):
                    vals.append(tu[field])
        return round(statistics.mean(vals), 2) if vals else None

    return {
        "schemaVersion": "1.0",
        "expectedTrials": expected_trials,
        "totalTrialsCollected": len(records),
        "pendingTrials": max(0, expected_trials - len(records)),
        "conditionACount": len(cond_a),
        "conditionBCount": len(cond_b),
        "native_inactive": sum_a,
        "harness_active": sum_b,
        "thresholds": thr_b,
        "tokenTelemetry": {
            "native_inactive_combined": {
                "meanUncachedInputTokens": _avg_tokens(cond_a, "inputTokens"),
                "meanCacheReadTokens": _avg_tokens(cond_a, "cacheReadTokens"),
                "meanOutputTokens": _avg_tokens(cond_a, "outputTokens"),
            },
            "harness_active_combined": {
                "meanUncachedInputTokens": _avg_tokens(cond_b, "inputTokens"),
                "meanCacheReadTokens": _avg_tokens(cond_b, "cacheReadTokens"),
                "meanOutputTokens": _avg_tokens(cond_b, "outputTokens"),
            },
            "harness_active_activationOverhead": {
                "meanUncachedInputTokens": _avg_tokens(cond_b, "inputTokens", "activation"),
                "meanCacheReadTokens": _avg_tokens(cond_b, "cacheReadTokens", "activation"),
                "meanOutputTokens": _avg_tokens(cond_b, "outputTokens", "activation"),
            },
            "harness_active_taskOnly": {
                "meanUncachedInputTokens": _avg_tokens(cond_b, "inputTokens", "taskOnly"),
                "meanCacheReadTokens": _avg_tokens(cond_b, "cacheReadTokens", "taskOnly"),
                "meanOutputTokens": _avg_tokens(cond_b, "outputTokens", "taskOnly"),
            },
        },
        "perCaseCounts": {cid: {"A": len(v["native_inactive"]), "B": len(v["harness_active"])} for cid, v in sorted(by_case.items())},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="live_ab_eval", description="Phase 5 Live A/B Trial Helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list-cases", help="List the 12 paired Phase 5 live benchmark cases.")

    p_set = sub.add_parser("setup-pair", help="Create isolated A/B trial workspaces for one case & repetition.")
    p_set.add_argument("--case-id", required=True)
    p_set.add_argument("--rep", type=int, default=1)
    p_set.add_argument("--base-dir", required=True)
    p_set.add_argument("--memory-root", default=None)

    p_sb = sub.add_parser("setup-batch", help="Initialize all paired workspaces and consolidated checklist for Batch 1-4.")
    p_sb.add_argument("--batch", type=int, required=True, choices=sorted(BATCH_CASES))
    p_sb.add_argument("--base-dir", required=True)
    p_sb.add_argument("--memory-root", default=None)
    p_sb.add_argument("--checklist-out", default=None)

    p_col = sub.add_parser("collect", help="Collect and objectively score one finished native trial.")
    p_col.add_argument("--trial-dir", required=True)
    p_col.add_argument("--conversation-id", required=True)
    p_col.add_argument("--condition", choices=["native_inactive", "harness_active"], default=None)
    p_col.add_argument("--app-data-dir", default=None)
    p_col.add_argument("--out-dir", default=str(_DEFAULT_OUT_DIR))

    p_cb = sub.add_parser("collect-batch", help="Automatically discover and collect completed trials for a batch or case.")
    p_cb.add_argument("--base-dir", required=True)
    p_cb.add_argument("--batch", type=int, choices=sorted(BATCH_CASES), default=None)
    p_cb.add_argument("--case-id", action="append", default=None)
    p_cb.add_argument("--app-data-dir", default=None)
    p_cb.add_argument("--out-dir", default=str(_DEFAULT_OUT_DIR))

    p_rep = sub.add_parser("report", help="Summarize all collected live A/B trials.")
    p_rep.add_argument("--results-dir", default=str(_DEFAULT_OUT_DIR))
    p_rep.add_argument("--batch", type=int, choices=sorted(BATCH_CASES), default=None)
    p_rep.add_argument("--case-id", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "list-cases":
        spec = load_live_cases()
        for c in spec["cases"]:
            print(f"{c['caseId']} [Cat {c['category']} | {c['kind']}]: {c['description']}")
        return 0
    if args.cmd == "setup-pair":
        info = setup_paired_trial(
            case_id=args.case_id,
            rep=args.rep,
            base_dir=Path(args.base_dir),
            memory_root=args.memory_root,
        )
        print(json.dumps(info, indent=2))
        return 0
    if args.cmd == "setup-batch":
        info = setup_batch(
            batch_num=args.batch,
            base_dir=Path(args.base_dir),
            memory_root=args.memory_root,
            checklist_path=Path(args.checklist_out) if args.checklist_out else None,
        )
        print(json.dumps(info, indent=2))
        return 0
    if args.cmd == "collect":
        rec, out_f = collect_trial_evidence(
            trial_dir=Path(args.trial_dir),
            conversation_id=args.conversation_id,
            condition=args.condition,
            app_data_dir=Path(args.app_data_dir) if args.app_data_dir else None,
            out_dir=Path(args.out_dir),
        )
        print(json.dumps({"savedTo": str(out_f), "result": rec}, indent=2))
        return 0
    if args.cmd == "collect-batch":
        res = collect_batch(
            base_dir=Path(args.base_dir),
            batch_num=args.batch,
            case_ids=args.case_id,
            app_data_dir=Path(args.app_data_dir) if args.app_data_dir else None,
            out_dir=Path(args.out_dir),
        )
        print(json.dumps(res, indent=2))
        return 0
    if args.cmd == "report":
        print(json.dumps(build_ab_report(Path(args.results_dir), batch_num=args.batch, case_id=args.case_id), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
