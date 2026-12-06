"""Durable Phase 3 / 3.5 hook and validation latency benchmark (stdlib only)."""

from __future__ import annotations

import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN_ROOT = _REPO_ROOT / "universal-agent-harness"
_SCRIPTS_DIR = _PLUGIN_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import acceptance_gate as gate_mod  # noqa: E402
import hook_pre_invocation as pre_inv_mod  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import sensor_runner as sensor_mod  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402


def _stats(samples_ms: list[float]) -> dict[str, float]:
    return {
        "min_ms": round(min(samples_ms), 3),
        "median_ms": round(statistics.median(samples_ms), 3),
        "max_ms": round(max(samples_ms), 3),
    }


def _bench_subprocess(script_rel: str, payload: dict, iterations: int = 8) -> dict[str, float]:
    stdin_text = json.dumps(payload)
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-S", script_rel],
            cwd=str(_PLUGIN_ROOT),
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        samples.append((time.perf_counter() - t0) * 1000.0)
        if proc.returncode != 0:
            raise RuntimeError(f"{script_rel} exited {proc.returncode}: {proc.stderr}")
    return _stats(samples)


def run_benchmark() -> dict[str, object]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws = root / "repo"
        ws.mkdir()
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        art = str(root / "brain" / "conv-bench")
        tr = root / "brain" / "conv-bench" / "transcript.jsonl"
        tr.parent.mkdir(parents=True, exist_ok=True)
        tr.write_text(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "Run python -m unittest"}) + "\n", encoding="utf-8")

        t_sel: list[float] = []
        for _ in range(50):
            t0 = time.perf_counter()
            sensor_mod.select_sensors(ws, complexity="standard")
            t_sel.append((time.perf_counter() - t0) * 1000.0)

        t_intent: list[float] = []
        sample_prompt = (
            "Inspect harness/task_state.json using read-only tools.\n\n"
            "Do not run tests, install packages, modify files or initiate corrections."
        )
        for _ in range(50):
            t0 = time.perf_counter()
            pre_inv_mod._analyze_task_intent(sample_prompt)
            t_intent.append((time.perf_counter() - t0) * 1000.0)

        state_mod.set_activation(art, "conv-bench", True, [str(ws)], turn_key="user_step:0:a")
        t_state = task_mod.begin_or_continue_task(art, "conv-bench", "user_step:0:a", "standard", True, [str(ws)], explicit_validation=True)
        fp = task_mod.compute_workspace_fingerprint([str(ws)])

        t_tload: list[float] = []
        for _ in range(50):
            t0 = time.perf_counter()
            task_mod.load_task_state(art, "conv-bench")
            t_tload.append((time.perf_counter() - t0) * 1000.0)

        t_rgen: list[float] = []
        rcpt = None
        for _ in range(50):
            t0 = time.perf_counter()
            rcpt = receipts_mod.create_receipt(
                conversation_id="conv-bench",
                task_id=t_state["taskId"],
                user_turn_key="user_step:0:a",
                sensor_id="py_unittest",
                sensor_category="functional",
                command="python -m unittest",
                working_directory=str(ws),
                target_scope=[],
                started_at="2026-12-05T00:00:00Z",
                completed_at="2026-12-05T00:00:01Z",
                duration_ms=10.0,
                exit_code=0,
                status="PASS",
                output_text="Ran 1 test in 0.01s\n\nOK",
                source_fingerprint=fp,
                attempt_number=0,
                failure_classification=None,
                provenance="post_tool_use_hook",
            )
            t_rgen.append((time.perf_counter() - t0) * 1000.0)
        assert rcpt is not None
        receipts_mod.save_receipt(art, "conv-bench", rcpt)
        task_mod.attach_receipt_to_task(art, "conv-bench", rcpt["receiptId"], task_id=t_state["taskId"])

        t_rval: list[float] = []
        for _ in range(50):
            t0 = time.perf_counter()
            receipts_mod.validate_receipt(
                rcpt,
                expected_conversation_id="conv-bench",
                expected_task_id=t_state["taskId"],
                expected_working_directory=str(ws),
                current_source_fingerprint=fp,
                expected_attempt=0,
            )
            t_rval.append((time.perf_counter() - t0) * 1000.0)

        t_gate: list[float] = []
        for _ in range(50):
            t0 = time.perf_counter()
            gate_mod.evaluate_acceptance(
                task_state=t_state,
                receipts=[rcpt],
                corrupted_receipts=[],
                conversation_id="conv-bench",
                working_directory=str(ws),
                current_source_fingerprint=fp,
            )
            t_gate.append((time.perf_counter() - t0) * 1000.0)

        base_off = {
            "conversationId": "conv-off",
            "artifactDirectoryPath": str(root / "brain" / "conv-off"),
            "workspacePaths": [str(ws)],
            "cwd": str(ws),
            "transcriptPath": str(tr),
            "lastUserInput": "List files",
            "initialNumSteps": 1,
        }
        base_on = {
            "conversationId": "conv-bench",
            "artifactDirectoryPath": art,
            "workspacePaths": [str(ws)],
            "cwd": str(ws),
            "transcriptPath": str(tr),
            "lastUserInput": "Run python -m unittest",
            "initialNumSteps": 1,
        }
        sub = {
            "pre_inv_inactive": _bench_subprocess("scripts/hook_pre_invocation.py", base_off),
            "pre_inv_active_full": _bench_subprocess("scripts/hook_pre_invocation.py", base_on),
            "stop_inactive": _bench_subprocess("scripts/hook_stop.py", {**base_off, "terminationReason": "NO_TOOL_CALL"}),
            "stop_active_verified": _bench_subprocess("scripts/hook_stop.py", {**base_on, "terminationReason": "NO_TOOL_CALL"}),
            "post_tool_inactive": _bench_subprocess("scripts/hook_post_tool.py", {**base_off, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}}),
            "post_tool_active_receipt": _bench_subprocess("scripts/hook_post_tool.py", {**base_on, "stepIdx": 3, "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest"}}, "result": "Command exited with code 0\n\nRan 1 test in 0.01s\n\nOK", "error": ""}),
        }

    return {
        "in_process": {
            "sensor_selection": _stats(t_sel),
            "intent_analysis": _stats(t_intent),
            "task_state_load": _stats(t_tload),
            "receipt_generation": _stats(t_rgen),
            "receipt_validation": _stats(t_rval),
            "acceptance_gate": _stats(t_gate),
        },
        "subprocess_python_S": sub,
    }


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2))
