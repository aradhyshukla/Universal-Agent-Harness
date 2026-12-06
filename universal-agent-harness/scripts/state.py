"""Conversation-scoped state engine for the Universal Agent Harness.

Manages atomic, locked, path-validated persistence under:
    <artifactDirectoryPath>/harness/session.json

Missing state defaults to inactive. Corrupted or mismatched state raises an
explicit error so callers fail safely instead of silently bypassing governance.
Heavy stdlib modules (hashlib, tempfile, datetime, time, msvcrt/fcntl) are
imported lazily so read-only inactive checks stay fast.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
CONFIG_VERSION = "0.1.0"
_CID_FIRST_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
_CID_BODY_CHARS = _CID_FIRST_CHARS | frozenset("._-")


class StateError(Exception):
    """Base error for conversation state failures."""


class StatePathError(StateError):
    """Raised when conversationId or artifactDirectoryPath is invalid or unsafe."""


class StateCorruptedError(StateError):
    """Raised when an existing state file is malformed or inconsistent."""


class StateAccessError(StateError):
    """Raised when state files cannot be read, locked, or written."""


class StatePaths:
    """Resolved canonical paths for a conversation's harness state."""

    __slots__ = ("artifact_root", "harness_dir", "session_file", "lock_file")

    def __init__(
        self,
        artifact_root: Path,
        harness_dir: Path,
        session_file: Path,
        lock_file: Path,
    ) -> None:
        self.artifact_root = artifact_root
        self.harness_dir = harness_dir
        self.session_file = session_file
        self.lock_file = lock_file

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, StatePaths):
            return NotImplemented
        return (
            self.artifact_root == other.artifact_root
            and self.harness_dir == other.harness_dir
            and self.session_file == other.session_file
            and self.lock_file == other.lock_file
        )

    def __repr__(self) -> str:
        return (
            f"StatePaths(artifact_root={self.artifact_root!r}, "
            f"harness_dir={self.harness_dir!r}, "
            f"session_file={self.session_file!r}, "
            f"lock_file={self.lock_file!r})"
        )


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def validate_conversation_id(conversation_id: Any) -> str:
    """Validate and return a safe conversation identifier."""
    if not isinstance(conversation_id, str) or not conversation_id:
        raise StatePathError("conversationId must be a non-empty string.")
    if "\x00" in conversation_id or ".." in conversation_id:
        raise StatePathError("conversationId contains unsafe path characters.")
    if "/" in conversation_id or "\\" in conversation_id:
        raise StatePathError("conversationId must not contain path separators.")
    if (
        len(conversation_id) > 128
        or conversation_id[0] not in _CID_FIRST_CHARS
        or not all(ch in _CID_BODY_CHARS for ch in conversation_id)
    ):
        raise StatePathError("conversationId contains unsupported characters or exceeds length limit.")
    return conversation_id


def resolve_state_paths(artifact_directory_path: Any, conversation_id: Any) -> StatePaths:
    """Validate artifactDirectoryPath and resolve canonical state paths."""
    validate_conversation_id(conversation_id)
    if not isinstance(artifact_directory_path, str) or not artifact_directory_path.strip():
        raise StatePathError("artifactDirectoryPath must be a non-empty path string.")
    if "\x00" in artifact_directory_path:
        raise StatePathError("artifactDirectoryPath contains NUL byte.")

    raw_path = Path(artifact_directory_path)
    if ".." in raw_path.parts:
        raise StatePathError("artifactDirectoryPath must not contain parent traversal ('..').")
    if not raw_path.is_absolute():
        raise StatePathError("artifactDirectoryPath must be an absolute path.")

    try:
        artifact_root = raw_path.resolve(strict=False)
    except (OSError, ValueError) as exc:
        raise StatePathError(f"Failed to resolve artifactDirectoryPath: {exc}") from exc

    harness_dir = artifact_root / "harness"
    session_file = harness_dir / "session.json"
    lock_file = harness_dir / "session.lock"

    # Reject symlinks or Windows junctions on harness state paths so they cannot escape artifact_root.
    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    for candidate in (harness_dir, session_file):
        if candidate.is_symlink() or is_junction(candidate):
            raise StatePathError(f"Refusing symlinked or junctioned harness state path: {candidate.name}")

    # Verify lexical containment (immune to transient Windows 8.3 short-path resolver races).
    norm_root = Path(os.path.normcase(os.path.abspath(str(artifact_root))))
    norm_session = Path(os.path.normcase(os.path.abspath(str(session_file))))
    if not norm_session.is_relative_to(norm_root):
        raise StatePathError("Resolved session path escapes artifactDirectoryPath.")

    return StatePaths(
        artifact_root=artifact_root,
        harness_dir=harness_dir,
        session_file=session_file,
        lock_file=lock_file,
    )


