"""Phase 4 memory retrieval, admission, DB footprint, and context-size benchmark."""

from __future__ import annotations

import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPTS_DIR = _REPO_ROOT / "universal-agent-harness" / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import hook_pre_invocation as pre_inv  # noqa: E402
import memory_admission as admission_mod  # noqa: E402
import memory_retrieval as retrieval_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402


def _measure_ms(fn, iterations: int = 20) -> dict[str, float]:
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return {
        "medianMs": round(statistics.median(samples), 3),
        "maxMs": round(max(samples), 3),
    }


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws = root / "bench_ws"
        ws.mkdir(parents=True, exist_ok=True)
        mem_root = root / "bench_mem"
        identity = store_mod.resolve_project_identity([str(ws)])
        assert identity is not None

        # Seed 50 structured records cleanly.
        admission_times: list[float] = []
        for idx in range(50):
            t0 = time.perf_counter()
            admission_mod.admit_candidate(
                identity,
                {
                    "category": "Verified Solutions" if idx % 2 == 0 else "Project Facts",
                    "title": f"Benchmark module rule {idx}",
                    "summary": f"Component module_{idx} uses unittest discovery and strict validation boundaries.",
                    "tags": ["unittest", f"mod_{idx}", "python"],
                    "paths": [],
                    "evidenceClass": "VERIFIED_RUNTIME" if idx % 2 == 0 else "VERIFIED_SOURCE",
                    "sourceReceiptIds": [f"rcpt-{idx:012x}"] if idx % 2 == 0 else [],
                },
                is_active=True,
                memory_root=mem_root,
            )
            admission_times.append((time.perf_counter() - t0) * 1000.0)

        # Inactive PreInvocation latency (zero DB open).
        art_off = root / "brain" / "bench-off"
        inactive_stats = _measure_ms(
            lambda: pre_inv.handle_pre_invocation(
                {
                    "conversationId": "bench-off",
                    "artifactDirectoryPath": str(art_off),
                    "workspacePaths": [str(ws)],
                    "lastUserInput": "Refactor module_5 unittest validation",
                },
                memory_root=mem_root,
            )
        )

        # Active retrieval latency + injected size.
        last_ret = {}

        def _do_ret() -> None:
            nonlocal last_ret
            last_ret = retrieval_mod.retrieve_relevant_memories(
                identity,
                is_active=True,
                prompt="Refactor module_5 unittest validation",
                guide_profile="full",
                memory_root=mem_root,
            )

        ret_stats = _measure_ms(_do_ret)
        stats = store_mod.get_project_stats(identity.project_id, memory_root=mem_root)
        result = {
            "seededRecords": stats["totalRecords"],
            "dbBytes": stats["dbBytes"],
            "admissionMedianMs": round(statistics.median(admission_times), 3),
            "inactivePreInvocation": inactive_stats,
            "activeRetrieval": ret_stats,
            "retrievedCount": len(last_ret.get("selected", [])),
            "injectedMemoryBytes": len(last_ret.get("formattedBlock", "").encode("utf-8")),
        }
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
