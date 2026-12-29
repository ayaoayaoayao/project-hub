"""Thin CLI entrypoint composing remote_github, local_git, store, and triage."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any, NoReturn

from project_hub import APP_VERSION
from project_hub.local_git import LOCAL_GAP_CODES, check_git_version, collect_local
from project_hub.models import (
    DEFAULT_CONFIG,
    Config,
    Decision,
    LocalFact,
    RepoFact,
    config_contract,
    ensure_outside_repo,
    format_utc,
    load_config,
    now_utc,
    resolve_config_path,
    validate_target_key,
)
from project_hub.remote_github import REMOTE_GAP_CODES, check_gh_status, collect_public_events, collect_remote, run_gh
from project_hub.store import Store, storage_contract
from project_hub.triage import (
    BRIEF_LEVEL_FILTERS,
    DECISION_ACTIONS,
    brief_to_dict,
    evaluate,
    format_brief_text,
    triage_contract,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EventLogger = Callable[[dict[str, Any]], None]

MUTATING_COMMANDS = frozenset({"init", "snooze", "mute", "unmute", "decide", "backup"})
LOCAL_WRITE_COMMANDS = MUTATING_COMMANDS | frozenset({"sync"})

STARTER_CONFIG = {
    "home": "~/.local/share/project-hub",
    "owner": None,
    "lang": "en",
    "include_archived": False,
    "local_roots": ["~/Developer"],
    "restricted_repos": [],
    "expected_private": [],
    "muted_repos": [],
    "repo_overrides": {},
    "thresholds": {
        "pr_stale_days": 3,
        "issue_stale_days": 14,
        "branch_stale_days": 7,
        "local_unpushed_days": 1,
        "repo_inactive_days": 45,
        "pr_stack_limit": 3,
    },
}


class _CliArgError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class _StructuredArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _CliArgError(message)


def _shared_flags_parser(*, suppress_defaults: bool) -> _StructuredArgumentParser:
    default = argparse.SUPPRESS if suppress_defaults else None
    common = _StructuredArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=default, help="JSON config path outside repository")
    common.add_argument("--home", type=Path, default=default, help="private data directory outside repository")
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="emit structured JSON output",
    )
    common.add_argument(
        "--lang",
        choices=["en", "zh"],
        default=default,
        help="output language (en or zh)",
    )
    common.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="emit sanitized JSONL telemetry to stderr (no disk log files)",
    )
    return common


def _build_parser() -> tuple[_StructuredArgumentParser, dict[str, tuple[str, _StructuredArgumentParser]]]:
    root_common = _shared_flags_parser(suppress_defaults=False)
    sub_common = _shared_flags_parser(suppress_defaults=True)

    parser = _StructuredArgumentParser(
        prog="project-hub",
        description="Project Hub · Read-only Attention Firewall for personal GitHub and local Git repositories",
        parents=[root_common],
    )
    parser.add_argument("--version", action="version", version=f"project-hub {APP_VERSION}")

    sub = parser.add_subparsers(dest="command", required=True)
    commands: dict[str, tuple[str, _StructuredArgumentParser]] = {}

    def _add(name: str, help_text: str) -> _StructuredArgumentParser:
        cmd = sub.add_parser(name, help=help_text, parents=[sub_common])
        commands[name] = (help_text, cmd)
        return cmd

    init_cmd = _add("init", "create a starter config file outside the repository")
    init_cmd.add_argument("--output", type=Path, default=DEFAULT_CONFIG, help="target config file path")
    init_cmd.add_argument("--force", action="store_true", help="overwrite an existing config file")
    init_cmd.add_argument("--dry-run", action="store_true", help="validate target path without writing files")

    _add("doctor", "verify Python, gh auth, git, config, and database health")

    schema_cmd = _add("schema", "emit live machine-readable CLI, config, storage, and triage contract JSON")
    schema_cmd.add_argument("--command", dest="command_name", default=None, help="inspect a single subcommand schema")

    sync_cmd = _add("sync", "collect remote GitHub and local Git facts")
    sync_cmd.add_argument("--no-local", action="store_true", help="skip local checkout scanning")

    brief_cmd = _add("brief", "render quiet-by-default attention brief")
    brief_cmd.add_argument("--sync", action="store_true", help="sync before evaluating brief")
    brief_cmd.add_argument("--no-local", action="store_true", help="exclude local observations and skip local scanning")
    brief_cmd.add_argument(
        "--level",
        choices=BRIEF_LEVEL_FILTERS,
        default="all",
        help="filter displayed items (default: all)",
    )

    snooze_cmd = _add("snooze", "temporarily suppress a repo or item")
    snooze_cmd.add_argument("target", help="repo name or item key")
    snooze_cmd.add_argument("--days", type=int, default=7, help="days to snooze (default: 7)")
    snooze_cmd.add_argument("--reason", default="snoozed by user", help="reason recorded in decisions ledger")
    snooze_cmd.add_argument("--fingerprint", default=None, help="optional fingerprint that wakes snooze on change")
    snooze_cmd.add_argument("--dry-run", action="store_true", help="validate inputs without modifying local state")

    mute_cmd = _add("mute", "mute non-security reminders for a repo or item")
    mute_cmd.add_argument("target", help="repo name or item key")
    mute_cmd.add_argument("--reason", default="muted by user", help="reason recorded in decisions ledger")
    mute_cmd.add_argument("--dry-run", action="store_true", help="validate inputs without modifying local state")

    unmute_cmd = _add("unmute", "remove a snooze, mute, or maintenance decision")
    unmute_cmd.add_argument("target", help="repo name or item key")
    unmute_cmd.add_argument("--dry-run", action="store_true", help="validate inputs without modifying local state")

    decide_cmd = _add("decide", "record an explicit triage decision")
    decide_cmd.add_argument("target", help="repo name or item key")
    decide_cmd.add_argument(
        "--action",
        choices=DECISION_ACTIONS,
        required=True,
        help="decision action",
    )
    decide_cmd.add_argument("--days", type=int, default=7, help="days when action=snooze")
    decide_cmd.add_argument("--reason", required=True, help="reason recorded in decisions ledger")
    decide_cmd.add_argument("--fingerprint", default=None, help="required for confirm-public, optional for ack/snooze")
    decide_cmd.add_argument("--evidence", default="", help="optional evidence link or note")
    decide_cmd.add_argument("--dry-run", action="store_true", help="validate inputs without modifying local state")

    _add("decisions", "list active snooze, mute, ack, and maintenance rules")

    stats_cmd = _add("stats", "query historical metrics from SQLite")
    stats_cmd.add_argument("--days", type=int, default=30, help="lookback window in days (1-3650)")

    backup_cmd = _add("backup", "create a consistent SQLite backup outside repository")
    backup_cmd.add_argument("output", type=Path, help="destination backup path outside repository")
    backup_cmd.add_argument("--dry-run", action="store_true", help="validate source and destination without writing")

    return parser, commands


def _introspect_options(
    subparser: argparse.ArgumentParser,
    root_defaults: dict[str, Any],
) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for action in subparser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._VersionAction)):
            continue
        is_positional = not bool(action.option_strings)
        is_bool = isinstance(action, argparse._StoreTrueAction)
        if is_bool:
            opt_type = "boolean"
        elif action.type is Path:
            opt_type = "path"
        elif callable(action.type) and hasattr(action.type, "__name__"):
            opt_type = str(action.type.__name__)
        else:
            opt_type = "string"
        raw_default = root_defaults.get(action.dest) if action.default is argparse.SUPPRESS else action.default
        default_val = str(raw_default) if isinstance(raw_default, Path) else raw_default
        options.append({
            "name": action.dest,
            "flags": list(action.option_strings),
            "positional": is_positional,
            "required": True if is_positional else bool(action.required),
            "type": opt_type,
            "choices": list(action.choices) if action.choices else None,
            "default": default_val,
            "help": action.help or "",
        })
    return options


def _build_schema(
    root_parser: _StructuredArgumentParser,
    commands: dict[str, tuple[str, _StructuredArgumentParser]],
    command_name: str | None = None,
) -> dict[str, Any]:
    root_defaults = {
        action.dest: action.default
        for action in root_parser._actions
        if action.default is not argparse.SUPPRESS
    }
    commands_schema: dict[str, dict[str, Any]] = {}
    for name, (help_text, subparser) in commands.items():
        commands_schema[name] = {
            "description": help_text,
            "mutates_github": False,
            "mutates_local": name in LOCAL_WRITE_COMMANDS,
            "supports_dry_run": name in MUTATING_COMMANDS,
            "options": _introspect_options(subparser, root_defaults),
        }

    if command_name is not None:
        if command_name not in commands_schema:
            raise KeyError(command_name)
        return {
            "schema_version": "1",
            "app": "project-hub",
            "version": APP_VERSION,
            "command": command_name,
            **commands_schema[command_name],
        }

    triage = triage_contract()
    return {
        "schema_version": "1",
        "app": "project-hub",
        "version": APP_VERSION,
        "read_only_github": True,
        "telemetry": {
            "flag": "-v / --verbose",
            "stream": "stderr",
            "format": "jsonl",
            "disk_log_files": False,
        },
        "error_envelope": {
            "enabled_by": "--json",
            "format": {
                "ok": False,
                "error": {
                    "code": "string",
                    "message": "string",
                    "retryable": "boolean",
                    "next_command": "string | null",
                },
            },
        },
        "exit_codes": {
            "0": "success (quiet or actionable brief with complete coverage)",
            "1": "error (invalid arguments, config, target, I/O, or doctor unhealthy)",
            "2": "partial coverage (sync or brief completed with coverage gaps)",
        },
        "commands": commands_schema,
        "config": config_contract(),
        "storage": storage_contract(),
        "triage": triage,
        "gap_codes": {
            "remote": list(REMOTE_GAP_CODES),
            "local": list(LOCAL_GAP_CODES),
            "triage": triage["gap_codes"],
        },
    }


def _make_event_logger(enabled: bool) -> EventLogger | None:
    if not enabled:
        return None

    def _emit_event(event: dict[str, Any]) -> None:
        record = {"ts": format_utc(now_utc()), **event}
        print(json.dumps(record, ensure_ascii=False, separators=(",", ":"), sort_keys=True), file=sys.stderr)

    return _emit_event


def _run_sync(
    config: Config,
    store: Store,
    *,
    include_local: bool,
    gh_runner: Callable,
    log: EventLogger | None = None,
) -> tuple[list[RepoFact], list[LocalFact], list[str]]:
    now = now_utc()
    stamp = format_utc(now)
    t0 = time.monotonic()
    repos, global_gaps = collect_remote(
        config,
        runner=gh_runner,
        log=log,
        restricted_ids=store.protected_ids(restricted_only=True),
        now=now,
    )
    publications, event_gaps = collect_public_events(repos, runner=gh_runner)
    remote_ms = int((time.monotonic() - t0) * 1000)
    if repos or not global_gaps:
        complete = not global_gaps
        global_gaps.extend(event_gaps)
        global_gaps.extend(store.protection_gaps(repos))
        store.save_remote(
            repos, stamp, remote_ms, complete_discovery=complete, publications=publications, gaps=global_gaps,
        )
    if log:
        log({"event": "sync_remote", "repos": len(repos), "gaps": len(global_gaps), "duration_ms": remote_ms})

    locals_list: list[LocalFact] = []
    if include_local and repos:
        t1 = time.monotonic()
        targets = [r.full_name for r in repos if r.mode == "normal"]
        locals_list = collect_local(
            targets, config, now=now, log=log,
            pending_paths=store.pending_local_paths() if targets and config.local_roots else {},
        )
        local_ms = int((time.monotonic() - t1) * 1000)
        store.save_local(locals_list, stamp, local_ms, scanned=targets)
        if log:
            log({
                "event": "sync_local",
                "checkouts": len(locals_list),
                "gaps": sum(bool(item.sync_gap) for item in locals_list),
                "duration_ms": local_ms,
            })

    return repos, locals_list, global_gaps


def _emit(payload: object, text: str, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(text)


def _emit_error(
    code: str,
    message: str,
    *,
    as_json: bool,
    retryable: bool = False,
    next_command: str | None = None,
) -> int:
    if as_json:
        payload = {
            "ok": False,
            "error": {
                "code": code,
                "message": message,
                "retryable": retryable,
                "next_command": next_command,
            },
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"error [{code}]: {message}", file=sys.stderr)
        if next_command:
            print(f"next: {next_command}", file=sys.stderr)
    return 1


def _write_starter_config(target: Path, *, force: bool) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError(f"config target must not be a symlink: {target}")
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if force else os.O_EXCL)
    fd = os.open(target, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(STARTER_CONFIG, stream, indent=2)
        stream.write("\n")


def _t(lang: str, en: str, zh: str) -> str:
    return zh if lang == "zh" else en


def _error_code_for_value_error(message: str, default_code: str) -> str:
    return "path_inside_repo" if "outside repository" in message else default_code


def main(
    argv: Sequence[str] | None = None,
    *,
    gh_runner: Callable = run_gh,
    repo_root: Path | None = None,
) -> int:
    root = repo_root or REPO_ROOT
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    wants_json = "--json" in raw_argv
    parser, commands = _build_parser()
    try:
        args = parser.parse_args(raw_argv)
    except _CliArgError as exc:
        return _emit_error(
            "invalid_arguments",
            exc.message,
            as_json=wants_json,
            retryable=False,
            next_command="project-hub schema",
        )
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1

    if args.command == "schema":
        try:
            schema_payload = _build_schema(parser, commands, args.command_name)
        except KeyError:
            return _emit_error(
                "unknown_command",
                f"unknown command: {args.command_name}",
                as_json=True,
                retryable=False,
                next_command="project-hub schema",
            )
        print(json.dumps(schema_payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if args.command == "init":
        lang = args.lang or "en"
        try:
            target = ensure_outside_repo(args.output, root)
            if target.is_symlink():
                raise ValueError(f"config target must not be a symlink: {target}")
            if args.dry_run:
                if target.exists() and not args.force:
                    raise FileExistsError(f"config already exists: {target}")
                _emit(
                    {
                        "config": str(target),
                        "created": False,
                        "dry_run": True,
                        "would_overwrite": target.exists(),
                    },
                    _t(lang, f"[dry-run] would create starter config: {target}", f"[演练] 将创建初始配置：{target}"),
                    args.json,
                )
                return 0
            _write_starter_config(target, force=args.force)
            _emit(
                {"config": str(target), "created": True, "dry_run": False},
                _t(lang, f"starter config created: {target}", f"已创建初始配置：{target}"),
                args.json,
            )
            return 0
        except FileExistsError as exc:
            return _emit_error(
                "file_exists",
                str(exc),
                as_json=args.json,
                next_command="project-hub init --force",
            )
        except ValueError as exc:
            return _emit_error(
                _error_code_for_value_error(str(exc), "invalid_input"),
                str(exc),
                as_json=args.json,
                next_command="project-hub schema --command init",
            )
        except OSError as exc:
            return _emit_error("io_error", str(exc), as_json=args.json, retryable=True)

    try:
        discovered_cfg = resolve_config_path(args.config)
        cfg_path = ensure_outside_repo(discovered_cfg, root) if discovered_cfg else None
        home_override = ensure_outside_repo(args.home, root) if args.home else None
        config = load_config(cfg_path, home_override=home_override, lang_override=args.lang)
        safe_home = ensure_outside_repo(config.home, root)
    except (ValueError, json.JSONDecodeError) as exc:
        return _emit_error(
            _error_code_for_value_error(str(exc), "invalid_config"),
            str(exc),
            as_json=args.json,
            next_command="project-hub schema",
        )
    except OSError as exc:
        return _emit_error(
            "config_read_error",
            str(exc),
            as_json=args.json,
            retryable=True,
            next_command="project-hub init --dry-run",
        )

    lang = config.lang
    log = _make_event_logger(args.verbose)
    if log:
        cfg_source = "file" if cfg_path else "defaults"
        log({"event": "start", "command": args.command, "version": APP_VERSION, "config": cfg_source, "lang": lang})

    if args.command == "doctor":
        gh_ok, gh_detail = check_gh_status(runner=gh_runner)
        git_ok, git_detail = check_git_version()
        db_ok = True
        db_detail = str(safe_home / "project-hub.db")
        try:
            Store(safe_home)
        except (OSError, ValueError) as exc:
            db_ok = False
            db_detail = str(exc)

        checks = {
            "python": {"ok": sys.version_info >= (3, 10), "detail": sys.version.split()[0]},
            "gh": {"ok": gh_ok, "detail": gh_detail},
            "git": {"ok": git_ok, "detail": git_detail},
            "config": {"ok": True, "detail": str(cfg_path) if cfg_path else "defaults"},
            "store": {"ok": db_ok, "detail": db_detail},
        }
        healthy = all(c["ok"] for c in checks.values())
        if log:
            log({"event": "doctor", "ok": healthy})
        lines = [
            f"project-hub {APP_VERSION} doctor: {'OK' if healthy else 'ISSUES FOUND'}",
            *(f"- {name}: {'ok' if info['ok'] else 'FAIL'} ({info['detail']})" for name, info in checks.items()),
        ]
        _emit({"version": APP_VERSION, "ok": healthy, "checks": checks}, "\n".join(lines), args.json)
        return 0 if healthy else 1

    now = now_utc()
    stamp = format_utc(now)

    # Validate targets and handle --dry-run before touching SQLite so dry-runs perform zero disk writes.
    if args.command in {"snooze", "mute", "unmute", "decide"}:
        try:
            clean_target = validate_target_key(args.target)
        except ValueError as exc:
            return _emit_error(
                "invalid_target",
                str(exc),
                as_json=args.json,
                next_command="project-hub brief --json",
            )
        if args.command == "decide" and args.action == "confirm-public":
            if (
                not re.fullmatch(r"[^/#]+/[^/#]+#visibility", clean_target)
                or not re.fullmatch(r"[0-9a-f]{12}", args.fingerprint or "")
                or not args.reason.strip()
            ):
                return _emit_error(
                    "invalid_input", "confirm-public requires owner/repo#visibility, a fingerprint and a reason",
                    as_json=args.json, next_command="project-hub brief --sync --json",
                )
            if config.matches(config.expected_private, clean_target.removesuffix("#visibility")):
                return _emit_error(
                    "invalid_input", "cannot override expected_private or restricted_repos",
                    as_json=args.json,
                )
        if args.dry_run:
            if args.command == "snooze":
                if args.days < 1:
                    return _emit_error(
                        "invalid_input",
                        "days must be >= 1",
                        as_json=args.json,
                        next_command="project-hub schema --command snooze",
                    )
                until = format_utc(now + timedelta(days=args.days))
                if log:
                    log({"event": "dry_run", "command": "snooze"})
                _emit(
                    {
                        "dry_run": True,
                        "target": clean_target,
                        "action": "snooze",
                        "snooze_until": until,
                        "reason": args.reason,
                    },
                    _t(lang, f"[dry-run] would snooze {clean_target} until {until}", f"[演练] 将暂缓 {clean_target} 至 {until}"),
                    args.json,
                )
                return 0
            if args.command == "mute":
                if log:
                    log({"event": "dry_run", "command": "mute"})
                _emit(
                    {"dry_run": True, "target": clean_target, "action": "mute", "reason": args.reason},
                    _t(lang, f"[dry-run] would mute {clean_target}", f"[演练] 将静音 {clean_target}"),
                    args.json,
                )
                return 0
            if args.command == "unmute":
                if log:
                    log({"event": "dry_run", "command": "unmute"})
                _emit(
                    {"dry_run": True, "target": clean_target, "action": "unmute"},
                    _t(lang, f"[dry-run] would unmute {clean_target}", f"[演练] 将解除 {clean_target}"),
                    args.json,
                )
                return 0
            if args.command == "decide":
                if args.action == "snooze" and args.days < 1:
                    return _emit_error(
                        "invalid_input",
                        "days must be >= 1",
                        as_json=args.json,
                        next_command="project-hub schema --command decide",
                    )
                until = format_utc(now + timedelta(days=args.days)) if args.action == "snooze" else None
                if log:
                    log({"event": "dry_run", "command": "decide"})
                _emit(
                    {
                        "dry_run": True,
                        "target": clean_target,
                        "action": args.action,
                        "snooze_until": until,
                        "reason": args.reason,
                    },
                    _t(
                        lang,
                        f"[dry-run] would record {args.action} for {clean_target}",
                        f"[演练] 将为 {clean_target} 记录 {args.action}",
                    ),
                    args.json,
                )
                return 0
    else:
        clean_target = ""

    if args.command == "backup" and args.dry_run:
        try:
            output = ensure_outside_repo(args.output, root)
            if output.is_symlink():
                raise ValueError(f"backup target must not be a symlink: {output}")
            if output.exists():
                raise FileExistsError(f"backup target already exists: {output}")
            db_path = safe_home / "project-hub.db"
            if not db_path.is_file():
                raise FileNotFoundError(f"database not found: {db_path}")
            if log:
                log({"event": "dry_run", "command": "backup"})
            _emit(
                {"dry_run": True, "backup": str(output), "source": str(db_path)},
                _t(lang, f"[dry-run] would create backup: {output}", f"[演练] 将创建备份：{output}"),
                args.json,
            )
            return 0
        except FileExistsError as exc:
            return _emit_error("file_exists", str(exc), as_json=args.json)
        except FileNotFoundError as exc:
            return _emit_error(
                "db_not_found",
                str(exc),
                as_json=args.json,
                next_command="project-hub sync --json",
            )
        except ValueError as exc:
            return _emit_error(
                _error_code_for_value_error(str(exc), "invalid_input"),
                str(exc),
                as_json=args.json,
                next_command="project-hub schema --command backup",
            )

    try:
        store = Store(safe_home, restricted_repos=config.restricted_repos, expected_private=config.expected_private)
    except (OSError, ValueError) as exc:
        return _emit_error(
            "store_error",
            str(exc),
            as_json=args.json,
            next_command="project-hub doctor --json",
        )

    try:
        if args.command == "sync":
            repos, locals_list, gaps = _run_sync(
                config, store, include_local=not args.no_local, gh_runner=gh_runner, log=log
            )
            repo_count, local_count = len(repos), len(locals_list)
            gaps.extend(f"{r.full_name}: {r.sync_gap}" for r in repos if r.sync_gap)
            gaps.extend(f"{item.repo} (local): {item.sync_gap}" for item in locals_list if item.sync_gap)
            payload = {"synced_at": stamp, "repos": repo_count, "locals": local_count, "gaps": gaps}
            text = _t(
                lang,
                f"synced {repo_count} remote repo(s) and {local_count} local checkout(s)",
                f"已同步 {repo_count} 个远端仓库、{local_count} 个本地目录",
            )
            if gaps:
                text += _t(
                    lang,
                    f" ({len(gaps)} gap(s): {', '.join(gaps)})",
                    f"（{len(gaps)} 项缺口：{', '.join(gaps)}）",
                )
            _emit(payload, text, args.json)
            return 2 if gaps else 0

        if args.command == "brief":
            global_gaps: list[str] = []
            if args.sync:
                repos, locals_list, global_gaps = _run_sync(
                    config, store, include_local=not args.no_local, gh_runner=gh_runner, log=log
                )
                # A live report must never borrow missing observations from an earlier run.
                locals_map = {item.repo: item for item in locals_list}
                decisions = {item.target_key: item for item in store.list_decisions()}
            else:
                repos, locals_map, decisions = store.load_state()
                global_gaps = store.cached_gaps()
                if args.no_local:
                    locals_map = {}
            brief = evaluate(
                repos,
                locals_map,
                decisions,
                config,
                now,
                public_watches=store.public_watches(),
                protected_ids=store.protected_ids(),
                extra_gaps=global_gaps,
                has_synced=store.has_remote_sync(),
                lang=lang,
                level=args.level,
            )
            if log:
                log({
                    "event": "brief",
                    "total_repos": brief.total_repos,
                    "urgent": len(brief.urgent),
                    "quick": len(brief.quick),
                    "silent": len(brief.silent_repos),
                    "gaps": len(brief.gaps),
                    "level": args.level,
                })
            payload = brief_to_dict(brief)
            payload["source"] = "live" if args.sync else "cache"
            payload["local_checkouts"] = len(locals_map)
            payload["level"] = args.level
            _emit(payload, format_brief_text(brief, lang=lang), args.json)
            return 2 if brief.gaps else 0

        if args.command == "snooze":
            if args.days < 1:
                raise ValueError("days must be >= 1")
            until = format_utc(now + timedelta(days=args.days))
            decision = Decision(
                target_key=clean_target,
                action="snooze",
                reason=args.reason,
                snooze_until=until,
                fingerprint=args.fingerprint,
                created_at=stamp,
            )
            store.set_decision(decision)
            _emit(
                {"target": clean_target, "action": "snooze", "snooze_until": until, "dry_run": False},
                _t(lang, f"snoozed {clean_target} until {until}", f"已暂缓 {clean_target} 至 {until}"),
                args.json,
            )
            return 0

        if args.command == "mute":
            decision = Decision(target_key=clean_target, action="mute", reason=args.reason, created_at=stamp)
            store.set_decision(decision)
            _emit(
                {"target": clean_target, "action": "mute", "dry_run": False},
                _t(lang, f"muted {clean_target}", f"已静音 {clean_target}"),
                args.json,
            )
            return 0

        if args.command == "unmute":
            removed = store.remove_decision(clean_target, stamp)
            _emit(
                {"target": clean_target, "removed": removed, "dry_run": False},
                _t(
                    lang,
                    f"{'unmuted' if removed else 'not found'}: {clean_target}",
                    f"{'已解除' if removed else '未找到记录'}：{clean_target}",
                ),
                args.json,
            )
            return 0

        if args.command == "decide":
            if args.action == "snooze" and args.days < 1:
                raise ValueError("days must be >= 1")
            until = format_utc(now + timedelta(days=args.days)) if args.action == "snooze" else None
            decision = Decision(
                target_key=clean_target,
                action=args.action,
                reason=args.reason,
                snooze_until=until,
                fingerprint=args.fingerprint,
                created_at=stamp,
            )
            if args.action == "confirm-public":
                store.confirm_public(decision, evidence=args.evidence)
            else:
                store.set_decision(decision, evidence=args.evidence)
            _emit(
                {"target": clean_target, "action": args.action, "snooze_until": until, "dry_run": False},
                _t(lang, f"recorded {args.action} for {clean_target}", f"已为 {clean_target} 记录 {args.action}"),
                args.json,
            )
            return 0

        if args.command == "decisions":
            items = store.list_decisions()
            if not items:
                text = _t(lang, "No active triage decisions.", "当前没有生效中的静音或暂缓决策。")
            else:
                lines = [
                    _t(lang, f"Active decisions ({len(items)}):", f"当前生效决策（{len(items)}）："),
                    *(
                        f"- {d.target_key} [{d.action}]"
                        + (f" until {d.snooze_until}" if d.snooze_until else "")
                        + f" — {d.reason}"
                        for d in items
                    ),
                ]
                text = "\n".join(lines)
            _emit([asdict(d) for d in items], text, args.json)
            return 0

        if args.command == "stats":
            stats = store.query_stats(args.days, now)
            lines = [
                _t(
                    lang,
                    f"Stats for the last {stats['window_days']} day(s) (since {stats['since']})",
                    f"最近 {stats['window_days']} 天统计（自 {stats['since']}）",
                ),
                _t(
                    lang,
                    f"- Sync runs: {stats['runs_count']} | Active repos: {len(stats['active_repos'])}",
                    f"- 同步次数：{stats['runs_count']}｜活跃仓：{len(stats['active_repos'])}",
                ),
                _t(
                    lang,
                    f"- Open items: {stats['open_items_count']} | Closed in window: {stats['closed_items_count']}",
                    f"- 当前开放项：{stats['open_items_count']}｜窗口内收尾项：{stats['closed_items_count']}",
                ),
                _t(
                    lang,
                    f"- CI failure repos: {len(stats['recurring_ci_failures'])} | Unpushed/dirty locals: {len(stats['unpushed_locals'])}",
                    f"- CI 失败记录：{len(stats['recurring_ci_failures'])} 个仓｜本地未推送/脏工作区：{len(stats['unpushed_locals'])} 个仓",
                ),
            ]
            _emit(stats, "\n".join(lines), args.json)
            return 0

        if args.command == "backup":
            output = ensure_outside_repo(args.output, root)
            store.backup(output)
            _emit(
                {"backup": str(output), "dry_run": False},
                _t(lang, f"backup created: {output}", f"已创建一致备份：{output}"),
                args.json,
            )
            return 0
    except FileExistsError as exc:
        return _emit_error("file_exists", str(exc), as_json=args.json)
    except ValueError as exc:
        return _emit_error(
            _error_code_for_value_error(str(exc), "invalid_input"),
            str(exc),
            as_json=args.json,
            next_command=f"project-hub schema --command {args.command}",
        )
    except OSError as exc:
        return _emit_error("io_error", str(exc), as_json=args.json, retryable=True)

    return 1
