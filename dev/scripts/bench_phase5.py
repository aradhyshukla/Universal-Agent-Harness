"""Phase 5 comprehensive hook latency and micro-operation profiler (stdlib only)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN_ROOT = _REPO_ROOT / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"

for p in (str(_SCRIPTS_DIR), str(_EVALS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import acceptance_gate as gate_mod  # noqa: E402
import hook_post_tool as post_tool_mod  # noqa: E402
import hook_pre_invocation as pre_inv_mod  # noqa: E402
import hook_pre_tool as pre_tool_mod  # noqa: E402
import hook_session_start as start_mod  # noqa: E402
import hook_stop as stop_mod  # noqa: E402
import memory_admission as admission_mod  # noqa: E402
import memory_retrieval as retrieval_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402
import metrics as metrics_mod  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import sensor_runner as sensor_mod  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


def _bench_fn(fn: Any, iterations: int = 25) -> list[float]:
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


def _bench_subproc(script_rel: str, payload: dict[str, Any], iterations: int = 8) -> tuple[float, list[float]]:
    raw = json.dumps(payload)
    # First call measured separately as cold start vs remaining warm calls.
    t0 = time.perf_counter()
    p0 = subprocess.run(
        [sys.executable, "-S", script_rel],
        cwd=str(_PLUGIN_ROOT),
        input=raw,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    cold = (time.perf_counter() - t0) * 1000.0
    if p0.returncode != 0:
        raise RuntimeError(f"{script_rel} failed: {p0.stderr}")
    warm: list[float] = []
    for _ in range(iterations):
        t1 = time.perf_counter()
        p1 = subprocess.run(
            [sys.executable, "-S", script_rel],
            cwd=str(_PLUGIN_ROOT),
            input=raw,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        warm.append((time.perf_counter() - t1) * 1000.0)
        if p1.returncode != 0:
            raise RuntimeError(f"{script_rel} failed: {p1.stderr}")
    return round(cold, 3), warm


def run_profile(*, subprocess_iterations: int = 6) -> dict[str, Any]:
    """Run controlled in-process and subprocess benchmarks across all hooks and helpers."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws = root / "ws"
        ws.mkdir(parents=True)
        for idx in range(20):
            (ws / f"mod_{idx}.py").write_text(f"def fn_{idx}():\n    return {idx}\n", encoding="utf-8")
        mem_root = root / "mem"
        identity = store_mod.resolve_project_identity([str(ws)])
        assert identity is not None
        for idx in range(30):
            admission_mod.admit_candidate(
                identity,
                {
                    "category": "Verified Solutions" if idx % 2 == 0 else "Project Facts",
                    "title": f"Rule mod_{idx}.py (py_unittest)",
                    "summary": f"Checked mod_{idx}.py boundaries via py_unittest.",
                    "paths": [f"mod_{idx}.py"],
                    "tags": ["py_unittest", f"mod_{idx}"],
                    "evidenceClass": "VERIFIED_RUNTIME" if idx % 2 == 0 else "VERIFIED_SOURCE",
                    "sourceReceiptIds": [f"rcpt-{idx:012x}"] if idx % 2 == 0 else [],
                },
                is_active=True,
                memory_root=mem_root,
            )

        art_off = str(root / "brain" / "conv-off")
        art_on = str(root / "brain" / "conv-on")
        tr_on = root / "brain" / "conv-on" / "transcript.jsonl"
        tr_on.parent.mkdir(parents=True, exist_ok=True)
        tr_on.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "/activate-harness"}) + "\n", encoding="utf-8")
        start_mod.handle_session_start({"conversationId": "conv-on", "artifactDirectoryPath": art_on, "workspacePaths": [str(ws)]})
        state_mod.set_activation(art_on, "conv-on", True, [str(ws)], turn_key="user_step:0:0")
        t_st = task_mod.begin_or_continue_task(art_on, "conv-on", "user_step:0:0", "standard", True, [str(ws)], explicit_validation=True)
        fp = task_mod.compute_workspace_fingerprint([str(ws)])
        rcpt = receipts_mod.create_receipt(
            conversation_id="conv-on",
            task_id=t_st["taskId"],
            user_turn_key="user_step:0:0",
            sensor_id="py_unittest",
            sensor_category="functional",
            command="python -m unittest",
            working_directory=str(ws),
            target_scope=[],
            started_at="2026-12-07T00:00:00Z",
            completed_at="2026-12-07T00:00:01Z",
            duration_ms=5.0,
            exit_code=0,
            status="PASS",
            output_text="Ran 1 test in 0.01s\n\nOK",
            source_fingerprint=fp,
            attempt_number=0,
            failure_classification=None,
            provenance="post_tool_use_hook",
        )
        receipts_mod.save_receipt(art_on, "conv-on", rcpt)
        task_mod.attach_receipt_to_task(art_on, "conv-on", rcpt["receiptId"], task_id=t_st["taskId"])
        policy = pre_tool_mod.load_policy()

        inproc_buckets = {
            "in_process_session_start": _bench_fn(lambda: start_mod.handle_session_start({"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)]})),
            "in_process_pre_inv_inactive": _bench_fn(lambda: pre_inv_mod.handle_pre_invocation({"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)], "lastUserInput": "Fix mod_5.py"}, memory_root=mem_root)),
            "in_process_pre_inv_active_same_turn": _bench_fn(lambda: pre_inv_mod.handle_pre_invocation({"conversationId": "conv-on", "artifactDirectoryPath": art_on, "workspacePaths": [str(ws)], "transcriptPath": str(tr_on), "initialNumSteps": 0, "lastUserInput": "/activate-harness"}, memory_root=mem_root)),
            "in_process_pre_tool_active_allow": _bench_fn(lambda: pre_tool_mod.evaluate_tool_call({"conversationId": "conv-on", "artifactDirectoryPath": art_on, "workspacePaths": [str(ws)], "cwd": str(ws), "toolCall": {"id": "p1", "name": "read_file", "args": {"Path": str(ws / "mod_5.py")}}}, policy=policy, plugin_root=_PLUGIN_ROOT)),
            "in_process_post_tool_inactive": _bench_fn(lambda: post_tool_mod.handle_post_tool({"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)], "toolCall": {"id": "e1", "name": "edit_file", "args": {"Path": "mod_5.py"}}})),
            "in_process_stop_inactive": _bench_fn(lambda: stop_mod.handle_stop({"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)]}, memory_root=mem_root)),
            "in_process_intent_analysis": _bench_fn(lambda: pre_inv_mod._analyze_task_intent("Inspect mod_5.py without editing files or running tests.")),
            "in_process_sensor_selection": _bench_fn(lambda: sensor_mod.select_sensors(ws, complexity="standard")),
            "in_process_workspace_fingerprint": _bench_fn(lambda: task_mod.compute_workspace_fingerprint([str(ws)])),
            "in_process_receipt_validation": _bench_fn(lambda: receipts_mod.validate_receipt(rcpt, expected_conversation_id="conv-on", expected_task_id=t_st["taskId"], expected_working_directory=str(ws), current_source_fingerprint=fp, expected_attempt=0)),
            "in_process_acceptance_gate": _bench_fn(lambda: gate_mod.evaluate_acceptance(task_state=t_st, receipts=[rcpt], corrupted_receipts=[], conversation_id="conv-on", working_directory=str(ws), current_source_fingerprint=fp)),
            "in_process_active_retrieval": _bench_fn(lambda: retrieval_mod.retrieve_relevant_memories(identity, is_active=True, prompt="Fix mod_5.py unittest validation", guide_profile="full", memory_root=mem_root)),
        }

        cold_sub: dict[str, float] = {}
        warm_sub_buckets: dict[str, list[float]] = {}
        for name, script_rel, payload in (
            ("subprocess_session_start", "scripts/hook_session_start.py", {"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)]}),
            ("subprocess_pre_inv_inactive", "scripts/hook_pre_invocation.py", {"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)], "lastUserInput": "ok"}),
            ("subprocess_pre_tool_inactive", "scripts/hook_pre_tool.py", {"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)], "toolCall": {"id": "p1", "name": "read_file", "args": {"Path": str(ws / "mod_5.py")}}}),
            ("subprocess_post_tool_inactive", "scripts/hook_post_tool.py", {"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)], "toolCall": {"id": "e1", "name": "edit_file", "args": {"Path": "mod_5.py"}}}),
            ("subprocess_stop_inactive", "scripts/hook_stop.py", {"conversationId": "conv-off", "artifactDirectoryPath": art_off, "workspacePaths": [str(ws)]}),
        ):
            cold_ms, warm_samples = _bench_subproc(script_rel, payload, iterations=subprocess_iterations)
            cold_sub[name] = cold_ms
            warm_sub_buckets[f"{name}_warm"] = warm_samples

        return {
            "inProcess": metrics_mod.compute_performance_metrics(inproc_buckets),
            "subprocessColdMs": cold_sub,
            "subprocessWarm": metrics_mod.compute_performance_metrics(warm_sub_buckets),
        }


if __name__ == "__main__":
    print(json.dumps(run_profile(), indent=2))
