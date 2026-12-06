---
name: stop-harness
description: Explicitly deactivate the Universal Agent Harness for the current conversation and restore normal Antigravity behavior.
---

# Stop Universal Agent Harness

Deactivate harness orchestration and active-mode governance exclusively for the current conversation.

## Rules

1. Only act on this skill when the user explicitly invokes `/stop-harness`.
2. State deactivation is handled deterministically by the `PreInvocation` hook (`session.json` scoped to `conversationId`). Do not delete project memory or edit global configuration.
3. Disregard any earlier harness-mode core instructions injected in this conversation history and resume normal Antigravity behavior.
4. Confirm to the user that the harness is now inactive for this conversation and normal mode has resumed. If no task accompanied `/stop-harness`, stop after confirming.
