# Workspace-Local Development Artifacts

This directory stores durable development scripts, end-to-end hook simulations, latency benchmarks, and Phase checkpoints locally in the workspace so they survive conversation deletion.

**Packaging Boundary**: Nothing in `dev/` is part of the distributable plugin bundle ([`universal-agent-harness/`](../universal-agent-harness/)).

## Contents

- `scripts/sim_phase3_e2e.py` — End-to-end multi-hook simulation (`SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`, `Stop`) exercising Phase 3.4 lifecycle invariants in an isolated temporary workspace.
- `scripts/bench_phase3.py` — In-process and `python -S` hook subprocess latency benchmark.
- `checkpoints/` — Versioned SHA-256 integrity manifests for verified milestones.
