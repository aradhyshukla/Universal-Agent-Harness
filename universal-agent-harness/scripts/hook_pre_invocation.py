"""PreInvocation hook for the Universal Agent Harness.

Handles explicit /activate-harness and /stop-harness commands, injects minimal
Phase 1 core instructions ONCE per turn ONLY when active for conversationId,
and returns {} when inactive. Eliminates silent failure paths on errors.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
_PLUGIN_ROOT = _SCRIPT_DIR.parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import memory_admission as admission_mod  # noqa: E402
import memory_retrieval as retrieval_mod  # noqa: E402
import memory_store as store_mod  # noqa: E402
import receipts as receipts_mod  # noqa: E402
import state as state_mod  # noqa: E402
import task_state as task_mod  # noqa: E402

_CORE_PROMPT_PATH = _PLUGIN_ROOT / "prompts" / "core.md"
_ORCHESTRATOR_PROMPT_PATH = _PLUGIN_ROOT / "prompts" / "orchestrator.md"
_SKILL_ROUTING_PROMPT_PATH = _PLUGIN_ROOT / "prompts" / "skill-routing.md"
_VALIDATION_PROMPT_PATH = _PLUGIN_ROOT / "prompts" / "validation.md"
_MEMORY_PROMPT_PATH = _PLUGIN_ROOT / "prompts" / "memory.md"
_ACTIVATE_CMD = "/activate-harness"
_STOP_CMD = "/stop-harness"
_TRANSCRIPT_CHUNK_BYTES = 65536
_TRANSCRIPT_MAX_SCAN_BYTES = 524288

_LIGHTWEIGHT_ACK_EXACT = frozenset(
    {
        "ok",
        "okay",
        "yes",
        "no",
        "y",
        "n",
        "thanks",
        "thank you",
        "got it",
        "understood",
        "proceed",
        "continue",
        "go ahead",
        "keep going",
        "try again",
        "carry on",
        "resume",
    }
)
_READONLY_QUERY_PREFIXES = (
    "what ",
    "what's ",
    "why ",
    "explain ",
    "describe ",
    "summarize ",
    "compare ",
    "show ",
    "list ",
    "where ",
    "which ",
    "who ",
    "when ",
)
_ENGINEERING_OR_SKILL_KEYWORDS = (
    "fix",
    "bug",
    "debug",
    "error",
    "fail",
    "test",
    "build",
    "implement",
    "create",
    "add ",
    "write",
    "edit",
    "update",
    "refactor",
    "migrate",
    "deploy",
    "design",
    "architect",
    "plan",
    "skill",
    "find-skills",
    "security",
    "auth",
    "database",
    "schema",
    "sql",
    "api",
    "frontend",
    "backend",
    "react",
    "next",
    "python",
    "model",
    "train",
    "dataset",
    "pipeline",
    "rag",
    "agent",
    "llm",
    "lint",
    "typecheck",
)


def _log_diag(message: str) -> None:
    """Emit safe diagnostics to stderr without touching stdout."""
    sys.stderr.write(f"[uah:pre_invocation] {message}\n")


def _warning_response(error_code: str) -> dict[str, Any]:
    """Build a valid documented PreInvocation response notifying user and model of an error."""
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": (
                        f"WARNING: Universal Agent Harness PreInvocation encountered an error ({error_code}). "
                        "Do not assume inactive mode; PreToolUse governance remains in fail-closed denial mode."
                    )
                }
            }
        ],
        "terminationBehavior": "",
    }


def parse_harness_command(last_user_input: Any) -> tuple[str | None, str]:
    """Parse an explicit user harness command at the start of lastUserInput.

    Rejects commands inside quotes, code blocks, prose, or unsupported aliases.
    Returns (action, trailing_text) where action is 'activate', 'deactivate', or None.
    """
    if not isinstance(last_user_input, str):
        return None, ""

    stripped = last_user_input.strip()
    if not stripped.startswith("/"):
        return None, ""

    for cmd, action in ((_ACTIVATE_CMD, "activate"), (_STOP_CMD, "deactivate")):
        if stripped == cmd:
            return action, ""
        if stripped.startswith(cmd) and len(stripped) > len(cmd) and stripped[len(cmd)].isspace():
            return action, stripped[len(cmd):].strip()

    return None, ""


def _load_prompt_file(target: Path) -> str:
    """Load a prompt markdown file from disk."""
    return target.read_text(encoding="utf-8").strip()


def _select_guide_profile(task_text: Any) -> str:
    """Select active Guides loading depth without extra LLM calls.

    Returns:
      - 'minimal': core.md only (used when /activate-harness has no trailing task)
      - 'triage': core.md + orchestrator.md (short read-only queries)
      - 'full': core.md + orchestrator.md + skill-routing.md (all engineering/skill/ambiguous tasks)
    """
    if not isinstance(task_text, str):
        return "full"
    stripped = task_text.strip()
    if not stripped:
        return "full"
    lowered = stripped.lower()
    if lowered in _LIGHTWEIGHT_ACK_EXACT:
        return "triage"
    if (
        len(stripped) <= 220
        and lowered.startswith(_READONLY_QUERY_PREFIXES)
        and not any(kw in lowered for kw in _ENGINEERING_OR_SKILL_KEYWORDS)
        and "/" not in stripped
    ):
        return "triage"
    return "full"


def _compose_active_prompt(
    profile: str,
    prompt_path: Path | None = None,
    include_validation: bool = True,
    include_memory: bool = False,
) -> str:
    """Compose active systemMessage text according to selective loading profile and validation necessity."""
    core_target = prompt_path or _CORE_PROMPT_PATH
    prompts_dir = core_target.parent
    sections = [_load_prompt_file(core_target)]

    if profile in ("triage", "full"):
        orch_path = prompts_dir / _ORCHESTRATOR_PROMPT_PATH.name
        sections.append(_load_prompt_file(orch_path))
    if profile == "full":
        routing_path = prompts_dir / _SKILL_ROUTING_PROMPT_PATH.name
        sections.append(_load_prompt_file(routing_path))
        if include_validation:
            val_path = prompts_dir / _VALIDATION_PROMPT_PATH.name
            if val_path.exists():
                sections.append(_load_prompt_file(val_path))
    if include_memory:
        mem_path = prompts_dir / _MEMORY_PROMPT_PATH.name
        if mem_path.exists():
            sections.append(_load_prompt_file(mem_path))

    return "\n\n".join(sections)


def _sanitize_prompt_summary(raw_text: Any, max_bytes: int = 240) -> str | None:
    """Produce a safe, secret-redacted prompt summary for Phase 4 task memory provenance."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None
    cleaned = " ".join(raw_text.strip().split())
    redacted = receipts_mod.sanitize_output(cleaned, max_bytes=max_bytes)
    if "[REDACTED" in redacted:
        return None
    return redacted


