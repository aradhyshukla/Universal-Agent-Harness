"""Local inspection and maintenance CLI for Universal Agent Harness project memory."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import memory_store as store_mod  # noqa: E402
import receipts as receipts_mod  # noqa: E402


def _resolve_target_project(
    workspaces: list[str] | None,
    project_id: str | None,
) -> tuple[str, tuple[str, ...]]:
    """Resolve validated project_id and optional canonical roots from CLI flags."""
    if project_id:
        pid = store_mod.validate_project_id(project_id)
        return pid, ()
    target_ws = workspaces or [str(Path.cwd())]
    identity = store_mod.resolve_project_identity(target_ws)
    if identity is None:
        raise ValueError(f"Could not resolve valid project identity for workspace(s): {target_ws!r}")
    return identity.project_id, identity.canonical_roots


def _emit(payload: Any, as_json: bool) -> None:
    """Print structured JSON or readable summary to stdout."""
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    if isinstance(payload, dict):
        for k, v in payload.items():
            print(f"{k}: {v}")
    elif isinstance(payload, list):
        for item in payload:
            print(json.dumps(item, ensure_ascii=False))
    else:
        print(payload)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="memory_maintenance",
        description="Inspect and maintain project-isolated Universal Agent Harness memory.",
    )
    parser.add_argument("--workspace", action="append", help="Workspace root directory (repeatable for multi-root).")
    parser.add_argument("--project-id", help="Explicit 16-hex projectId.")
    parser.add_argument("--memory-root", help="Override user-local memory root directory.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("inspect", help="Show project memory summary, counts, and status.")

    p_list = sub.add_parser("list", help="List stored records for this project.")
    p_list.add_argument("--category", choices=store_mod.ALLOWED_CATEGORIES)
    p_list.add_argument("--status", choices=store_mod.ALLOWED_STATUSES)
    p_list.add_argument("--stale-or-conflicted", action="store_true", help="Filter STALE, CONFLICTED, or QUARANTINED records.")
    p_list.add_argument("--limit", type=int, default=100)

    p_show = sub.add_parser("show", help="Show full record detail and provenance events.")
    p_show.add_argument("record_id")

    p_mark = sub.add_parser("mark", help="Update a record status safely.")
    p_mark.add_argument("record_id")
    p_mark.add_argument("--status", required=True, choices=store_mod.ALLOWED_STATUSES)
    p_mark.add_argument("--reason", default=None)

    p_rm = sub.add_parser("remove", help="Delete one record permanently.")
    p_rm.add_argument("record_id")

    p_clear = sub.add_parser("clear", help="Clear all records for this project.")
    p_clear.add_argument("--yes", action="store_true", help="Confirm clearing all project records.")

    sub.add_parser("disable", help="Disable persistent memory for this project.")
    sub.add_parser("enable", help="Re-enable persistent memory for this project.")

    p_exp = sub.add_parser("export", help="Export sanitized JSON memory snapshot.")
    p_exp.add_argument("--output", help="Optional output file path.")

    p_bak = sub.add_parser("backup", help="Create consistent SQLite backup file.")
    p_bak.add_argument("destination")

    p_res = sub.add_parser("restore", help="Restore SQLite backup file after verification.")
    p_res.add_argument("source")
    p_res.add_argument("--yes", action="store_true", help="Confirm replacing existing project database.")

    args = parser.parse_args(argv)
    mroot = Path(args.memory_root) if args.memory_root else None

    try:
        pid, roots = _resolve_target_project(args.workspace, args.project_id)

        if args.command == "inspect":
            stats = store_mod.get_project_stats(pid, memory_root=mroot)
            _emit(stats, args.json)
            return 0

        if args.command == "list":
            recs = store_mod.list_records(
                pid,
                category=args.category,
                status=args.status,
                limit=args.limit,
                memory_root=mroot,
            )
            if args.stale_or_conflicted:
                recs = [r for r in recs if r["status"] in ("STALE", "CONFLICTED", "QUARANTINED")]
            if args.json:
                _emit({"projectId": pid, "count": len(recs), "records": recs}, True)
            else:
                print(f"projectId={pid} count={len(recs)}")
                for rec in recs:
                    print(f"- {rec['recordId']} [{rec['status']} | {rec['category']} | {rec['evidenceClass']}] {rec['title']}")
            return 0

        if args.command == "show":
            rec, events = store_mod.get_record(pid, args.record_id, memory_root=mroot)
            if rec is None:
                _emit({"error": "record_not_found", "recordId": args.record_id}, args.json)
                return 1
            _emit({"record": rec, "events": events}, args.json)
            return 0

        if args.command == "mark":
            ok = store_mod.mark_record_status(
                pid,
                args.record_id,
                args.status,
                reason=args.reason,
                memory_root=mroot,
            )
            _emit({"updated": ok, "recordId": args.record_id, "status": args.status}, args.json)
            return 0 if ok else 1

        if args.command == "remove":
            ok = store_mod.remove_record(pid, args.record_id, memory_root=mroot)
            _emit({"removed": ok, "recordId": args.record_id}, args.json)
            return 0 if ok else 1

        if args.command == "clear":
            if not args.yes:
                print("Refusing to clear project memory without --yes.", file=sys.stderr)
                return 2
            removed = store_mod.clear_project_memory(pid, memory_root=mroot)
            _emit({"projectId": pid, "clearedCount": removed}, args.json)
            return 0

        if args.command == "disable":
            meta = store_mod.set_project_disabled(pid, True, canonical_roots=roots, memory_root=mroot)
            _emit(meta, args.json)
            return 0

        if args.command == "enable":
            meta = store_mod.set_project_disabled(pid, False, canonical_roots=roots, memory_root=mroot)
            _emit(meta, args.json)
            return 0

        if args.command == "export":
            exported = store_mod.export_project_memory(pid, memory_root=mroot)
            if args.output:
                out_path = Path(args.output).resolve(strict=False)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(exported, indent=2, ensure_ascii=False), encoding="utf-8")
                _emit({"exportedTo": str(out_path), "recordCount": exported["recordCount"]}, args.json)
            else:
                print(json.dumps(exported, indent=2, ensure_ascii=False))
            return 0

        if args.command == "backup":
            dest = store_mod.backup_project_memory(pid, args.destination, memory_root=mroot)
            _emit({"projectId": pid, "backupPath": str(dest)}, args.json)
            return 0

        if args.command == "restore":
            if not args.yes:
                print("Refusing to restore database without --yes.", file=sys.stderr)
                return 2
            count = store_mod.restore_project_memory(pid, args.source, memory_root=mroot)
            _emit({"projectId": pid, "restoredRecords": count}, args.json)
            return 0

    except PermissionError:
        print("Error: PermissionError accessing user-local memory store (access blocked by sandbox or OS permissions).", file=sys.stderr)
        return 1
    except Exception as exc:
        safe_msg = receipts_mod.sanitize_output(f"{type(exc).__name__}: {exc}", max_bytes=240)
        print(f"Error: {safe_msg}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
