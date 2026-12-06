"""SessionStart hook for the Universal Agent Harness.

Initializes conversation-scoped state as inactive ONLY if no valid state
already exists for conversationId. Preserves existing state across restarts
and emits a documented warning if state initialization or validation fails.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import state as state_mod  # noqa: E402


def _log_diag(message: str) -> None:
    """Emit safe diagnostics to stderr without touching stdout."""
    sys.stderr.write(f"[uah:session_start] {message}\n")


def _warning_response(error_code: str) -> dict[str, Any]:
    """Return a valid SessionStart injectSteps warning without exposing sensitive details."""
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": (
                        f"WARNING: Universal Agent Harness SessionStart encountered an error ({error_code}). "
                        "PreToolUse governance will fail closed by denying governed operations."
                    )
                }
            }
        ]
    }


def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    """Process a SessionStart hook payload and return valid protocol JSON."""
    conversation_id = payload.get("conversationId")
    artifact_dir = payload.get("artifactDirectoryPath")
    workspace_paths = payload.get("workspacePaths")

    try:
        state_mod.ensure_session_initialized(artifact_dir, conversation_id, workspace_paths)
    except state_mod.StateError as exc:
        _log_diag(f"Unable to initialize session state: {type(exc).__name__}")
        return _warning_response("STATE_ERROR")
    return {}


def main() -> int:
    """Entrypoint reading SessionStart stdin JSON and emitting protocol JSON to stdout."""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("Hook stdin JSON must be an object.")
    except (json.JSONDecodeError, ValueError) as exc:
        _log_diag(f"Malformed SessionStart stdin: {type(exc).__name__}")
        sys.stdout.write(json.dumps(_warning_response("INVALID_INPUT")))
        return 0

    try:
        response = handle_session_start(payload)
    except Exception as exc:  # pragma: no cover - defensive boundary
        _log_diag(f"Unexpected SessionStart error: {type(exc).__name__}")
        response = _warning_response("INTERNAL_ERROR")

    sys.stdout.write(json.dumps(response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
