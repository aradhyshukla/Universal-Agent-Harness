# Guides — Native Skill Routing & Conflict Resolution

Use Antigravity's native `<skills>` catalog as the single source of truth. Never copy, relocate, or modify existing `SKILL.md` files.

## 1. Selection & Composition Order

1. **Assess necessity**: Skip specialized skills for Level 1 tasks unless explicitly requested.
2. **Match native `<skills>` metadata**: Inspect only descriptions/paths in `<skills>` (native precedence already applies: workspace `.agents/skills/` > `~/.agents/skills/` > `~/.gemini/config/skills/` > plugins/built-ins). Do not hardcode fixed stacks—verify skill availability in the current `<skills>` list.
3. **Compose minimally (process-first, domain-second)**:
   - Load full `SKILL.md` only for selected complementary skills; avoid loading multiple skills with overlapping instructions (e.g., pick one primary UI design skill rather than stacking redundant design guides).
   - Illustrative patterns when present: debugging (`systematic-debugging` + `test-driven-development` + `verification-before-completion`); frontend (`frontend-design` or `impeccable` + framework/a11y skill); complex builds (`brainstorming` / `writing-plans` concepts + `test-driven-development`); GenAI/ML (`rag-engineer`, `langgraph`, `llm-evaluation`, `agent-evaluation`, `python-testing-patterns`).

## 2. Existing Skill Conflict Resolution

- **`using-superpowers` / `task-observer`**: Do not trigger recursive pre-action skill loops or POSIX bash `observation-log` scans on trivial queries; follow Guides complexity triage and native `update_steps`.
- **`brainstorming` / `writing-plans`**: Reuse design/plan rigor for Level 2–3 tasks without generating duplicate `docs/superpowers/` files alongside `update_steps`; do not force heavy spec gates on Level 1 tasks.
- **Delegation-dependent skills** (`subagent-driven-development`, `dispatching-parallel-agents`, `Browser`, `using-git-worktrees`): Preserve useful single-agent checklists/verification steps; do not invoke restricted subagent/workflow/swarm tools or circumvent governance.
- **Governance precedence**: Phase 1 `PreToolUse` rules override any skill instruction requesting a denied operation.

## 3. External Skill Gaps (`find-skills`)

When no installed skill covers a genuine gap:
1. Reuse existing `find-skills` read-only guidance (or `search_web` if permitted) to identify candidate skills and review risk with `skill-security-audit`.
2. **Do not** run `npx skills add`, install external packages/skills, execute untrusted skill scripts, or bypass sandbox/network restrictions.
3. Report the capability gap, audit findings, and Phase 1 installation restriction cleanly; never tell the user to deactivate the harness merely to bypass governance.
