"""PreToolUse governance hook for the Universal Agent Harness.

Evaluates tool invocations deterministically when the harness is active for
the current conversationId. Uses the documented PreToolUse `decision: "allow"`
pass-through when inactive or for routine in-scope operations so Antigravity
delegates to subsequent hooks and its native permission engine / OS sandbox.
Fails closed with `decision: "deny"` on errors, corrupted state, or governed
high-risk operations (because `ask`/`force_ask` do not provide reliable
interactive gating in the tested runtime).

Note: Command-line inspection is a defense-in-depth heuristic layer and does
not replace Antigravity's native OS terminal sandbox or native permission engine,
which remain the primary security boundaries.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
_PLUGIN_ROOT = _SCRIPT_DIR.parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import state as state_mod  # noqa: E402

_DEFAULT_POLICY_PATH = _PLUGIN_ROOT / "config" / "governance_policy.json"

_SAFE_ROUTINE_DECISIONS = frozenset({"allow", "deny"})


def _enforce_deny_decision(_configured: Any = None) -> str:
    """Enforce deterministic fail-closed denial without emitting ask/force_ask/deny_unless_prior_grant."""
    return "deny"
_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "delete_file",
    }
)
_PATH_ARG_KEYS = (
    "Path",
    "path",
    "TargetFile",
    "AbsolutePath",
    "file_path",
    "DirectoryPath",
    "SearchPath",
    "search_path",
)
_CMD_ARG_KEYS = ("CommandLine", "command", "cmd")
_MUTATING_VERBS = frozenset(
    {
        "rm",
        "unlink",
        "rmdir",
        "rd",
        "del",
        "erase",
        "mv",
        "move",
        "cp",
        "copy",
        "xcopy",
        "robocopy",
        "ren",
        "rename",
        "mklink",
        "chmod",
        "chown",
        "icacls",
        "takeown",
        "truncate",
        "touch",
        "tee",
        "dd",
        "install",
        "remove-item",
        "ri",
        "move-item",
        "mi",
        "copy-item",
        "ci",
        "rename-item",
        "rni",
        "set-content",
        "sc",
        "add-content",
        "ac",
        "out-file",
        "new-item",
        "ni",
        "clear-content",
        "clc",
        "tee-object",
    }
)
_CD_VERBS = frozenset({"cd", "chdir", "pushd", "set-location", "sl"})
_NULL_TARGETS = frozenset({"nul", "nul:", "/dev/null", "con", "stdout", "stderr"})
_PROTECTED_FILENAMES = frozenset(
    {
        "hooks.json",
        "plugin.json",
        "governance_policy.json",
        "session.json",
        "session.lock",
        ".env",
        ".git-credentials",
        ".npmrc",
        ".pypirc",
        ".netrc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "credentials.json",
    }
)
_INLINE_WRITE_MARKERS = (
    "write_text",
    "write_bytes",
    "unlink",
    "rmtree",
    "os.remove",
    "shutil.",
    "open(",
    "writefile",
    "writefilesync",
    "appendfilesync",
    "rmsync",
    "unlinksync",
    "set-content",
    "add-content",
    "out-file",
    "remove-item",
)


def _log_diag(message: str) -> None:
    """Emit safe diagnostics to stderr without touching stdout."""
    sys.stderr.write(f"[uah:pre_tool] {message}\n")


def load_policy(policy_path: Path | None = None) -> dict[str, Any]:
    """Load centralized governance_policy.json."""
    target = policy_path or _DEFAULT_POLICY_PATH
    with target.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("governance_policy.json must be a JSON object.")
    return data


def _expand_home_placeholders(raw: str) -> str:
    """Expand common POSIX and Windows home directory placeholders safely."""
    s = raw.strip()
    s_lower = s.lower()
    home = os.path.expanduser("~")
    for prefix in ("%userprofile%", "$env:userprofile", "${home}", "$home"):
        if s_lower == prefix:
            return home
        if s_lower.startswith(prefix + "/") or s_lower.startswith(prefix + "\\"):
            return home + s[len(prefix):]
    return os.path.expanduser(s)


def _normalize_path(raw: str, cwd: str | None = None) -> Path:
    """Resolve a path string canonically, expanding home placeholders and resolving against cwd."""
    cleaned = raw.strip()
    if "\x00" in cleaned:
        raise ValueError("Path contains NUL byte.")
    expanded = _expand_home_placeholders(cleaned)
    p = Path(expanded)
    if not p.is_absolute() and cwd:
        p = Path(cwd) / p
    return p.resolve(strict=False)


def _norm_key(p: Path) -> str:
    """Return case-normalized string on Windows for safe prefix checks."""
    text = str(p)
    return text.lower() if os.name == "nt" else text


def _is_under(candidate: Path, root: Path) -> bool:
    """Return True if candidate equals or resides inside root."""
    try:
        cand_norm = Path(_norm_key(candidate))
        root_norm = Path(_norm_key(root))
        return cand_norm == root_norm or cand_norm.is_relative_to(root_norm)
    except ValueError:
        return False


def _extract_path_args(args: dict[str, Any]) -> list[str]:
    """Extract candidate file/directory paths from structured tool arguments."""
    paths: list[str] = []
    for key in _PATH_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    return paths


def _extract_mcp_candidate_paths(args: dict[str, Any], depth: int = 0) -> list[str]:
    """Extract path-like string arguments from MCP tool payloads conservatively."""
    if depth > 3 or not isinstance(args, dict):
        return []
    found: list[str] = []
    for key, val in args.items():
        key_lower = str(key).lower()
        if isinstance(val, str):
            s = val.strip()
            if not s or len(s) > 1024:
                continue
            if (
                any(k in key_lower for k in ("path", "file", "dir", "target", "uri", "root", "folder"))
                or "/" in s
                or "\\" in s
                or s.lower() in _PROTECTED_FILENAMES
                or s.lower().startswith(".env")
            ):
                found.append(s)
        elif isinstance(val, dict):
            found.extend(_extract_mcp_candidate_paths(val, depth + 1))
        elif isinstance(val, list):
            for item in val[:20]:
                if isinstance(item, str) and ("/" in item or "\\" in item or item.lower().startswith(".env")):
                    found.append(item.strip())
                elif isinstance(item, dict):
                    found.extend(_extract_mcp_candidate_paths(item, depth + 1))
    return found


def _extract_command(args: dict[str, Any]) -> str:
    """Extract command line text from structured run_command arguments."""
    for key in _CMD_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str):
            return val
    return ""


def _is_sensitive_file(candidate: Path, policy: dict[str, Any]) -> tuple[bool, str]:
    """Check whether candidate refers to an actual credential/key/env file.

    Explicitly avoids false positives on documentation, schemas, templates,
    and ordinary code files containing words like 'secret', 'key', or 'config'.
    """
    import re

    sens = policy.get("sensitive_files", {})
    name_lower = candidate.name.lower()
    parts_lower = {part.lower() for part in candidate.parts}

    safe_suffixes = tuple(s.lower() for s in sens.get("safe_env_suffixes", []))
    safe_dirs = set(d.lower() for d in sens.get("safe_fixture_dir_segments", []))

    for exact in sens.get("exact_basenames", []):
        if name_lower == exact.lower():
            return True, f"Protected credential or environment file ({candidate.name})."

    env_prefix = str(sens.get("env_prefix", ".env.")).lower()
    if name_lower.startswith(env_prefix):
        if any(name_lower.endswith(suf) for suf in safe_suffixes):
            return False, ""
        return True, f"Protected environment configuration ({candidate.name})."

    for ext in sens.get("private_key_extensions", []):
        if name_lower.endswith(ext.lower()):
            if parts_lower & safe_dirs:
                return False, ""
            return True, f"Private key or certificate store ({candidate.name})."

    for pattern in sens.get("credential_json_patterns", []):
        if re.fullmatch(pattern, name_lower):
            if parts_lower & safe_dirs:
                return False, ""
            return True, f"Credential JSON artifact ({candidate.name})."

    return False, ""


def _check_protected_roots(
    candidate: Path,
    is_write: bool,
    policy: dict[str, Any],
    artifact_dir: str | None,
    plugin_root: Path,
) -> tuple[str, str] | None:
    """Check canonical path against protected harness, config, skill, and credential roots."""
    if is_write and _is_under(candidate, plugin_root.resolve(strict=False)):
        return "deny", "Modifying Universal Agent Harness core plugin files is prohibited while active."

    if is_write and artifact_dir:
        harness_state_dir = _normalize_path(artifact_dir) / "harness"
        if _is_under(candidate, harness_state_dir):
            return "deny", "Direct modification of conversation harness state files is prohibited."

    roots = policy.get("protected_directories", {})

    artifact_resolved = _normalize_path(artifact_dir) if artifact_dir else None
    for raw_root in roots.get("global_config_roots", []):
        root_path = _normalize_path(raw_root)
        if _is_under(candidate, root_path):
            if artifact_resolved and _is_under(candidate, artifact_resolved):
                continue
            if is_write:
                return "deny", f"Modifying global Antigravity configuration ({root_path.name}) is prohibited."
            return "deny", f"Reading protected Antigravity configuration ({root_path.name}) is denied while the harness is active."

    if is_write:
        for raw_root in roots.get("skill_library_roots", []):
            root_path = _normalize_path(raw_root)
            if _is_under(candidate, root_path):
                return "deny", f"Modifying existing skill library ({root_path.name}) is prohibited."

    for raw_root in roots.get("credential_roots", []):
        root_path = _normalize_path(raw_root)
        if _is_under(candidate, root_path):
            if is_write:
                return "deny", f"Modifying credential directory ({root_path.name}) is prohibited."
            return "deny", f"Accessing credential directory ({root_path.name}) is denied while the harness is active."

    sens_hit, sens_reason = _is_sensitive_file(candidate, policy)
    if sens_hit:
        if is_write:
            return "deny", f"Modifying sensitive resource is prohibited: {sens_reason}"
        return "deny", f"Reading sensitive resource is denied while the harness is active: {sens_reason}"

    return None


def _check_workspace_boundary(
    candidate: Path,
    workspace_paths: list[str],
    artifact_dir: str | None,
) -> bool:
    """Return True if candidate is inside an approved workspace or conversation artifact dir."""
    allowed_roots = [_normalize_path(w) for w in workspace_paths if isinstance(w, str) and w.strip()]
    if artifact_dir:
        allowed_roots.append(_normalize_path(artifact_dir))
    return any(_is_under(candidate, root) for root in allowed_roots)


def _lex_command_segments(cmd: str) -> list[list[tuple[str, str]]]:
    """Tokenize a shell command line into segments while preserving quoted paths and redirections.

    Recognizes single/double quotes, unquoted redirection operators (even without
    surrounding spaces like `echo x>hooks.json`), FD duplications (`2>&1`), and
    statement separators (`&&`, `||`, `;`, `|`, `&`, newlines).
    """
    segments: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    buf: list[str] = []
    in_word = False
    n = len(cmd)
    i = 0

    def flush_word() -> None:
        nonlocal in_word
        if in_word:
            current.append(("WORD", "".join(buf)))
            buf.clear()
            in_word = False

    def flush_segment() -> None:
        flush_word()
        if current:
            segments.append(list(current))
            current.clear()

    while i < n:
        ch = cmd[i]

        if ch.isspace():
            if ch in ("\n", "\r"):
                flush_segment()
            else:
                flush_word()
            i += 1
            continue

        # Double-quoted span (joins adjacent word prefix like -Path:"C:\a b\c").
        if ch == '"':
            in_word = True
            i += 1
            while i < n:
                c = cmd[i]
                if c == "`" and i + 1 < n and cmd[i + 1] == '"':
                    buf.append('"')
                    i += 2
                    continue
                if c == "\\" and i + 1 < n and cmd[i + 1] == '"':
                    # Treat \" as an escaped quote only if another " follows and it's not \\".
                    prev_bs = i > 0 and cmd[i - 1] == "\\"
                    if not prev_bs and '"' in cmd[i + 2:]:
                        buf.append('"')
                        i += 2
                        continue
                if c == '"':
                    i += 1
                    break
                buf.append(c)
                i += 1
            continue

        # Single-quoted span.
        if ch == "'":
            in_word = True
            i += 1
            while i < n:
                c = cmd[i]
                if c == "'":
                    if i + 1 < n and cmd[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(c)
                i += 1
            continue

        # Separators: &&, ||, ;, |, standalone &
        if ch == ";":
            flush_segment()
            i += 1
            continue
        if ch == "|":
            flush_segment()
            i += 2 if (i + 1 < n and cmd[i + 1] == "|") else 1
            continue
        if ch == "&":
            # Check &>, &>>, &&, or standalone &
            if i + 1 < n and cmd[i + 1] == "&":
                flush_segment()
                i += 2
                continue
            if i + 1 < n and cmd[i + 1] == ">":
                flush_word()
                op = "&>>" if (i + 2 < n and cmd[i + 2] == ">") else "&>"
                current.append(("REDIR_OUT", op))
                i += len(op)
                continue
            flush_segment()
            i += 1
            continue

        # Stream-prefixed redirection (0<, 1>, 2>>, *>, etc.) when at word boundary.
        if not in_word and ch in ("0", "1", "2", "*") and i + 1 < n and cmd[i + 1] in (">", "<"):
            rest = cmd[i + 1:]
            if rest.startswith(">&1") or rest.startswith(">&2") or rest.startswith("<&0"):
                current.append(("FD_DUP", cmd[i:i + 4]))
                i += 4
                continue
            if ch in ("1", "2", "*") and rest.startswith(">>"):
                current.append(("REDIR_OUT", ch + ">>"))
                i += 3
                continue
            if ch in ("1", "2", "*") and rest.startswith(">|"):
                current.append(("REDIR_OUT", ch + ">|"))
                i += 3
                continue
            if ch in ("1", "2", "*") and rest.startswith(">"):
                current.append(("REDIR_OUT", ch + ">"))
                i += 2
                continue
            if ch == "0" and rest.startswith("<"):
                current.append(("REDIR_IN", "0<"))
                i += 2
                continue

        # Unprefixed redirection operators: >>, >|, >&1, >&2, >, <<, <
        if ch == ">":
            flush_word()
            if cmd[i:].startswith(">&1") or cmd[i:].startswith(">&2"):
                current.append(("FD_DUP", cmd[i:i + 3]))
                i += 3
                continue
            if i + 1 < n and cmd[i + 1] in (">", "|"):
                current.append(("REDIR_OUT", cmd[i:i + 2]))
                i += 2
                continue
            current.append(("REDIR_OUT", ">"))
            i += 1
            continue

        if ch == "<":
            flush_word()
            if cmd[i:].startswith("<&0"):
                current.append(("FD_DUP", cmd[i:i + 3]))
                i += 3
                continue
            if i + 1 < n and cmd[i + 1] == "<":
                current.append(("REDIR_IN", "<<"))
                i += 2
                continue
            current.append(("REDIR_IN", "<"))
            i += 1
            continue

        in_word = True
        buf.append(ch)
        i += 1

    flush_segment()
    return segments


def _extract_param_value(token: str) -> str | None:
    """Extract path-like RHS from flag=value or -Param:value without splitting C:\\ drive paths."""
    if not token.startswith("-"):
        return None
    for sep in ("=", ":"):
        idx = token.find(sep)
        if idx > 1 and idx + 1 < len(token):
            rhs = token[idx + 1:].strip().strip("\"'")
            if rhs:
                return rhs
    return None


def _is_skill_script_path(raw_or_resolved: str) -> bool:
    """Return True if path targets a script under a skill or plugin scripts/ directory."""
    import re

    posix = raw_or_resolved.replace("\\", "/").lower()
    if re.search(r"(?:^|/)(?:\.agents|\.gemini/config)/(?:skills|plugins)/.+?/scripts/", posix):
        return True
    if re.search(r"(?:^|/)skills/[^/]+/scripts/", posix):
        return True
    return False


def _inspect_inline_code(
    inline_text: str,
    policy: dict[str, Any],
    plugin_root: Path,
) -> tuple[str, str] | None:
    """Inspect python -c / node -e / inline scripts for protected file mutation."""
    lowered = inline_text.lower()
    has_write_marker = any(marker in lowered for marker in _INLINE_WRITE_MARKERS) or (">" in lowered and "=" not in lowered)
    if not has_write_marker:
        return None

    for name in _PROTECTED_FILENAMES:
        if name in lowered:
            return "deny", f"Inline script attempts to write or delete protected file ({name})."

    plugin_posix = plugin_root.resolve(strict=False).as_posix().lower()
    if plugin_posix in lowered or str(plugin_root.resolve(strict=False)).lower() in lowered:
        return "deny", "Inline script attempts to modify protected harness plugin files."

    roots = policy.get("protected_directories", {})
    for group in ("global_config_roots", "skill_library_roots", "credential_roots"):
        for raw_root in roots.get(group, []):
            resolved_posix = _normalize_path(raw_root).as_posix().lower()
            if resolved_posix in lowered or raw_root.lower() in lowered:
                return "deny", "Inline script attempts to modify protected directory."
    return None


def _inspect_command_targets(
    cmd: str,
    cwd: str | None,
    policy: dict[str, Any],
    artifact_dir: str | None,
    plugin_root: Path,
    depth: int = 0,
) -> tuple[str, str] | None:
    """Detect shell commands referencing protected paths, redirections, or skill scripts."""
    if not cmd or depth > 2:
        return None

    segments = _lex_command_segments(cmd)
    effective_cwd = cwd

    for segment in segments:
        words = [val for kind, val in segment if kind == "WORD"]
        if not words:
            continue

        raw_verb = Path(words[0]).name.lower()
        verb = raw_verb[:-4] if raw_verb.endswith(".exe") else raw_verb

        # Track cd / pushd / Set-Location across chained segments.
        if verb in _CD_VERBS:
            for arg in words[1:]:
                if not arg.startswith("-") and not arg.startswith("/"):
                    try:
                        effective_cwd = str(_normalize_path(arg, effective_cwd))
                    except (OSError, ValueError):
                        pass
                    break
            continue

        # Unwrap nested shell commands (cmd /c "...", powershell -Command "...", bash -c "...").
        if verb in ("cmd", "powershell", "pwsh", "sh", "bash"):
            for idx, arg in enumerate(words[1:], start=1):
                if arg.lower() in ("/c", "-c", "-command") and idx + 1 < len(words):
                    nested = _inspect_command_targets(
                        " ".join(words[idx + 1:]),
                        effective_cwd,
                        policy,
                        artifact_dir,
                        plugin_root,
                        depth=depth + 1,
                    )
                    if nested is not None:
                        return nested
                    break

        # Inspect inline interpreter payloads (python -c, node -e).
        if verb in ("python", "python3", "py", "node"):
            for idx, arg in enumerate(words[1:], start=1):
                if arg.lower() in ("-c", "-e") and idx + 1 < len(words):
                    inline_hit = _inspect_inline_code(words[idx + 1], policy, plugin_root)
                    if inline_hit is not None:
                        return inline_hit
                    break

        # Check segment-level mutation intent.
        seg_is_mutating = verb in _MUTATING_VERBS
        if verb == "sed" and any(w == "-i" or w.startswith("-i") for w in words[1:]):
            seg_is_mutating = True
        if verb == "git" and len(words) > 1 and words[1].lower() in ("rm", "mv", "clean", "checkout", "reset"):
            seg_is_mutating = True

        # Collect (token, is_write_target, is_skill_candidate) pairs from segment.
        candidates: list[tuple[str, bool]] = []
        i = 0
        while i < len(segment):
            kind, val = segment[i]
            if kind == "REDIR_OUT":
                if i + 1 < len(segment) and segment[i + 1][0] == "WORD":
                    target = segment[i + 1][1]
                    if target.strip().lower() not in _NULL_TARGETS:
                        candidates.append((target, True))
                    # Also handle unquoted paths containing spaces after redirection.
                    j = i + 2
                    joined = [target]
                    while j < len(segment) and segment[j][0] == "WORD":
                        joined.append(segment[j][1])
                        candidates.append((" ".join(joined), True))
                        j += 1
                    i += 2
                    continue
                i += 1
                continue
            if kind == "REDIR_IN":
                if i + 1 < len(segment) and segment[i + 1][0] == "WORD":
                    candidates.append((segment[i + 1][1], False))
                    i += 2
                    continue
                i += 1
                continue
            if kind == "WORD":
                if i == 0:
                    # Executable itself could be a quoted skill script (e.g. & "C:\...\.agents\skills\x\scripts\y.ps1")
                    candidates.append((val, False))
                else:
                    param_val = _extract_param_value(val)
                    if param_val is not None:
                        candidates.append((param_val, seg_is_mutating))
                    elif not val.startswith("-"):
                        candidates.append((val, seg_is_mutating))
            i += 1

        for token, is_write_target in candidates:
            if not token or token.lower() in _NULL_TARGETS:
                continue

            # Reject NUL byte injection safely.
            if "\x00" in token:
                return "deny", "Command contains invalid NUL byte in path argument; denied while active."

            # Check quoted/unquoted skill script paths (including spaces in skill names).
            if _is_skill_script_path(token):
                return "deny", "Executing scripts inside skill directories is denied while the harness is active."

            try:
                cand = _normalize_path(token, effective_cwd)
            except (OSError, ValueError):
                continue

            if _is_skill_script_path(str(cand)):
                return "deny", "Executing scripts inside skill directories is denied while the harness is active."

            hit = _check_protected_roots(
                cand,
                is_write=is_write_target,
                policy=policy,
                artifact_dir=artifact_dir,
                plugin_root=plugin_root,
            )
            if hit is not None:
                return hit

        # Defense-in-depth: catch unquoted paths with spaces on mutating/redirection segments
        # regardless of forward-slash vs backslash form.
        seg_has_redir_out = any(k == "REDIR_OUT" for k, _ in segment)
        if seg_is_mutating or seg_has_redir_out:
            seg_posix = " ".join(words).replace("\\", "/").lower()
            plugin_posix = plugin_root.resolve(strict=False).as_posix().lower()
            if plugin_posix in seg_posix:
                return "deny", "Modifying Universal Agent Harness core plugin files is prohibited while active."
            if artifact_dir:
                harness_posix = (_normalize_path(artifact_dir) / "harness").as_posix().lower()
                if harness_posix in seg_posix:
                    return "deny", "Direct modification of conversation harness state files is prohibited."

    return None


def _evaluate_active_tool_call(
    payload: dict[str, Any],
    policy: dict[str, Any],
    plugin_root: Path,
) -> dict[str, Any]:
    """Evaluate a PreToolUse payload when the harness is verified active."""
    import re

    artifact_dir = payload.get("artifactDirectoryPath")
    artifact_str = artifact_dir if isinstance(artifact_dir, str) else None
    workspace_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name", "")).strip().lower()
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}

    # 1. Delegated execution restriction (Phase 1: child inheritance unverified).
    delegated = policy.get("delegated_execution", {})
    delegated_tools = {t.lower() for t in delegated.get("tools", [])}
    if tool_name in delegated_tools:
        return {
            "decision": _enforce_deny_decision(delegated.get("decision")),
            "reason": delegated.get(
                "reason",
                f"Delegated tool '{tool_name}' is restricted while harness is active.",
            ),
        }

    # 2. Structured path inspection for file/dir tools and MCP tools.
    is_write = tool_name in _WRITE_TOOLS
    path_args = _extract_path_args(args)
    if tool_name == "call_mcp_tool" or tool_name.startswith("mcp_"):
        path_args.extend(_extract_mcp_candidate_paths(args))
        is_write = any(tok in tool_name for tok in ("write", "edit", "delete", "remove", "create", "put", "rm"))

    for raw_target in path_args:
        try:
            cand = _normalize_path(raw_target, cwd)
        except ValueError:
            return {
                "decision": "deny",
                "reason": "Tool target path could not be safely validated; denied while the harness is active.",
            }
        protected = _check_protected_roots(
            cand,
            is_write=is_write,
            policy=policy,
            artifact_dir=artifact_str,
            plugin_root=plugin_root,
        )
        if protected is not None:
            decision, reason = protected
            return {"decision": _enforce_deny_decision(decision), "reason": reason}

        if is_write and workspace_paths and not _check_workspace_boundary(
            cand,
            workspace_paths,
            artifact_str,
        ):
            return {
                "decision": "deny",
                "reason": "Write target is outside the approved workspace boundary; denied while the harness is active.",
            }

    # 3. Command inspection for run_command (and interactive task stdin).
    if tool_name in ("run_command", "send_command_input", "manage_task"):
        cmd = _extract_command(args)
        if not cmd and tool_name == "manage_task" and str(args.get("Action", "")).lower() == "send_input":
            cmd = str(args.get("Input", ""))
        elif not cmd and tool_name == "send_command_input":
            cmd = str(args.get("Input", ""))

        if cmd:
            cmd_target_hit = _inspect_command_targets(
                cmd,
                cwd,
                policy,
                artifact_str,
                plugin_root,
            )
            if cmd_target_hit is not None:
                decision, reason = cmd_target_hit
                return {"decision": _enforce_deny_decision(decision), "reason": reason}

            for rule in policy.get("command_rules", []):
                for pattern in rule.get("patterns", []):
                    if re.search(pattern, cmd, flags=re.IGNORECASE):
                        return {
                            "decision": _enforce_deny_decision(rule.get("decision")),
                            "reason": rule.get("reason", "High-risk command is denied while the harness is active."),
                        }

        if args.get("BypassSandbox") is True:
            return {
                "decision": "deny",
                "reason": "Command requested BypassSandbox=true outside OS sandbox; denied while the harness is active.",
            }

    # 4. Routine in-scope operations defer to Antigravity's native permissions/sandbox via "allow".
    routine_decision = policy.get("routine_decision", "allow")
    if routine_decision not in _SAFE_ROUTINE_DECISIONS:
        routine_decision = "allow"
    return {"decision": routine_decision}


def evaluate_tool_call(
    payload: dict[str, Any],
    policy: dict[str, Any] | None = None,
    plugin_root: Path | None = None,
) -> dict[str, Any]:
    """Evaluate a PreToolUse hook payload and return a valid protocol response."""
    conversation_id = payload.get("conversationId")
    artifact_dir = payload.get("artifactDirectoryPath")
    workspace_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else []

    # Check conversation state FIRST so inactive mode skips loading governance_policy.json.
    try:
        session_state, _ = state_mod.load_state(artifact_dir, conversation_id, workspace_paths)
    except state_mod.StateError as exc:
        _log_diag(f"State validation failure in PreToolUse: {type(exc).__name__}")
        return {
            "decision": "deny",
            "reason": "Harness state verification failed; failing closed by denying governed tool call.",
        }

    if not session_state.get("active"):
        return {"decision": "allow"}

    active_policy = policy if policy is not None else load_policy()
    root = plugin_root or _PLUGIN_ROOT
    return _evaluate_active_tool_call(payload, active_policy, root)


def main() -> int:
    """Entrypoint reading PreToolUse stdin JSON and writing decision JSON to stdout."""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("Hook stdin JSON must be an object.")
    except (json.JSONDecodeError, ValueError) as exc:
        _log_diag(f"Malformed PreToolUse stdin: {type(exc).__name__}")
        sys.stdout.write(
            json.dumps(
                {
                    "decision": "deny",
                    "reason": "Malformed PreToolUse hook input; failing closed by denying governed tool call.",
                }
            )
        )
        return 0

    try:
        response = evaluate_tool_call(payload)
    except Exception as exc:  # pragma: no cover - defensive boundary
        _log_diag(f"Unexpected PreToolUse error: {type(exc).__name__}")
        response = {
            "decision": "deny",
            "reason": "Governance hook encountered an unexpected error; failing closed by denying governed tool call.",
        }

    sys.stdout.write(json.dumps(response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