def derive_project_id(workspace_paths: Any) -> str | None:
    """Derive a non-sensitive stable project identifier from workspacePaths if present."""
    if not isinstance(workspace_paths, list) or not workspace_paths:
        return None
    first = workspace_paths[0]
    if not isinstance(first, str) or not first.strip():
        return None
    import hashlib

    try:
        normalized = str(Path(first).resolve(strict=False)).lower()
    except (OSError, ValueError):
        normalized = first.strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def build_default_state(conversation_id: str, project_id: str | None = None) -> dict[str, Any]:
    """Construct the default inactive state record for a conversation."""
    return {
        "schemaVersion": SCHEMA_VERSION,
        "conversationId": conversation_id,
        "active": False,
        "activatedAt": None,
        "deactivatedAt": None,
        "projectId": project_id,
        "configVersion": CONFIG_VERSION,
        "lastActivationTurnKey": None,
        "lastDeactivationTurnKey": None,
        "lastInjectedTurnKey": None,
        "updatedAt": utc_now_iso(),
    }


def validate_state_record(data: Any, expected_conversation_id: str) -> dict[str, Any]:
    """Validate parsed state JSON against the Phase 1 schema and conversation identity."""
    if not isinstance(data, dict):
        raise StateCorruptedError("Session state JSON must be an object.")
    if data.get("schemaVersion") != SCHEMA_VERSION:
        raise StateCorruptedError("Unsupported or missing schemaVersion in session state.")
    if data.get("conversationId") != expected_conversation_id:
        raise StateCorruptedError("Session state conversationId mismatch.")
    if not isinstance(data.get("active"), bool):
        raise StateCorruptedError("Session state 'active' field must be a boolean.")

    for str_or_null_field in (
        "activatedAt",
        "deactivatedAt",
        "updatedAt",
        "projectId",
        "lastActivationTurnKey",
        "lastDeactivationTurnKey",
        "lastInjectedTurnKey",
    ):
        val = data.get(str_or_null_field)
        if val is not None and not isinstance(val, str):
            raise StateCorruptedError(f"Session state '{str_or_null_field}' must be string or null.")

    return data


class _StateLock:
    """Advisory file lock context manager across concurrent hook processes."""

    __slots__ = ("_lock_file", "_timeout_s", "_fh", "_acquired")

    def __init__(self, lock_file: Path, timeout_s: float = 5.0) -> None:
        self._lock_file = lock_file
        self._timeout_s = timeout_s
        self._fh: Any = None
        self._acquired = False

    def __enter__(self) -> None:
        import time

        if os.name == "nt":
            import msvcrt
        else:
            import fcntl

        fh = None
        last_exc: OSError | None = None
        for _ in range(5):
            try:
                self._lock_file.parent.mkdir(parents=True, exist_ok=True)
                fh = open(self._lock_file, "a+b")
                break
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.01)
            except OSError as exc:
                raise StateAccessError(f"Unable to open state lock file: {exc}") from exc
        if fh is None:
            raise StateAccessError(f"Unable to open state lock file: {last_exc}")

        self._fh = fh
        deadline = time.monotonic() + self._timeout_s
        while True:
            try:
                if os.name == "nt":
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._acquired = True
                return None
            except OSError:
                if time.monotonic() >= deadline:
                    fh.close()
                    self._fh = None
                    raise StateAccessError("Timed out waiting for conversation state lock.")
                time.sleep(0.01)

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._fh is None:
            return
        try:
            if self._acquired:
                try:
                    if os.name == "nt":
                        import msvcrt

                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            self._fh.close()
            self._fh = None
            self._acquired = False


