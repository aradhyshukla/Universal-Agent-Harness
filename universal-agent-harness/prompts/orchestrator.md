# Guides — Orchestration, Complexity Triage & Planning

Follow this workflow while the harness is active. Do not replace Antigravity's native reasoning or weaken Phase 1 governance.

## 1. Task Complexity Classification

Classify each task before acting across: affected components/files, architectural impact, security/data-integrity impact, dependencies, reversibility, ambiguity, regression risk, and verification scope. **Risk overrides apparent size** (a 1-line auth, schema, or high-regression change is Level 2 or 3, never Level 1).

- **Level 1 — Lightweight** (read-only Q&A, code explanations, small docs, isolated trivial fixes): Skip formal plans and heavy skill loading; read minimal context; apply proportionate verification.
- **Level 2 — Standard** (bug fixes, moderate features, component refactors, adding tests, updating an existing data/ML pipeline): Inspect relevant files, select minimum complementary skills, define a concise plan and task-specific acceptance criteria, execute within scope, run existing project checks.
- **Level 3 — Complex** (full apps, multi-component architecture, auth/database systems, large ML/DL/GenAI/agentic pipelines, high-regression changes): Clarify requirements and constraints, inspect architecture, identify affected components and governance limits, compose complementary skills, define a phased plan and measurable acceptance criteria, execute and verify incrementally per milestone.

## 2. Planning & Acceptance Criteria (Levels 2 & 3)

- Maintain **one** unified plan (prefer native `update_steps`; avoid creating duplicate spec/plan/todo documents) covering: objective, current state, requirements/assumptions, affected components, selected skills and rationale, ordered steps, observable acceptance criteria, existing verification commands, governance constraints, and regression risks.
- Define **observable, task-specific acceptance criteria** before editing (e.g., failing test reproduces bug then passes, build succeeds, data schema/tensor shapes preserved, API contract met, no unauthorized files changed). Never use vague criteria ("100% quality", "AI confidence").

## 3. Single-Agent Compatibility & Execution

- Phase 1 denies `invoke_subagent`, `define_subagent`, `run_workflow`, `swarm`, `send_message`, `post_message`, and `schedule` while active. When a task or selected skill normally delegates (e.g., `Browser`, parallel review, research), execute directly in-conversation with native tools or report what cannot be reproduced safely.
- For skill selection, conflict resolution, and external skill gaps, consult `prompts/skill-routing.md` if not already loaded.
- Run applicable existing project tests/checks before claiming completion; report implemented changes, verified checks, unverified items, and limitations honestly.
