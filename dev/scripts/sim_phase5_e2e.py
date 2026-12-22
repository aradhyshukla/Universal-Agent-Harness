"""Run the complete Phase 5 evaluation suite across dev and held-out splits."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_EVALS_DIR = _REPO_ROOT / "dev" / "evals"
_SCRIPTS_DIR = _REPO_ROOT / "dev" / "scripts"
for p in (str(_EVALS_DIR), str(_SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import bench_phase5 as bench5_mod  # noqa: E402
import metrics as metrics_mod  # noqa: E402
import reporting as reporting_mod  # noqa: E402
import runner as runner_mod  # noqa: E402
import schema as schema_mod  # noqa: E402
import scoring as scoring_mod  # noqa: E402


def run_full_evaluation(
    *,
    label: str = "phase5-eval",
    baseline_latency: dict[str, dict[str, Any]] | None = None,
    include_latency: bool = True,
) -> dict[str, Any]:
    """Execute dev and heldout evaluations cleanly and score against predefined thresholds."""
    latency = bench5_mod.run_profile() if include_latency else None
    lat_inproc = latency["inProcess"] if latency else None

    splits_out: dict[str, Any] = {}
    for split_name in ("dev", "heldout"):
        raw = runner_mod.run_split_evaluation(split_name)
        sum_a = metrics_mod.summarize_records(raw["native_inactive"])
        sum_b = metrics_mod.summarize_records(raw["harness_active"])
        thr = scoring_mod.evaluate_thresholds(
            sum_b,
            lat_inproc if split_name == "dev" else None,
            baseline_latency=baseline_latency,
        )
        splits_out[split_name] = {
            "native_inactive": sum_a,
            "harness_active": sum_b,
            "thresholds": thr,
            "records": raw,
        }

    return {
        "schemaVersion": schema_mod.SCHEMA_VERSION,
        "label": label,
        "runtimeId": "portable-python-eval",
        "harnessVersion": runner_mod._current_harness_version(),
        "latency": latency,
        "splits": splits_out,
    }


def main() -> int:
    report = run_full_evaluation(label="phase5-post-optimization")
    print(reporting_mod.format_comparison_markdown(report))
    if report.get("latency"):
        print("LATENCY_SUMMARY:", json.dumps(report["latency"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
