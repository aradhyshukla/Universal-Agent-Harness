"""User-local, project-isolated persistent SQLite memory store for Universal Agent Harness."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from typing import Any, Iterator
import uuid

import receipts as receipts_mod
import state as state_mod

_SCRIPT_DIR = Path(__file__).resolve().parent
_PLUGIN_ROOT = _SCRIPT_DIR.parent
_DEFAULT_MEMORY_POLICY_PATH = _PLUGIN_ROOT / "config" / "memory_policy.json"

SCHEMA_VERSION = 1
_PROJECT_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_RECORD_ID_RE = re.compile(r"^mem-[a-f0-9]{12}$")

ALLOWED_CATEGORIES = (
    "Project Facts",
    "Project Conventions",
    "Architecture Decisions",
    "Verified Solutions",
    "Known Failure Patterns",
    "Environment Constraints",
    "User-Approved Preferences",
)

ALLOWED_STATUSES = (
    "ACTIVE",
    "STALE",
    "SUPERSEDED",
    "CONFLICTED",
    "QUARANTINED",
)

ALLOWED_EVIDENCE_CLASSES = (
    "USER_APPROVED",
    "VERIFIED_RUNTIME",
    "VERIFIED_SOURCE",
    "OBSERVED_FAILURE",
    "UNVERIFIED_CANDIDATE",
)

EVIDENCE_STRENGTH_BY_CLASS = {
    "USER_APPROVED": "AUTHORITATIVE_USER",
    "VERIFIED_RUNTIME": "RUNTIME_VERIFIED",
    "VERIFIED_SOURCE": "SOURCE_VERIFIED",
    "OBSERVED_FAILURE": "FAILURE_OBSERVED",
    "UNVERIFIED_CANDIDATE": "UNVERIFIED",
}

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{2,}")
RETRIEVAL_STOPWORDS = frozenset({
    "a", "an", "and", "any", "are", "as", "at", "be", "been", "being", "between",
    "both", "but", "by", "can", "check", "concise", "context", "could", "current",
    "did", "difference", "do", "does", "done", "each", "edit", "edits", "either",
    "explain", "file", "files", "for", "from", "had", "has", "have", "having",
    "help", "her", "here", "his", "historical", "how", "if", "in", "injected",
    "inspect", "instructions", "into", "is", "it", "its", "just", "list", "make",
    "may", "memories", "memory", "might", "modify", "more", "most", "must", "need",
    "next", "no", "none", "not", "now", "of", "on", "one", "only", "or", "other",
    "our", "out", "over", "please", "previous", "prior", "project", "read",
    "readonly", "read-only", "record", "records", "report", "run", "running",
    "same", "see", "sentence", "sentences", "should", "show", "some", "such",
    "summarize", "summary", "tell", "than", "that", "the", "their", "them",
    "then", "there", "these", "they", "this", "those", "three", "through", "to",
    "tool", "tools", "turn", "turns", "two", "use", "used", "using", "verify",
    "very", "was", "we", "were", "what", "when", "where", "whether", "which",
    "while", "who", "why", "will", "with", "work", "would", "you", "your",
})
_TECH_TWO_CHAR_TOKENS = frozenset({"ci", "cd", "db", "go", "js", "ml", "os", "py", "ts", "ui"})


def extract_meaningful_query_tokens(query_text: str) -> list[str]:
    """Extract normalized domain tokens excluding English stopwords and generic meta-words."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in _FTS_TOKEN_RE.findall(query_text or ""):
        tok = raw.strip(".").lower()
        if not tok or tok in RETRIEVAL_STOPWORDS:
            continue
        if len(tok) <= 2 and tok not in _TECH_TWO_CHAR_TOKENS:
            continue
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def derive_evidence_strength(evidence_class: str) -> str:
    """Return categorical evidence strength without synthetic probability numbers."""
    return EVIDENCE_STRENGTH_BY_CLASS.get(evidence_class, "UNVERIFIED")


def _normalize_equivalent_text(text: str) -> str:
    """Normalize surrounding punctuation and whitespace while preserving identifiers/paths."""
    tokens = [tok.strip(".,;:!?\"'()[]{}`") for tok in text.lower().split()]
    return " ".join(tok for tok in tokens if tok)


@dataclass(frozen=True)
class ProjectIdentity:
    """Validated canonical identity for a workspace or multi-root workspace."""

    project_id: str
    canonical_roots: tuple[str, ...]
    canonical_key: str


@dataclass(frozen=True)
class ProjectMemoryPaths:
    """Resolved file locations for a single project's isolated memory store."""

    memory_root: Path
    project_dir: Path
    db_path: Path
    metadata_path: Path
    lock_path: Path


_MEMORY_POLICY_CACHE: dict[Path, tuple[int, dict[str, Any]]] = {}