def _state_lock(lock_file: Path, timeout_s: float = 5.0) -> _StateLock:
    """Create an advisory lock context manager for lock_file."""
    return _StateLock(lock_file, timeout_s=timeout_s)


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON payload to target via same-directory temp file and os.replace."""
    import tempfile
    import time

    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".session_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        last_exc: OSError | None = None
        for _ in range(5):
            try:
                os.replace(tmp_path, target)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.01)
        if last_exc is not None:
            raise last_exc
    except OSError as exc:
        raise StateAccessError(f"Failed atomic write of session state: {exc}") from exc
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _read_existing_state(paths: StatePaths, conversation_id: str) -> dict[str, Any] | None:
    """Read and validate an existing state file, returning None if absent."""
    if not paths.session_file.exists():
        return None
    if paths.session_file.is_symlink():
        raise StatePathError("Refusing symlinked session.json.")
    try:
        raw_text = paths.session_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise StateAccessError(f"Failed reading session state: {exc}") from exc

    if not raw_text.strip():
        raise StateCorruptedError("Session state file is empty.")

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise StateCorruptedError(f"Malformed JSON in session state: {exc}") from exc

    return validate_state_record(parsed, conversation_id)


def load_state(
    artifact_directory_path: Any,
    conversation_id: Any,
    workspace_paths: Any = None,
) -> tuple[dict[str, Any], bool]:
    """Load state for conversationId.

    Returns (state_dict, exists_on_disk). Missing files yield an in-memory
    inactive default with exists_on_disk=False without writing to disk.
    """
    cid = validate_conversation_id(conversation_id)
    paths = resolve_state_paths(artifact_directory_path, cid)
    existing = _read_existing_state(paths, cid)
    if existing is None:
        return {"schemaVersion": SCHEMA_VERSION, "conversationId": cid, "active": False}, False
    return existing, True


def ensure_session_initialized(
    artifact_directory_path: Any,
    conversation_id: Any,
    workspace_paths: Any = None,
) -> tuple[dict[str, Any], bool]:
    """Initialize session.json as inactive ONLY if it does not already exist.

    Preserves any valid existing state (e.g. when SessionStart fires on resume).
    Returns (state_dict, created_now).
    """
    cid = validate_conversation_id(conversation_id)
    paths = resolve_state_paths(artifact_directory_path, cid)
    project_id = derive_project_id(workspace_paths)

    with _state_lock(paths.lock_file):
        existing = _read_existing_state(paths, cid)
        if existing is not None:
            return existing, False
        state = build_default_state(cid, project_id)
        _atomic_write_json(paths.session_file, state)
        return state, True


def set_activation(
    artifact_directory_path: Any,
    conversation_id: Any,
    active: bool,
    workspace_paths: Any = None,
    turn_key: str | None = None,
) -> tuple[dict[str, Any], bool, bool]:
    """Idempotently set conversation activation status.

    Returns (updated_state, state_changed, already_handled_for_turn).
    """
    cid = validate_conversation_id(conversation_id)
    paths = resolve_state_paths(artifact_directory_path, cid)
    project_id = derive_project_id(workspace_paths)

    with _state_lock(paths.lock_file):
        existing = _read_existing_state(paths, cid)
        state = existing if existing is not None else build_default_state(cid, project_id)

        if state.get("projectId") is None and project_id is not None:
            state["projectId"] = project_id

        turn_field = "lastActivationTurnKey" if active else "lastDeactivationTurnKey"
        if turn_key is not None and state.get(turn_field) == turn_key and state.get("active") is active:
            return state, False, True

        was_active = bool(state.get("active"))
        now = utc_now_iso()
        state["active"] = active
        state["configVersion"] = CONFIG_VERSION
        state["updatedAt"] = now
        if active:
            if not was_active or state.get("activatedAt") is None:
                state["activatedAt"] = now
            state["lastActivationTurnKey"] = turn_key
            state["lastInjectedTurnKey"] = turn_key
        else:
            if was_active or state.get("deactivatedAt") is None:
                state["deactivatedAt"] = now
            state["lastDeactivationTurnKey"] = turn_key
            state["lastInjectedTurnKey"] = None

        _atomic_write_json(paths.session_file, state)
        return state, (was_active != active), False


def claim_turn_injection(
    artifact_directory_path: Any,
    conversation_id: Any,
    turn_key: str | None,
    workspace_paths: Any = None,
) -> tuple[dict[str, Any], bool]:
    """Atomically claim per-turn instruction injection when harness is active.

    Returns (state_dict, should_inject).
    - Inactive conversations return (state, False) without writing to disk.
    - When turn_key is non-None and matches lastInjectedTurnKey, returns (state, False)
      without writing to disk (prevents duplicate injection within the same turn).
    - When turn_key is None (missing/malformed turn identifiers), fails safe by
      returning (state, True) so active governance instructions are never silently dropped.
    """
    cid = validate_conversation_id(conversation_id)
    paths = resolve_state_paths(artifact_directory_path, cid)

    with _state_lock(paths.lock_file):
        existing = _read_existing_state(paths, cid)
        if existing is None or not existing.get("active"):
            state = existing if existing is not None else {"schemaVersion": SCHEMA_VERSION, "conversationId": cid, "active": False}
            return state, False

        if turn_key is not None and existing.get("lastInjectedTurnKey") == turn_key:
            return existing, False

        if turn_key is None:
            return existing, True

        if existing.get("projectId") is None:
            project_id = derive_project_id(workspace_paths)
            if project_id is not None:
                existing["projectId"] = project_id

        existing["lastInjectedTurnKey"] = turn_key
        existing["updatedAt"] = utc_now_iso()
        _atomic_write_json(paths.session_file, existing)
        return existing, True