def _retrieve_and_admit_turn_memory(
    *,
    workspace_paths: Any,
    conversation_id: Any,
    task_id: str | None,
    prompt_text: str,
    profile: str,
    memory_root: Path | str | None = None,
) -> str:
    """Selectively admit explicit USER_APPROVED directives and retrieve relevant project memory."""
    try:
        identity = store_mod.resolve_project_identity(workspace_paths)
        if identity is None:
            return ""
        # Admit explicit user-approved directives cleanly through safety & evidence gate.
        for cand in admission_mod.extract_explicit_user_candidates(
            prompt_text,
            conversation_id=str(conversation_id),
            task_id=task_id,
        ):
            admission_mod.admit_candidate(
                identity,
                cand,
                is_active=True,
                memory_root=memory_root,
            )

        res = retrieval_mod.retrieve_relevant_memories(
            identity,
            is_active=True,
            prompt=prompt_text,
            guide_profile=profile,
            memory_root=memory_root,
        )
        return str(res.get("formattedBlock") or "")
    except Exception as exc:
        _log_diag(f"Project memory skipped in PreInvocation: {type(exc).__name__}")
        return ""


_MODAL_NEGATION_CLAUSE_RE = re.compile(
    r"\b(?:do\s+not|don't|does\s+not|doesn't|did\s+not|didn't|never|"
    r"must\s+not|mustn't|should\s+not|shouldn't|cannot|can't)\b"
    r"(?:(?!\b(?:but|however|instead|rather|yet)\b|[.;!?\r\n]).)*",
    re.IGNORECASE,
)
_GERUND_NEGATION_CLAUSE_RE = re.compile(
    r"\b(?:without|avoid|skip|refrain\s+from)\b"
    r"(?:(?![.;!?\r\n]|\b(?:but|however|instead|rather|yet)\b|"
    r"(?:,\s*)?\b(?:and|then)\s+(?:please\s+|now\s+)?"
    r"(?:fix|bugfix|hotfix|implement|create|edit|modify|update|refactor|migrate|"
    r"delete|remove|rename|patch|rewrite|add|build|configure|install|change|apply|"
    r"write|re-?run|execute|run|verify|validate|make)\b).)*",
    re.IGNORECASE,
)
_NO_NOUN_NEGATION_RE = re.compile(
    r"\bno\s+(?:(?:edits?|code\s+changes?|modifications?|file\s+changes?|test\s+runs?|"
    r"changes?|validation|corrections?|installs?|installations?|retries?)\s*(?:,|/|or|and|nor)?\s*)+",
    re.IGNORECASE,
)
_GLOBAL_READONLY_CONSTRAINT_RE = re.compile(
    r"\b(?:read[\s-]?only(?:\s+tools?)?|inspection\s+only|diagnostic\s+only|status\s+check\s+only|"
    r"without\s+(?:making\s+)?(?:any\s+)?(?:edits?|modifications?|file\s+changes?)\b|"
    r"without\s+(?:editing|modifying|changing|writing)\s+(?:any\s+)?(?:files?|anything|code|the\s+(?:repo|repository|workspace))\b|"
    r"without\s+(?:editing|modifying|changing)\s*$|without\s+(?:editing|modifying|changing)\s*(?=[.,;!?])|"
    r"(?:do\s+not|don't|never)\s+(?:edit|modify|change|write|update|delete)\s+(?:any\s+)?(?:files?|anything)\b|"
    r"no\s+(?:edits?|code\s+changes?|modifications?|file\s+changes?))\b",
    re.IGNORECASE,
)
_READONLY_CONSTRAINT_RE = re.compile(
    r"\b(?:read[\s-]?only(?:\s+tools?)?|inspection\s+only|diagnostic\s+only|status\s+check\s+only|"
    r"without\s+(?:editing|modifying|changing|writing|making\s+(?:any\s+)?edits?|running\s+(?:any\s+)?(?:tests?|unittest|pytest|validation|commands?|checks?)|validating)|"
    r"(?:do\s+not|don't|never)\s+(?:edit|modify|change|write|update|delete|validate|execute|run\s+(?:any\s+)?(?:tests?|unittest|pytest|validation|commands?|checks?))|"
    r"no\s+(?:edits?|code\s+changes?|modifications?|file\s+changes?|test\s+runs?))\b",
    re.IGNORECASE,
)
_IMPERATIVE_MUTATION_RE = re.compile(
    r"(?:^|(?:[,;.\r\n]|\band\b|\bthen\b|\bplease\b|\bcan you\b|\bcould you\b|\bwould you\b)\s*)"
    r"(?:please\s+|now\s+)?"
    r"(?:fix|bugfix|hotfix|implement|create|edit|modify|update|refactor|migrate|"
    r"delete|remove|rename|patch|rewrite|add|build|configure|install|change|apply|"
    r"write(?!\s+(?:a|an|one|two|three|short|brief|concise)\s+(?:sentence|line|paragraph|summary|explanation|overview|answer|report)\b))"
    r"(?!\.[a-z0-9]{1,5}\b)"
    r"(?!\s+(?:handlers?|endpoints?|flows?|methods?|commands?|buttons?|rules?|steps?|flags?|modes?|logs?|statuses?|results?|errors?|outputs?)\b)\b",
    re.IGNORECASE,
)
_SUBORDINATE_VERB_CLAUSE_RE = re.compile(
    r"\b(?:what|why|how|whether|when|where|if)\b(?:(?!\.(?:\s|$)|[;!?\r\n]).){0,120}",
    re.IGNORECASE,
)
_NOUN_TOPIC_LIST_RE = re.compile(
    r"\b(?:the|these|those|our|your|its)\s+(?:[a-z0-9_-]+\s*,\s*)+(?:(?:and|or)\s+)?[a-z0-9_-]+\s+"
    r"(?:handlers?|endpoints?|flows?|methods?|commands?|buttons?|rules?|steps?|flags?|modes?|logs?|statuses?|results?|errors?|outputs?|apis?|routes?|operations?|actions?)\b",
    re.IGNORECASE,
)
_EXPLICIT_VALIDATION_RUN_RE = re.compile(
    r"(?:\b(?:re-?run|execute|running|run)\s+[`\"']?(?:(?:the|all(?:\s+\d+)?|\d+)\s+(?:[a-z0-9_./-]+\s+){0,2})?(?:(?:python(?:3|\.exe)?(?:\s+-[A-Za-z0-9]+)*\s+|py(?:\s+-\d+(?:\.\d+)?)?(?:\s+-[A-Za-z0-9]+)*\s+|npm\s+(?:run\s+)?|npx\s+)?(?:unit\s*tests?|tests?(?:\s+suite)?|unittest|pytest|lint|linter|ruff|mypy|flake8|tsc|typecheck|build|validation|py_compile|compileall|vitest|jest|sensor_runner))\b"
    r"|\b(?:re-?run|execute|running|run)\s+[`\"']?[\w./\\-]*test_[\w./\\-]+\.py\b"
    r"|\bverify\s+(?:whether\s+)?(?:all(?:\s+\d+)?\s+|the\s+)?(?:fix|unit\s*tests?|tests?|unittest|pytest|build|lint|typecheck|code\s+changes?)(?:\s+(?:in|under|for)\s+[\w./\\-]+)*\s*(?:pass|passes|passed|succeed|succeeds)?\b"
    r"|\bvalidate\s+(?:whether\s+)?(?:all(?:\s+\d+)?\s+|the\s+)?(?:fix|unit\s*tests?|tests?|unittest|pytest|build|lint|typecheck|code\s+changes?)\b"
    r"|\bmake\s+(?:the\s+)?tests?\s+pass\b)",
    re.IGNORECASE,
)
_READONLY_LEAD_RE = re.compile(
    r"^(?:(?:please|now|next|first|finally)\s+|after\s+[^,.;]{1,40},\s+|in\s+[^,.;]{1,40},\s+)*"
    r"(?:(?:can|could|would)\s+you\s+)?"
    r"(?:what(?:'s|\s+is|\s+are|\s+does|\s+did|\s+happened)?|why|how|when|where|which|who|"
    r"explain|describe|summarize|inspect|examine|review|audit|analyze|analyse|"
    r"diagnose|investigate|check|report|list|show|tell\s+me|read|outline|compare|"
    r"walk\s+(?:me\s+)?through|trace|print|display|view|open|confirm|verify|get|fetch|find)\b",
    re.IGNORECASE,
)
_READONLY_CUE_RE = re.compile(
    r"\b(?:explain|explanation|summarize|summary|inspect|inspection|architecture|overview|"
    r"diagnose|diagnostic|diagnostics|status|statuses|state|session(?:\.json)?|task_state(?:\.json)?|"
    r"task\s+state|receipts?|terminaloutcome|terminal\s+outcome|sourcefingerprint|requiresvalidation|"
    r"failureclassification|exit\s*codes?|attemptnumber|correctionattempts|logs?|git\s+status|why\s+did|what\s+is|what\s+does|how\s+does)\b",
    re.IGNORECASE,
)