def load_memory_policy(policy_path: Path | None = None) -> dict[str, Any]:
    """Load and minimally validate memory_policy.json (cached by path and mtime_ns)."""
    target = (policy_path or _DEFAULT_MEMORY_POLICY_PATH).resolve(strict=False)
    try:
        mtime_ns = target.stat().st_mtime_ns
    except OSError:
        mtime_ns = -1
    cached = _MEMORY_POLICY_CACHE.get(target)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    with target.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("memory_policy.json must contain a JSON object.")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported memory_policy schema_version: {data.get('schema_version')!r}")
    _MEMORY_POLICY_CACHE[target] = (mtime_ns, data)
    return data


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True if path is a symlink or Windows directory junction/reparse point."""
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(os.path, "isjunction", None)
        if callable(is_junction) and is_junction(str(path)):
            return True
        st = os.lstat(str(path))
        if stat.S_ISLNK(st.st_mode):
            return True
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        file_attrs = getattr(st, "st_file_attributes", 0)
        if reparse_flag and (file_attrs & reparse_flag):
            return True
    except OSError:
        return False
    return False


def _canonical_norm_str(path: Path) -> str:
    """Return platform-appropriate canonical string for hashing and containment checks."""
    text = str(path)
    return text.lower() if os.name == "nt" else text


def resolve_project_identity(workspace_paths: Any) -> ProjectIdentity | None:
    """Validate workspace_paths strictly and derive a stable project identity.

    Returns None (fail-closed memory disablement) when workspace paths are missing,
    relative, contain traversal or NUL bytes, point to symlinks/junctions, or do not
    exist as real directories.
    """
    if not isinstance(workspace_paths, (list, tuple)) or not workspace_paths:
        return None

    canonical_list: list[str] = []
    seen_keys: set[str] = set()

    for raw in workspace_paths:
        if not isinstance(raw, str):
            return None
        cleaned = raw.strip()
        if not cleaned or "\x00" in cleaned:
            return None

        candidate = Path(cleaned)
        if not candidate.is_absolute():
            return None
        if ".." in candidate.parts:
            return None

        # Reject symlinks/junctions directly at the root or any existing parent mismatch.
        if _is_reparse_or_symlink(candidate):
            return None

        try:
            if not candidate.exists() or not candidate.is_dir():
                return None
            resolved = Path(os.path.realpath(str(candidate))).resolve(strict=True)
        except OSError:
            return None

        if _is_reparse_or_symlink(resolved):
            return None

        # Reject roots whose realpath differs from normalized abspath (e.g., hidden symlink/junction segment).
        abs_norm = _canonical_norm_str(Path(os.path.abspath(str(candidate))))
        real_norm = _canonical_norm_str(resolved)
        # Allow short-name expansion differences on Windows only if the non-short leaf matches;
        # otherwise compare directly when drive/root match.
        if abs_norm != real_norm:
            # Verify via os.stat device/inode identity if Windows 8.3 alias vs real symlink/junction.
            try:
                st_abs = os.lstat(str(candidate))
                st_real = os.lstat(str(resolved))
                if (st_abs.st_dev, st_abs.st_ino) != (st_real.st_dev, st_real.st_ino):
                    return None
            except OSError:
                return None

        norm_key = _canonical_norm_str(resolved)
        if norm_key not in seen_keys:
            seen_keys.add(norm_key)
            canonical_list.append(str(resolved))

    if not canonical_list:
        return None

    if len(canonical_list) == 1:
        # Compatible with state.derive_project_id for single-root workspaces.
        single_key = _canonical_norm_str(Path(canonical_list[0]))
        project_id = hashlib.sha256(single_key.encode("utf-8")).hexdigest()[:16]
        return ProjectIdentity(
            project_id=project_id,
            canonical_roots=(canonical_list[0],),
            canonical_key=single_key,
        )

    sorted_roots = tuple(sorted(canonical_list, key=lambda item: _canonical_norm_str(Path(item))))
    multi_key = "\n".join(_canonical_norm_str(Path(item)) for item in sorted_roots)
    project_id = hashlib.sha256(multi_key.encode("utf-8")).hexdigest()[:16]
    return ProjectIdentity(
        project_id=project_id,
        canonical_roots=sorted_roots,
        canonical_key=multi_key,
    )


def validate_project_id(project_id: Any) -> str:
    """Validate strict 16-hex project ID format."""
    if not isinstance(project_id, str) or not _PROJECT_ID_RE.fullmatch(project_id.strip()):
        raise ValueError("Invalid project_id: expected 16 lowercase hexadecimal characters.")
    return project_id.strip()


def validate_record_id(record_id: Any) -> str:
    """Validate strict mem-<12hex> record ID format."""
    if not isinstance(record_id, str) or not _RECORD_ID_RE.fullmatch(record_id.strip()):
        raise ValueError("Invalid record_id: expected mem-<12hex>.")
    return record_id.strip()


def _validate_non_reparse_target(
    raw_path: Path | str,
    label: str,
    *,
    strict_resolved: bool = False,
) -> Path:
    """Resolve raw_path safely while rejecting direct or ancestor symlinks/junctions."""
    raw_text = str(raw_path).strip()
    if not raw_text or "\x00" in raw_text:
        raise ValueError(f"Invalid {label} path.")

    abs_candidate = Path(os.path.abspath(raw_text))
    if _is_reparse_or_symlink(abs_candidate):
        raise ValueError(f"{label} must not be a symlink or junction: {abs_candidate}")

    probe = abs_candidate
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if probe.exists() and _is_reparse_or_symlink(probe):
        raise ValueError(f"{label} must not reside under a symlink or junction: {probe}")

    resolved = abs_candidate.resolve(strict=strict_resolved)
    if _is_reparse_or_symlink(resolved):
        raise ValueError(f"{label} must not be a symlink or junction: {resolved}")

    if abs_candidate.exists():
        abs_norm = _canonical_norm_str(abs_candidate)
        real_norm = _canonical_norm_str(resolved)
        if abs_norm != real_norm:
            try:
                st_abs = os.lstat(str(abs_candidate))
                st_real = os.lstat(str(resolved))
                if (st_abs.st_dev, st_abs.st_ino) != (st_real.st_dev, st_real.st_ino):
                    raise ValueError(f"{label} resolved across a symlink or junction: {abs_candidate}")
            except OSError as exc:
                raise ValueError(f"Unable to verify {label} identity: {abs_candidate}") from exc

    return resolved


def resolve_memory_root(memory_root: Path | str | None = None) -> Path:
    """Resolve the user-local persistent memory root outside workspaces and disposable brain/."""
    if memory_root is not None:
        return _validate_non_reparse_target(memory_root, "Memory root", strict_resolved=False)
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            candidate = Path(local_app_data) / "UniversalAgentHarness" / "memory"
        else:
            candidate = Path.home() / "AppData" / "Local" / "UniversalAgentHarness" / "memory"
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
        base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
        candidate = base / "universal-agent-harness" / "memory"

    return _validate_non_reparse_target(candidate, "Memory root", strict_resolved=False)


def resolve_project_memory_paths(
    project_id: str,
    memory_root: Path | str | None = None,
) -> ProjectMemoryPaths:
    """Resolve and validate isolated storage paths for a single project."""
    pid = validate_project_id(project_id)
    root = resolve_memory_root(memory_root)
    projects_dir = root / "projects"
    if _is_reparse_or_symlink(projects_dir):
        raise ValueError(f"Memory projects directory must not be a symlink or junction: {projects_dir}")
    project_dir = projects_dir / pid
    if _is_reparse_or_symlink(project_dir):
        raise ValueError(f"Project memory directory must not be a symlink or junction: {project_dir}")

    return ProjectMemoryPaths(
        memory_root=root,
        project_dir=project_dir,
        db_path=project_dir / "memory.sqlite3",
        metadata_path=project_dir / "project-metadata.json",
        lock_path=project_dir / "memory.lock",
    )


def compute_content_digest(category: str, title: str, summary: str) -> str:
    """Compute canonical SHA-256 digest over normalized category, title, and summary."""
    norm_title = " ".join(title.strip().lower().split())
    norm_summary = " ".join(summary.strip().lower().split())
    payload = json.dumps(
        [category.strip(), norm_title, norm_summary],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _ensure_secure_dir(path: Path) -> None:
    """Create directory safely without following symlink/junction targets."""
    if path.exists():
        if _is_reparse_or_symlink(path) or not path.is_dir():
            raise ValueError(f"Unsafe memory directory path: {path}")
        return
    parent = path.parent
    if parent != path:
        _ensure_secure_dir(parent)
    path.mkdir(mode=0o700, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    if _is_reparse_or_symlink(path):
        raise ValueError(f"Created memory directory is unsafe symlink/junction: {path}")


@contextmanager
def _project_lock(paths: ProjectMemoryPaths) -> Iterator[None]:
    """Acquire per-project advisory lock cleanly."""
    _ensure_secure_dir(paths.project_dir)
    with state_mod._StateLock(paths.lock_path):  # noqa: SLF001
        yield


def _connect(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open SQLite connection with concurrency and integrity pragmas."""
    if read_only:
        uri = db_path.resolve(strict=True).as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    else:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000;")
    if not read_only:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _init_schema(conn: sqlite3.Connection) -> bool:
    """Initialize SQLite schema v1 and FTS5 table when supported. Returns fts5_enabled."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS memory_records (
            record_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            tags_json TEXT NOT NULL,
            paths_json TEXT NOT NULL,
            evidence_class TEXT NOT NULL,
            evidence_strength TEXT,
            status TEXT NOT NULL,
            confidence REAL NOT NULL DEFAULT 0.0,
            content_digest TEXT NOT NULL,
            conflict_key TEXT NOT NULL,
            source_conversation_id TEXT,
            source_task_id TEXT,
            source_receipt_ids_json TEXT NOT NULL,
            source_fingerprint TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            verified_at TEXT,
            last_accessed_at TEXT,
            access_count INTEGER NOT NULL DEFAULT 0,
            superseded_by TEXT,
            conflict_with_json TEXT NOT NULL DEFAULT '[]',
            quarantine_reason TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_memory_proj_status_cat
            ON memory_records (project_id, status, category);

        CREATE INDEX IF NOT EXISTS idx_memory_proj_digest
            ON memory_records (project_id, content_digest);

        CREATE INDEX IF NOT EXISTS idx_memory_proj_conflict
            ON memory_records (project_id, conflict_key);

        CREATE INDEX IF NOT EXISTS idx_memory_proj_task
            ON memory_records (project_id, source_task_id);

        CREATE TABLE IF NOT EXISTS memory_events (
            event_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            record_id TEXT,
            event_type TEXT NOT NULL,
            detail_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_memory_events_proj_time
            ON memory_events (project_id, created_at);
        """
    )

    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(memory_records)").fetchall()}
    if "evidence_strength" not in cols:
        conn.execute("ALTER TABLE memory_records ADD COLUMN evidence_strength TEXT")

    fts5_enabled = False
    try:
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                record_id UNINDEXED,
                title,
                summary,
                tags,
                paths,
                tokenize='unicode61'
            );
            """
        )
        fts5_enabled = True
    except sqlite3.OperationalError:
        fts5_enabled = False

    now = state_mod.utc_now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('created_at', ?)",
        (now,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('fts5_enabled', ?)",
        ("1" if fts5_enabled else "0"),
    )
    return fts5_enabled


def _sync_fts_row(conn: sqlite3.Connection, fts5_enabled: bool, row: dict[str, Any]) -> None:
    """Update FTS5 index row cleanly for the given record."""
    if not fts5_enabled:
        return
    try:
        conn.execute("DELETE FROM memory_fts WHERE record_id = ?", (row["record_id"],))
        if row["status"] in ("ACTIVE", "STALE", "CONFLICTED"):
            conn.execute(
                "INSERT INTO memory_fts (record_id, title, summary, tags, paths) VALUES (?, ?, ?, ?, ?)",
                (
                    row["record_id"],
                    row["title"],
                    row["summary"],
                    " ".join(row.get("tags", [])),
                    " ".join(row.get("paths", [])),
                ),
            )
    except sqlite3.OperationalError:
        pass


def _delete_fts_row(conn: sqlite3.Connection, fts5_enabled: bool, record_id: str) -> None:
    """Remove FTS5 entry for a deleted record."""
    if not fts5_enabled:
        return
    try:
        conn.execute("DELETE FROM memory_fts WHERE record_id = ?", (record_id,))
    except sqlite3.OperationalError:
        pass


def _has_fts5(conn: sqlite3.Connection) -> bool:
    """Return True if schema_meta records FTS5 enabled and table exists."""
    try:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'fts5_enabled'"
        ).fetchone()
        return bool(row and row["value"] == "1")
    except sqlite3.OperationalError:
        return False


def _load_metadata(paths: ProjectMemoryPaths) -> dict[str, Any]:
    """Read project-metadata.json safely."""
    if not paths.metadata_path.exists():
        return {}
    try:
        with paths.metadata_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {"corrupt": True}


def _save_metadata(paths: ProjectMemoryPaths, payload: dict[str, Any]) -> None:
    """Atomically write project-metadata.json."""
    state_mod._atomic_write_json(paths.metadata_path, payload)  # noqa: SLF001


def init_project_store(
    identity: ProjectIdentity,
    *,
    memory_root: Path | str | None = None,
) -> ProjectMemoryPaths:
    """Ensure project memory directory, SQLite schema, and metadata exist."""
    paths = resolve_project_memory_paths(identity.project_id, memory_root=memory_root)
    with _project_lock(paths):
        conn = _connect(paths.db_path)
        try:
            with conn:
                _init_schema(conn)
        finally:
            conn.close()

        meta = _load_metadata(paths)
        now = state_mod.utc_now_iso()
        if not meta or meta.get("corrupt"):
            meta = {
                "schemaVersion": SCHEMA_VERSION,
                "projectId": identity.project_id,
                "canonicalRoots": list(identity.canonical_roots),
                "disabled": False,
                "createdAt": now,
                "updatedAt": now,
            }
            _save_metadata(paths, meta)
        elif meta.get("canonicalRoots") != list(identity.canonical_roots):
            meta["canonicalRoots"] = list(identity.canonical_roots)
            meta["updatedAt"] = now
            _save_metadata(paths, meta)
    return paths


def is_project_disabled(
    project_id: str,
    *,
    memory_root: Path | str | None = None,
) -> bool:
    """Return True if persistent memory has been explicitly disabled for project_id."""
    paths = resolve_project_memory_paths(project_id, memory_root=memory_root)
    meta = _load_metadata(paths)
    return bool(meta.get("disabled", False))


def set_project_disabled(
    project_id: str,
    disabled: bool,
    *,
    canonical_roots: tuple[str, ...] | list[str] | None = None,
    memory_root: Path | str | None = None,
) -> dict[str, Any]:
    """Enable or disable memory storage and retrieval for a project."""
    paths = resolve_project_memory_paths(project_id, memory_root=memory_root)
    with _project_lock(paths):
        meta = _load_metadata(paths)
        now = state_mod.utc_now_iso()
        if not meta or meta.get("corrupt"):
            meta = {
                "schemaVersion": SCHEMA_VERSION,
                "projectId": validate_project_id(project_id),
                "canonicalRoots": list(canonical_roots or []),
                "disabled": bool(disabled),
                "createdAt": now,
                "updatedAt": now,
            }
        else:
            meta["disabled"] = bool(disabled)
            meta["updatedAt"] = now
        _save_metadata(paths, meta)
        return meta


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert SQLite row into validated structured record dictionary."""
    def _parse_json_list(raw: Any) -> list[str]:
        if not isinstance(raw, str):
            return []
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
        if not isinstance(parsed, list):
            return []
        return [str(x) for x in parsed if isinstance(x, str)]

    category = str(row["category"])
    title = str(row["title"])
    summary = str(row["summary"])
    status = str(row["status"])
    evidence_class = str(row["evidence_class"])
    stored_digest = str(row["content_digest"])
    expected_digest = compute_content_digest(category, title, summary)

    quarantine_reason = row["quarantine_reason"]
    if (
        category not in ALLOWED_CATEGORIES
        or status not in ALLOWED_STATUSES
        or evidence_class not in ALLOWED_EVIDENCE_CLASSES
        or stored_digest != expected_digest
    ):
        status = "QUARANTINED"
        if not quarantine_reason:
            quarantine_reason = "integrity_or_schema_mismatch"

    stored_strength = row["evidence_strength"] if "evidence_strength" in row.keys() else None
    evidence_strength = str(stored_strength) if stored_strength else derive_evidence_strength(evidence_class)

    return {
        "recordId": str(row["record_id"]),
        "projectId": str(row["project_id"]),
        "category": category,
        "title": title,
        "summary": summary,
        "tags": _parse_json_list(row["tags_json"]),
        "paths": _parse_json_list(row["paths_json"]),
        "evidenceClass": evidence_class,
        "evidenceStrength": evidence_strength,
        "status": status,
        "contentDigest": stored_digest,
        "conflictKey": str(row["conflict_key"]),
        "sourceConversationId": row["source_conversation_id"],
        "sourceTaskId": row["source_task_id"],
        "sourceReceiptIds": _parse_json_list(row["source_receipt_ids_json"]),
        "sourceFingerprint": row["source_fingerprint"],
        "createdAt": str(row["created_at"]),
        "updatedAt": str(row["updated_at"]),
        "verifiedAt": row["verified_at"],
        "lastAccessedAt": row["last_accessed_at"],
        "accessCount": int(row["access_count"]),
        "supersededBy": row["superseded_by"],
        "conflictWith": _parse_json_list(row["conflict_with_json"]),
        "quarantineReason": quarantine_reason,
    }