def _scrub_negated_clauses(low_text: str) -> str:
    """Remove coordinated negated verb/noun clauses while preserving separate affirmative clauses."""
    scrubbed = _MODAL_NEGATION_CLAUSE_RE.sub(" ", low_text)
    scrubbed = _GERUND_NEGATION_CLAUSE_RE.sub(" ", scrubbed)
    scrubbed = _NO_NOUN_NEGATION_RE.sub(" ", scrubbed)
    return scrubbed


def _hash_input_text(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    norm = " ".join(text.strip().split())
    if not norm:
        return None
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _analyze_task_intent(task_text: Any) -> dict[str, Any]:
    """Separate provisional NL intent signals, explicit validation, and read-only framing."""
    if not isinstance(task_text, str) or not task_text.strip():
        return {
            "intent": "readonly",
            "requiresValidation": False,
            "isContinuation": False,
            "intentConfidence": "high",
            "inferredImplementation": False,
            "explicitValidation": False,
            "readonlyFraming": True,
        }
    stripped = task_text.strip()
    low = stripped.lower()
    if low in _LIGHTWEIGHT_ACK_EXACT:
        return {
            "intent": "continuation",
            "requiresValidation": False,
            "isContinuation": True,
            "intentConfidence": "high",
            "inferredImplementation": False,
            "explicitValidation": False,
            "readonlyFraming": False,
        }

    has_global_ro = bool(_GLOBAL_READONLY_CONSTRAINT_RE.search(low))
    has_ro_constraint = has_global_ro or bool(_READONLY_CONSTRAINT_RE.search(low))
    scrubbed = _scrub_negated_clauses(low)
    has_ro_lead = bool(_READONLY_LEAD_RE.match(stripped))
    has_ro_cue = bool(_READONLY_CUE_RE.search(low))
    readonly_framing = has_global_ro or (has_ro_lead and has_ro_cue)

    # Ignore quoted historical prompts, noun topic lists, and subordinate explanatory clauses when scanning for imperatives.
    imp_scan_text = _NOUN_TOPIC_LIST_RE.sub(" ", re.sub(r"([\"']).*?\1", " ", scrubbed))
    if has_ro_lead:
        imp_scan_text = _SUBORDINATE_VERB_CLAUSE_RE.sub(" ", imp_scan_text)
    has_imperative_mutation = bool(_IMPERATIVE_MUTATION_RE.search(imp_scan_text))

    if has_ro_lead and has_ro_cue:
        val_scan_text = re.sub(r"([\"']).*?\1", " ", scrubbed)
    else:
        val_scan_text = scrubbed
    has_explicit_validation = bool(_EXPLICIT_VALIDATION_RUN_RE.search(val_scan_text))

    if has_global_ro and not has_explicit_validation:
        return {
            "intent": "readonly",
            "requiresValidation": False,
            "isContinuation": False,
            "intentConfidence": "high",
            "inferredImplementation": False,
            "explicitValidation": False,
            "readonlyFraming": True,
        }

    if has_imperative_mutation:
        # If explicit read-only framing conflicts with a weak/single verb match, stay provisional/ambiguous
        # unless it is clearly an affirmative post-inspection action ("Inspect X and fix Y").
        if readonly_framing and not re.search(
            r"(?:[.;\r\n]|\band\b|\bthen\b)\s*(?:please\s+|now\s+)?"
            r"(?:fix|bugfix|hotfix|implement|create|edit|modify|update|refactor|migrate|delete|remove|patch|rewrite|add|build|write)\b",
            imp_scan_text,
        ):
            return {
                "intent": "ambiguous",
                "requiresValidation": False,
                "isContinuation": False,
                "intentConfidence": "provisional",
                "inferredImplementation": True,
                "explicitValidation": has_explicit_validation,
                "readonlyFraming": True,
            }
        return {
            "intent": "implementation",
            "requiresValidation": True,
            "isContinuation": False,
            "intentConfidence": "high",
            "inferredImplementation": True,
            "explicitValidation": has_explicit_validation,
            "readonlyFraming": readonly_framing,
        }

    if has_explicit_validation:
        return {
            "intent": "explicit_validation",
            "requiresValidation": True,
            "isContinuation": False,
            "intentConfidence": "high",
            "inferredImplementation": False,
            "explicitValidation": True,
            "readonlyFraming": readonly_framing,
        }

    if has_ro_constraint or has_ro_lead or stripped.endswith("?") or has_ro_cue:
        return {
            "intent": "readonly",
            "requiresValidation": False,
            "isContinuation": False,
            "intentConfidence": "high",
            "inferredImplementation": False,
            "explicitValidation": False,
            "readonlyFraming": True,
        }

    return {
        "intent": "ambiguous",
        "requiresValidation": False,
        "isContinuation": False,
        "intentConfidence": "provisional",
        "inferredImplementation": False,
        "explicitValidation": False,
        "readonlyFraming": False,
    }


def _classify_task_intent(task_text: Any) -> tuple[str, bool, bool]:
    """Return (turn_intent, requires_validation, is_continuation_phrase) independently of guide profile.

    turn_intent is one of: 'continuation', 'readonly', 'implementation', 'explicit_validation', 'ambiguous'.
    """
    info = _analyze_task_intent(task_text)
    return info["intent"], info["requiresValidation"], info["isContinuation"]


def _infer_task_complexity(task_text: Any, profile: str, requires_validation: bool) -> str:
    """Infer task complexity independently from context profile and validation necessity."""
    if profile in ("minimal", "triage"):
        return "lightweight"
    if not requires_validation:
        if isinstance(task_text, str) and any(
            kw in task_text.lower() for kw in ("architecture", "design", "security", "audit", "tradeoff")
        ):
            return "standard"
        return "lightweight"
    if isinstance(task_text, str) and len(task_text.strip()) > 240:
        return "complex"
    return "standard"


def _infer_task_requires_validation(task_text: Any, profile: str) -> tuple[bool, bool]:
    """Backward-compatible wrapper returning (requires_validation, is_continuation_phrase)."""
    _ = profile
    _, req_val, is_cont = _classify_task_intent(task_text)
    return req_val, is_cont


def _is_valid_nonneg_int(value: Any) -> bool:
    """Return True only for non-boolean integers >= 0."""
    return type(value) is int and value >= 0


def _read_latest_user_turn_step(
    transcript_path: Any,
    initial_num_steps: Any,
) -> int | None:
    """Bounded reverse scan of transcriptPath for the latest USER_INPUT step_index.

    Never reads the entire transcript and never logs or persists transcript content.
    Returns None when transcriptPath is missing, inaccessible, lagging behind
    initialNumSteps, malformed/incomplete at the tail, or lacks USER_INPUT within
    _TRANSCRIPT_MAX_SCAN_BYTES so callers fall back conservatively.
    """
    if not _is_valid_nonneg_int(initial_num_steps):
        return None
    if not isinstance(transcript_path, str) or not transcript_path.strip() or "\x00" in transcript_path:
        return None

    raw_path = Path(transcript_path)
    if ".." in raw_path.parts or not raw_path.is_absolute():
        return None

    is_junction = getattr(os.path, "isjunction", lambda _p: False)
    try:
        if raw_path.is_symlink() or is_junction(raw_path) or not raw_path.is_file():
            return None
        with raw_path.open("rb") as fh:
            pos = fh.seek(0, os.SEEK_END)
            if pos <= 0:
                return None

            scanned = 0
            trailing_bytes = b""
            max_seen_step: int | None = None

            while pos > 0 and scanned < _TRANSCRIPT_MAX_SCAN_BYTES:
                budget = _TRANSCRIPT_MAX_SCAN_BYTES - scanned
                read_len = min(_TRANSCRIPT_CHUNK_BYTES, pos, budget)
                if read_len <= 0:
                    break
                pos -= read_len
                fh.seek(pos, os.SEEK_SET)
                chunk = fh.read(read_len)
                scanned += len(chunk)

                buf = chunk + trailing_bytes
                lines = buf.split(b"\n")
                if pos > 0:
                    trailing_bytes = lines[0]
                    candidate_lines = lines[1:]
                else:
                    trailing_bytes = b""
                    candidate_lines = lines

                for raw_line in reversed(candidate_lines):
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    try:
                        record = json.loads(stripped.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    if not isinstance(record, dict):
                        continue

                    step_idx = record.get("step_index")
                    if _is_valid_nonneg_int(step_idx):
                        if max_seen_step is None:
                            max_seen_step = step_idx
                            if initial_num_steps > 0 and max_seen_step < initial_num_steps - 1:
                                return None

                        if record.get("type") == "USER_INPUT":
                            if initial_num_steps > 0 and max_seen_step is None:
                                return None
                            return step_idx

            return None
    except OSError:
        return None


def _compute_turn_key(payload: dict[str, Any]) -> str | None:
    """Build a deterministic per-turn key from transcript USER_INPUT step_index and lastUserInput.

    In the live Antigravity runtime, both invocationNum and initialNumSteps advance
    across tool-loop invocations within the same user turn, so neither is a reliable
    turn boundary. Instead, anchor on the latest flushed USER_INPUT step_index from
    transcriptPath via bounded reverse scanning, returning None (conservative fail-safe
    fallback) whenever a fresh, valid USER_INPUT step_index cannot be established.
    """
    import hashlib

    user_step = _read_latest_user_turn_step(
        payload.get("transcriptPath"),
        payload.get("initialNumSteps"),
    )
    if user_step is None:
        return None

    last_input = payload.get("lastUserInput")
    input_text = last_input if isinstance(last_input, str) else ""
    input_hash = hashlib.sha256(input_text.encode("utf-8")).hexdigest()[:16]
    return f"user_step:{user_step}:{input_hash}"


def handle_pre_invocation(
    payload: dict[str, Any],
    prompt_path: Path | None = None,
    memory_root: Path | str | None = None,
) -> dict[str, Any]:
    """Process PreInvocation payload and return documented Antigravity hook JSON."""
    conversation_id = payload.get("conversationId")
    artifact_dir = payload.get("artifactDirectoryPath")
    workspace_paths = payload.get("workspacePaths")
    last_user_input = payload.get("lastUserInput")

    action, trailing = parse_harness_command(last_user_input)

    try:
        if action == "activate":
            turn_key = _compute_turn_key(payload)
            _, _, already_handled = state_mod.set_activation(
                artifact_dir,
                conversation_id,
                True,
                workspace_paths=workspace_paths,
                turn_key=turn_key,
            )
            if already_handled:
                return {}
            if trailing:
                profile = _select_guide_profile(trailing)
                analysis = _analyze_task_intent(trailing)
                intent = analysis["intent"]
                req_val = analysis["requiresValidation"]
                is_cont = analysis["isContinuation"]
                complexity = _infer_task_complexity(trailing, profile, req_val)
                t_state_act = task_mod.begin_or_continue_task(
                    artifact_dir,
                    conversation_id,
                    user_turn_key=turn_key,
                    complexity=complexity,
                    requires_validation=req_val,
                    workspace_paths=workspace_paths,
                    is_continuation_phrase=is_cont,
                    turn_intent=intent,
                    input_digest=_hash_input_text(last_user_input),
                    explicit_validation=analysis["explicitValidation"],
                    intent_confidence=analysis["intentConfidence"],
                    user_prompt_summary=None,
                )
                mem_block = _retrieve_and_admit_turn_memory(
                    workspace_paths=workspace_paths,
                    conversation_id=conversation_id,
                    task_id=t_state_act.get("taskId"),
                    prompt_text=trailing,
                    profile=profile,
                    memory_root=memory_root,
                )
                composed_text = _compose_active_prompt(
                    profile,
                    prompt_path=prompt_path,
                    include_validation=req_val,
                    include_memory=bool(mem_block),
                )
                if mem_block:
                    composed_text += f"\n\n{mem_block}"
            else:
                profile = "minimal"
                intent = "control"
                req_val = False
                composed_text = _compose_active_prompt(profile, prompt_path=prompt_path, include_validation=False)
            if trailing:
                task_note = (
                    "The user included a read-only request after /activate-harness; answer concisely without modifying files or running validation commands unless edits become necessary."
                    if intent == "readonly"
                    else "The user included a task after /activate-harness; classify complexity and execute it under harness governance."
                )
            else:
                task_note = "No task accompanied /activate-harness. Confirm activation for this conversation only and wait for the user's task without running unrelated actions."
            return {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": f"{composed_text}\n\n[Activation Notice]\n{task_note}",
                        }
                    }
                ],
                "terminationBehavior": "",
            }

        if action == "deactivate":
            turn_key = _compute_turn_key(payload)
            _, _, already_handled = state_mod.set_activation(
                artifact_dir,
                conversation_id,
                False,
                workspace_paths=workspace_paths,
                turn_key=turn_key,
            )
            if already_handled:
                return {}
            try:
                task_mod.cancel_unfinished_task(artifact_dir, conversation_id, "HARNESS_DEACTIVATED")
            except state_mod.StateError:
                pass
            task_note = (
                "Proceed with the user's accompanying request in normal Antigravity mode."
                if trailing
                else "Confirm deactivation and resume normal Antigravity mode without executing unrelated actions."
            )
            return {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": (
                                "Universal Agent Harness is now INACTIVE for this conversation. "
                                "Disregard all earlier harness-mode core instructions from prior turns "
                                "and restore normal Antigravity behavior. " + task_note
                            ),
                        }
                    }
                ],
                "terminationBehavior": "",
            }

        # Fast read-only check first so inactive conversations never scan transcripts or create lock files.
        session_state, _ = state_mod.load_state(artifact_dir, conversation_id, workspace_paths)
        if not session_state.get("active"):
            return {}

        turn_key = _compute_turn_key(payload)
        if turn_key is not None and session_state.get("lastInjectedTurnKey") == turn_key:
            return {}

        _, should_inject = state_mod.claim_turn_injection(
            artifact_dir,
            conversation_id,
            turn_key,
            workspace_paths=workspace_paths,
        )
        if not should_inject:
            return {}

        profile = _select_guide_profile(last_user_input)
        analysis = _analyze_task_intent(last_user_input)
        intent = analysis["intent"]
        req_val = analysis["requiresValidation"]
        is_cont = analysis["isContinuation"]
        complexity = _infer_task_complexity(last_user_input, profile, req_val)

        # Initialize or continue task-level tracking for Phase 3 validation/retry accounting.
        t_state = task_mod.begin_or_continue_task(
            artifact_dir,
            conversation_id,
            user_turn_key=turn_key,
            complexity=complexity,
            requires_validation=req_val,
            workspace_paths=workspace_paths,
            is_continuation_phrase=is_cont,
            turn_intent=intent,
            input_digest=_hash_input_text(last_user_input),
            explicit_validation=analysis["explicitValidation"],
            intent_confidence=analysis["intentConfidence"],
            user_prompt_summary=None,
        )
        include_val_prompt = req_val or (
            intent == "continuation" and bool(t_state.get("requiresValidation"))
        )
        mem_block = _retrieve_and_admit_turn_memory(
            workspace_paths=workspace_paths,
            conversation_id=conversation_id,
            task_id=t_state.get("taskId"),
            prompt_text=last_user_input if isinstance(last_user_input, str) else "",
            profile=profile,
            memory_root=memory_root,
        )
        composed_text = _compose_active_prompt(
            profile,
            prompt_path=prompt_path,
            include_validation=include_val_prompt,
            include_memory=bool(mem_block),
        )
        if mem_block:
            composed_text += f"\n\n{mem_block}"
        if t_state.get("status") in (task_mod.TERMINAL_TASK_STATUSES | {"CORRECTING"}):
            attempts = t_state.get("correctionAttempts", 0)
            max_att = t_state.get("maxCorrectionAttempts", 3)
            if intent in ("readonly", "ambiguous"):
                composed_text += (
                    f"\n\n[Preserved Task State: {t_state.get('taskId')} | Status: {t_state.get('status')} | "
                    f"Correction Attempts: {attempts}/{max_att} | Current Turn: {intent.upper()} (no validation required unless files are modified)]"
                )
            else:
                composed_text += f"\n\n[Task Status: {t_state.get('status')} | Correction Attempts: {attempts}/{max_att}]"

        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": composed_text,
                    }
                }
            ],
            "terminationBehavior": "",
        }
    except state_mod.StateError as exc:
        _log_diag(f"State error in PreInvocation: {type(exc).__name__}")
        return _warning_response("STATE_ERROR")
    except (OSError, UnicodeDecodeError) as exc:
        _log_diag(f"Prompt read error in PreInvocation: {type(exc).__name__}")
        return _warning_response("PROMPT_LOAD_ERROR")


def main() -> int:
    """Entrypoint reading PreInvocation stdin JSON and emitting protocol JSON to stdout."""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("Hook stdin JSON must be an object.")
    except (json.JSONDecodeError, ValueError) as exc:
        _log_diag(f"Malformed PreInvocation stdin: {type(exc).__name__}")
        sys.stdout.write(json.dumps(_warning_response("INVALID_INPUT")))
        return 0

    try:
        response = handle_pre_invocation(payload)
    except Exception as exc:  # pragma: no cover - defensive boundary
        _log_diag(f"Unexpected PreInvocation error: {type(exc).__name__}")
        response = _warning_response("INTERNAL_ERROR")

    sys.stdout.write(json.dumps(response))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