def _append_event(
    conn: sqlite3.Connection,
    project_id: str,
    record_id: str | None,
    event_type: str,
    detail: dict[str, Any],
) -> None:
    """Append provenance/audit event inside the active transaction."""
    conn.execute(
        """
        INSERT INTO memory_events (event_id, project_id, record_id, event_type, detail_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            f"evt-{uuid.uuid4().hex[:12]}",
            project_id,
            record_id,
            event_type,
            json.dumps(detail, ensure_ascii=False, sort_keys=True),
            state_mod.utc_now_iso(),
        ),
    )


def upsert_record(
    identity: ProjectIdentity,
    record_data: dict[str, Any],
    *,
    max_records_per_project: int = 500,
    max_db_bytes: int = 10485760,
    memory_root: Path | str | None = None,
) -> dict[str, Any]:
    """Insert or deduplicate/update a validated memory record transactionally."""
    paths = init_project_store(identity, memory_root=memory_root)
    if is_project_disabled(identity.project_id, memory_root=memory_root):
        return {"action": "disabled", "record": None}

    if paths.db_path.exists() and paths.db_path.stat().st_size > max_db_bytes:
        return {"action": "rejected_storage_cap", "record": None}

    category = str(record_data["category"])
    title = str(record_data["title"]).strip()
    summary = str(record_data["summary"]).strip()
    if category not in ALLOWED_CATEGORIES:
        raise ValueError(f"Unsupported category: {category}")
    status = str(record_data.get("status", "ACTIVE"))
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Unsupported status: {status}")
    evidence_class = str(record_data["evidenceClass"])
    if evidence_class not in ALLOWED_EVIDENCE_CLASSES:
        raise ValueError(f"Unsupported evidenceClass: {evidence_class}")
    evidence_strength = str(record_data.get("evidenceStrength") or derive_evidence_strength(evidence_class))

    tags = [str(t).strip() for t in record_data.get("tags", []) if str(t).strip()][:8]
    rel_paths = [str(p).strip() for p in record_data.get("paths", []) if str(p).strip()][:10]
    digest = compute_content_digest(category, title, summary)
    conflict_key = str(record_data.get("conflictKey") or "").strip()
    now = state_mod.utc_now_iso()
    verified_at = now if evidence_class in ("USER_APPROVED", "VERIFIED_RUNTIME", "VERIFIED_SOURCE") else None

    with _project_lock(paths):
        conn = _connect(paths.db_path)
        try:
            fts5_enabled = _has_fts5(conn)
            with conn:
                # 1. Exact digest match -> refresh verification/metadata instead of duplicating.
                existing_row = conn.execute(
                    """
                    SELECT * FROM memory_records
                    WHERE project_id = ? AND content_digest = ?
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (identity.project_id, digest),
                ).fetchone()

                if existing_row is not None:
                    existing = _row_to_dict(existing_row)
                    merged_receipts = sorted(
                        set(existing["sourceReceiptIds"])
                        | {str(r) for r in record_data.get("sourceReceiptIds", []) if str(r).strip()}
                    )
                    merged_tags = list(dict.fromkeys([*existing["tags"], *tags]))[:8]
                    merged_paths = list(dict.fromkeys([*existing["paths"], *rel_paths]))[:10]
                    new_status = status if existing["status"] in ("ACTIVE", "STALE") else existing["status"]
                    new_verified = verified_at or existing["verifiedAt"]

                    conn.execute(
                        """
                        UPDATE memory_records
                        SET tags_json = ?, paths_json = ?, status = ?, evidence_strength = ?,
                            source_receipt_ids_json = ?, source_fingerprint = ?,
                            updated_at = ?, verified_at = ?
                        WHERE record_id = ?
                        """,
                        (
                            json.dumps(merged_tags, ensure_ascii=False),
                            json.dumps(merged_paths, ensure_ascii=False),
                            new_status,
                            evidence_strength,
                            json.dumps(merged_receipts, ensure_ascii=False),
                            record_data.get("sourceFingerprint") or existing["sourceFingerprint"],
                            now,
                            new_verified,
                            existing["recordId"],
                        ),
                    )
                    updated_row = conn.execute(
                        "SELECT * FROM memory_records WHERE record_id = ?",
                        (existing["recordId"],),
                    ).fetchone()
                    updated = _row_to_dict(updated_row)
                    _sync_fts_row(conn, fts5_enabled, {
                        "record_id": updated["recordId"],
                        "status": updated["status"],
                        "title": updated["title"],
                        "summary": updated["summary"],
                        "tags": updated["tags"],
                        "paths": updated["paths"],
                    })
                    _append_event(
                        conn,
                        identity.project_id,
                        updated["recordId"],
                        "dedup_refresh",
                        {"sourceTaskId": record_data.get("sourceTaskId")},
                    )
                    return {"action": "deduplicated", "record": updated}

                # 2. Enforce per-project cap cleanly (only counting non-SUPERSEDED if needed, or total rows).
                count_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM memory_records WHERE project_id = ?",
                    (identity.project_id,),
                ).fetchone()
                total_count = int(count_row["cnt"]) if count_row else 0
                if total_count >= max_records_per_project:
                    return {"action": "rejected_record_cap", "record": None}

                # 3. Handle conflict_key matches (same semantic topic with different content).
                new_record_id = f"mem-{uuid.uuid4().hex[:12]}"
                conflict_ids: list[str] = []
                supersede_mode = bool(record_data.get("supersedeOnConflict", False))
                final_status = status

                if conflict_key:
                    prior_rows = conn.execute(
                        """
                        SELECT * FROM memory_records
                        WHERE project_id = ? AND conflict_key = ? AND status IN ('ACTIVE', 'STALE', 'CONFLICTED')
                        """,
                        (identity.project_id, conflict_key),
                    ).fetchall()
                    norm_new_summary = _normalize_equivalent_text(summary)
                    for prow in prior_rows:
                        prior = _row_to_dict(prow)
                        if prior["category"] == category and _normalize_equivalent_text(prior["summary"]) == norm_new_summary:
                            merged_receipts = sorted(
                                set(prior["sourceReceiptIds"])
                                | {str(r) for r in record_data.get("sourceReceiptIds", []) if str(r).strip()}
                            )
                            merged_tags = list(dict.fromkeys([*prior["tags"], *tags]))[:8]
                            merged_paths = list(dict.fromkeys([*prior["paths"], *rel_paths]))[:10]
                            new_verified = verified_at or prior["verifiedAt"]
                            conn.execute(
                                """
                                UPDATE memory_records
                                SET tags_json = ?, paths_json = ?, evidence_strength = ?,
                                    source_receipt_ids_json = ?, source_fingerprint = ?,
                                    updated_at = ?, verified_at = ?
                                WHERE record_id = ?
                                """,
                                (
                                    json.dumps(merged_tags, ensure_ascii=False),
                                    json.dumps(merged_paths, ensure_ascii=False),
                                    evidence_strength,
                                    json.dumps(merged_receipts, ensure_ascii=False),
                                    record_data.get("sourceFingerprint") or prior["sourceFingerprint"],
                                    now,
                                    new_verified,
                                    prior["recordId"],
                                ),
                            )
                            eq_row = conn.execute(
                                "SELECT * FROM memory_records WHERE record_id = ?",
                                (prior["recordId"],),
                            ).fetchone()
                            eq_rec = _row_to_dict(eq_row)
                            _append_event(
                                conn,
                                identity.project_id,
                                eq_rec["recordId"],
                                "equivalent_dedup",
                                {"sourceTaskId": record_data.get("sourceTaskId")},
                            )
                            return {"action": "deduplicated", "record": eq_rec}

                        if supersede_mode:
                            conn.execute(
                                """
                                UPDATE memory_records
                                SET status = 'SUPERSEDED', superseded_by = ?, updated_at = ?
                                WHERE record_id = ?
                                """,
                                (new_record_id, now, prior["recordId"]),
                            )
                            _delete_fts_row(conn, fts5_enabled, prior["recordId"])
                            _append_event(
                                conn,
                                identity.project_id,
                                prior["recordId"],
                                "superseded",
                                {"supersededBy": new_record_id},
                            )
                        else:
                            conflict_ids.append(prior["recordId"])
                            prior_conflicts = list(dict.fromkeys([*prior["conflictWith"], new_record_id]))
                            conn.execute(
                                """
                                UPDATE memory_records
                                SET status = 'CONFLICTED', conflict_with_json = ?, updated_at = ?
                                WHERE record_id = ?
                                """,
                                (json.dumps(prior_conflicts, ensure_ascii=False), now, prior["recordId"]),
                            )
                    if conflict_ids and not supersede_mode:
                        final_status = "CONFLICTED"

                conn.execute(
                    """
                    INSERT INTO memory_records (
                        record_id, project_id, category, title, summary,
                        tags_json, paths_json, evidence_class, evidence_strength, status, confidence,
                        content_digest, conflict_key, source_conversation_id, source_task_id,
                        source_receipt_ids_json, source_fingerprint,
                        created_at, updated_at, verified_at, last_accessed_at,
                        access_count, superseded_by, conflict_with_json, quarantine_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_record_id,
                        identity.project_id,
                        category,
                        title,
                        summary,
                        json.dumps(tags, ensure_ascii=False),
                        json.dumps(rel_paths, ensure_ascii=False),
                        evidence_class,
                        evidence_strength,
                        final_status,
                        0.0,
                        digest,
                        conflict_key,
                        record_data.get("sourceConversationId"),
                        record_data.get("sourceTaskId"),
                        json.dumps(
                            [str(r) for r in record_data.get("sourceReceiptIds", []) if str(r).strip()],
                            ensure_ascii=False,
                        ),
                        record_data.get("sourceFingerprint"),
                        now,
                        now,
                        verified_at,
                        None,
                        0,
                        None,
                        json.dumps(conflict_ids, ensure_ascii=False),
                        None,
                    ),
                )
                inserted_row = conn.execute(
                    "SELECT * FROM memory_records WHERE record_id = ?",
                    (new_record_id,),
                ).fetchone()
                inserted = _row_to_dict(inserted_row)
                _sync_fts_row(conn, fts5_enabled, {
                    "record_id": inserted["recordId"],
                    "status": inserted["status"],
                    "title": inserted["title"],
                    "summary": inserted["summary"],
                    "tags": inserted["tags"],
                    "paths": inserted["paths"],
                })
                _append_event(
                    conn,
                    identity.project_id,
                    new_record_id,
                    "inserted",
                    {
                        "category": category,
                        "evidenceClass": evidence_class,
                        "status": final_status,
                        "sourceTaskId": record_data.get("sourceTaskId"),
                    },
                )
                return {
                    "action": "conflicted" if final_status == "CONFLICTED" else "inserted",
                    "record": inserted,
                }
        finally:
            conn.close()


def get_record(
    project_id: str,
    record_id: str,
    *,
    memory_root: Path | str | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Return (record_dict, provenance_events) for a single record in project_id."""
    pid = validate_project_id(project_id)
    rid = validate_record_id(record_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists():
        return None, []
    conn = _connect(paths.db_path, read_only=True)
    try:
        row = conn.execute(
            "SELECT * FROM memory_records WHERE project_id = ? AND record_id = ?",
            (pid, rid),
        ).fetchone()
        if row is None:
            return None, []
        ev_rows = conn.execute(
            "SELECT * FROM memory_events WHERE project_id = ? AND record_id = ? ORDER BY created_at ASC",
            (pid, rid),
        ).fetchall()
        events = []
        for ev in ev_rows:
            try:
                detail = json.loads(ev["detail_json"])
            except ValueError:
                detail = {}
            events.append({
                "eventId": ev["event_id"],
                "eventType": ev["event_type"],
                "detail": detail,
                "createdAt": ev["created_at"],
            })
        return _row_to_dict(row), events
    except sqlite3.DatabaseError:
        return None, []
    finally:
        conn.close()


def list_records(
    project_id: str,
    *,
    category: str | None = None,
    status: str | None = None,
    limit: int = 200,
    memory_root: Path | str | None = None,
) -> list[dict[str, Any]]:
    """List records for project_id without opening or mutating other projects."""
    pid = validate_project_id(project_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists():
        return []
    clauses = ["project_id = ?"]
    params: list[Any] = [pid]
    if category:
        clauses.append("category = ?")
        params.append(category)
    if status:
        clauses.append("status = ?")
        params.append(status)
    params.append(max(1, min(limit, 1000)))
    sql = f"SELECT * FROM memory_records WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?"

    conn = _connect(paths.db_path, read_only=True)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_dict(r) for r in rows]
    except sqlite3.DatabaseError:
        return []
    finally:
        conn.close()


def search_candidates(
    project_id: str,
    query_text: str,
    *,
    limit: int = 25,
    include_non_active: bool = False,
    memory_root: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Retrieve candidate ACTIVE records (or non-active when requested) using FTS5/LIKE."""
    pid = validate_project_id(project_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists() or is_project_disabled(pid, memory_root=memory_root):
        return []

    tokens = extract_meaningful_query_tokens(query_text)[:10]
    if not tokens:
        return []

    allowed_statuses_sql = (
        "('ACTIVE', 'STALE', 'CONFLICTED')" if include_non_active else "('ACTIVE')"
    )
    conn = _connect(paths.db_path, read_only=True)
    try:
        results_by_id: dict[str, dict[str, Any]] = {}
        if _has_fts5(conn):
            fts_query = " OR ".join(f'"{tok.replace(chr(34), "")}"' for tok in tokens)
            try:
                rows = conn.execute(
                    f"""
                    SELECT r.*
                    FROM memory_fts f
                    JOIN memory_records r ON r.record_id = f.record_id
                    WHERE r.project_id = ?
                      AND r.status IN {allowed_statuses_sql}
                      AND memory_fts MATCH ?
                    ORDER BY bm25(memory_fts) ASC, r.updated_at DESC
                    LIMIT ?
                    """,
                    (pid, fts_query, limit),
                ).fetchall()
                for row in rows:
                    rec = _row_to_dict(row)
                    if rec["status"] == "ACTIVE" or (include_non_active and rec["status"] != "QUARANTINED"):
                        results_by_id[rec["recordId"]] = rec
            except sqlite3.OperationalError:
                pass

        # Fallback / supplement for short metadata queries (paths, stacks, or disabled FTS5).
        if len(results_by_id) < limit:
            like_clauses = []
            like_params: list[Any] = [pid]
            for tok in tokens[:5]:
                pat = f"%{tok}%"
                like_clauses.append(
                    "(LOWER(title) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(tags_json) LIKE ? OR LOWER(paths_json) LIKE ?)"
                )
                like_params.extend([pat, pat, pat, pat])
            like_params.append(limit)
            rows = conn.execute(
                f"""
                SELECT * FROM memory_records
                WHERE project_id = ?
                  AND status IN {allowed_statuses_sql}
                  AND ({' OR '.join(like_clauses)})
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                tuple(like_params),
            ).fetchall()
            for row in rows:
                rec = _row_to_dict(row)
                if rec["status"] == "ACTIVE" or (include_non_active and rec["status"] != "QUARANTINED"):
                    results_by_id.setdefault(rec["recordId"], rec)

        return list(results_by_id.values())[:limit]
    except sqlite3.DatabaseError:
        return []
    finally:
        conn.close()


def mark_record_status(
    project_id: str,
    record_id: str,
    status: str,
    *,
    reason: str | None = None,
    memory_root: Path | str | None = None,
) -> bool:
    """Update lifecycle status for an existing record safely."""
    pid = validate_project_id(project_id)
    rid = validate_record_id(record_id)
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Unsupported status: {status}")
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists():
        return False

    with _project_lock(paths):
        conn = _connect(paths.db_path)
        try:
            fts5_enabled = _has_fts5(conn)
            with conn:
                row = conn.execute(
                    "SELECT * FROM memory_records WHERE project_id = ? AND record_id = ?",
                    (pid, rid),
                ).fetchone()
                if row is None:
                    return False
                now = state_mod.utc_now_iso()
                prior_superseded_by = row["superseded_by"]
                if status == "ACTIVE":
                    conn.execute(
                        """
                        UPDATE memory_records
                        SET status = ?, superseded_by = NULL, conflict_with_json = '[]',
                            quarantine_reason = NULL, updated_at = ?
                        WHERE project_id = ? AND record_id = ?
                        """,
                        (status, now, pid, rid),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE memory_records
                        SET status = ?, quarantine_reason = COALESCE(?, quarantine_reason), updated_at = ?
                        WHERE project_id = ? AND record_id = ?
                        """,
                        (status, reason, now, pid, rid),
                    )
                updated_row = conn.execute(
                    "SELECT * FROM memory_records WHERE project_id = ? AND record_id = ?",
                    (pid, rid),
                ).fetchone()
                updated = _row_to_dict(updated_row)
                _sync_fts_row(conn, fts5_enabled, {
                    "record_id": updated["recordId"],
                    "status": updated["status"],
                    "title": updated["title"],
                    "summary": updated["summary"],
                    "tags": updated["tags"],
                    "paths": updated["paths"],
                })
                event_detail: dict[str, Any] = {"status": status, "reason": reason}
                if status == "ACTIVE" and prior_superseded_by:
                    event_detail["clearedSupersededBy"] = prior_superseded_by
                _append_event(conn, pid, rid, "status_changed", event_detail)
                return True
        finally:
            conn.close()


def record_access(
    project_id: str,
    record_ids: list[str],
    *,
    memory_root: Path | str | None = None,
) -> None:
    """Increment access counters and lastAccessedAt cleanly for retrieved records."""
    if not record_ids:
        return
    pid = validate_project_id(project_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists():
        return
    valid_ids = [validate_record_id(rid) for rid in record_ids]
    now = state_mod.utc_now_iso()
    with _project_lock(paths):
        conn = _connect(paths.db_path)
        try:
            with conn:
                for rid in valid_ids:
                    conn.execute(
                        """
                        UPDATE memory_records
                        SET last_accessed_at = ?, access_count = access_count + 1
                        WHERE project_id = ? AND record_id = ?
                        """,
                        (now, pid, rid),
                    )
        finally:
            conn.close()


def remove_record(
    project_id: str,
    record_id: str,
    *,
    memory_root: Path | str | None = None,
) -> bool:
    """Delete a specific record permanently from the project's SQLite store."""
    pid = validate_project_id(project_id)
    rid = validate_record_id(record_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists():
        return False
    with _project_lock(paths):
        conn = _connect(paths.db_path)
        try:
            fts5_enabled = _has_fts5(conn)
            with conn:
                cur = conn.execute(
                    "DELETE FROM memory_records WHERE project_id = ? AND record_id = ?",
                    (pid, rid),
                )
                if cur.rowcount == 0:
                    return False
                _delete_fts_row(conn, fts5_enabled, rid)
                _append_event(conn, pid, rid, "deleted", {})
                return True
        finally:
            conn.close()


def clear_project_memory(
    project_id: str,
    *,
    memory_root: Path | str | None = None,
) -> int:
    """Delete all memory records for project_id and return count removed."""
    pid = validate_project_id(project_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists():
        return 0
    with _project_lock(paths):
        conn = _connect(paths.db_path)
        try:
            fts5_enabled = _has_fts5(conn)
            with conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM memory_records WHERE project_id = ?",
                    (pid,),
                ).fetchone()
                removed = int(row["cnt"]) if row else 0
                conn.execute("DELETE FROM memory_records WHERE project_id = ?", (pid,))
                if fts5_enabled:
                    try:
                        conn.execute("DELETE FROM memory_fts")
                    except sqlite3.OperationalError:
                        pass
                _append_event(conn, pid, None, "cleared_project", {"removedCount": removed})
                return removed
        finally:
            conn.close()


def export_project_memory(
    project_id: str,
    *,
    memory_root: Path | str | None = None,
) -> dict[str, Any]:
    """Export sanitized, portable JSON representation of a project's memory."""
    pid = validate_project_id(project_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    meta = _load_metadata(paths)
    records = list_records(pid, limit=1000, memory_root=memory_root)
    sanitized_records: list[dict[str, Any]] = []
    for rec in records:
        if rec["status"] == "QUARANTINED":
            continue
        copy = dict(rec)
        copy["title"] = receipts_mod.sanitize_output(copy["title"], max_bytes=200)
        copy["summary"] = receipts_mod.sanitize_output(copy["summary"], max_bytes=600)
        sanitized_records.append(copy)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "exportedAt": state_mod.utc_now_iso(),
        "projectId": pid,
        "disabled": bool(meta.get("disabled", False)),
        "recordCount": len(sanitized_records),
        "records": sanitized_records,
    }


def backup_project_memory(
    project_id: str,
    destination_file: Path | str,
    *,
    memory_root: Path | str | None = None,
) -> Path:
    """Create a consistent SQLite backup file for project_id."""
    pid = validate_project_id(project_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    if not paths.db_path.exists():
        raise FileNotFoundError(f"No memory database exists for project {pid}.")
    dest = _validate_non_reparse_target(destination_file, "Backup destination", strict_resolved=False)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _project_lock(paths):
        src_conn = _connect(paths.db_path, read_only=True)
        dst_conn = sqlite3.connect(str(dest), timeout=5.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
    return dest


def restore_project_memory(
    project_id: str,
    source_file: Path | str,
    *,
    memory_root: Path | str | None = None,
) -> int:
    """Restore a project's SQLite memory store safely after validating integrity and project_id."""
    pid = validate_project_id(project_id)
    src = _validate_non_reparse_target(source_file, "Backup source", strict_resolved=False)
    if not src.exists() or not src.is_file():
        raise ValueError(f"Invalid backup source file: {src}")

    probe = _connect(src, read_only=True)
    try:
        chk = probe.execute("PRAGMA integrity_check").fetchone()
        if not chk or chk[0] != "ok":
            raise ValueError("Backup database failed SQLite integrity_check.")
        mismatched = probe.execute(
            "SELECT COUNT(*) AS cnt FROM memory_records WHERE project_id != ?",
            (pid,),
        ).fetchone()
        if mismatched and int(mismatched["cnt"]) > 0:
            raise ValueError("Backup contains records from a different projectId; restore refused.")
        row_cnt = probe.execute("SELECT COUNT(*) AS cnt FROM memory_records").fetchone()
        count = int(row_cnt["cnt"]) if row_cnt else 0
    finally:
        probe.close()

    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    with _project_lock(paths):
        _ensure_secure_dir(paths.project_dir)
        tmp_restore = paths.project_dir / f"memory.restore.{uuid.uuid4().hex[:8]}.sqlite3"
        shutil.copy2(src, tmp_restore)
        os.replace(tmp_restore, paths.db_path)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(paths.db_path) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        conn = _connect(paths.db_path)
        try:
            with conn:
                _init_schema(conn)
                _append_event(conn, pid, None, "restored_backup", {"restoredRecords": count})
        finally:
            conn.close()
    return count


def get_project_stats(
    project_id: str,
    *,
    memory_root: Path | str | None = None,
) -> dict[str, Any]:
    """Return compact inspection summary for a project's memory store."""
    pid = validate_project_id(project_id)
    paths = resolve_project_memory_paths(pid, memory_root=memory_root)
    meta = _load_metadata(paths)
    db_exists = paths.db_path.exists()
    db_bytes = paths.db_path.stat().st_size if db_exists else 0
    records = list_records(pid, limit=1000, memory_root=memory_root) if db_exists else []
    by_category: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for rec in records:
        by_category[rec["category"]] = by_category.get(rec["category"], 0) + 1
        by_status[rec["status"]] = by_status.get(rec["status"], 0) + 1
    return {
        "projectId": pid,
        "memoryRoot": str(paths.memory_root),
        "dbPath": str(paths.db_path),
        "dbExists": db_exists,
        "dbBytes": db_bytes,
        "disabled": bool(meta.get("disabled", False)),
        "canonicalRoots": meta.get("canonicalRoots", []),
        "totalRecords": len(records),
        "byCategory": by_category,
        "byStatus": by_status,
    }
