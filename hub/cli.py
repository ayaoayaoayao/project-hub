"""Thin CLI entrypoint composing remote_github, local_git, store, and triage."""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Callable, Sequence

from hub import APP_VERSION
from hub.local_git import collect_local
from hub.models import (
    Config,
    Decision,
    ensure_outside_repo,
    format_utc,
    load_config,
    now_utc,
)
from hub.remote_github import collect_remote, run_gh
from hub.store import Store
from hub.triage import brief_to_dict, evaluate, format_brief_text

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hub",
        description="Project Hub v2 · Attention Firewall for personal GitHub repositories",
    )
    parser.add_argument("--version", action="version", version=APP_VERSION)
    parser.add_argument("--config", type=Path, help="optional JSON config path outside repository")
    parser.add_argument("--home", type=Path, help="private data directory outside repository")
    parser.add_argument("--json", action="store_true", help="emit structured JSON output")

    sub = parser.add_subparsers(dest="command", required=True)

    sync_cmd = sub.add_parser("sync", help="collect remote GitHub and local Git facts")
    sync_cmd.add_argument("--no-local", action="store_true", help="skip local checkout scanning")

    brief_cmd = sub.add_parser("brief", help="render quiet-by-default attention brief")
    brief_cmd.add_argument("--sync", action="store_true", help="sync before evaluating brief")
    brief_cmd.add_argument("--no-local", action="store_true", help="skip local scanning when --sync is used")

    snooze_cmd = sub.add_parser("snooze", help="temporarily suppress a repo or item")
    snooze_cmd.add_argument("target", help="repo name or item key")
    snooze_cmd.add_argument("--days", type=int, default=7, help="days to snooze (default: 7)")
    snooze_cmd.add_argument("--reason", default="snoozed by user")
    snooze_cmd.add_argument("--fingerprint", default=None)

    mute_cmd = sub.add_parser("mute", help="mute non-security reminders for a repo or item")
    mute_cmd.add_argument("target", help="repo name or item key")
    mute_cmd.add_argument("--reason", default="muted by user")

    unmute_cmd = sub.add_parser("unmute", help="remove a snooze, mute, or maintenance decision")
    unmute_cmd.add_argument("target", help="repo name or item key")

    decide_cmd = sub.add_parser("decide", help="record an explicit triage decision")
    decide_cmd.add_argument("target", help="repo name or item key")
    decide_cmd.add_argument("--action", choices=["ack", "maintenance", "mute", "snooze"], required=True)
    decide_cmd.add_argument("--days", type=int, default=7, help="days when action=snooze")
    decide_cmd.add_argument("--reason", required=True)
    decide_cmd.add_argument("--fingerprint", default=None)
    decide_cmd.add_argument("--evidence", default="")

    stats_cmd = sub.add_parser("stats", help="query historical metrics from SQLite")
    stats_cmd.add_argument("--days", type=int, default=30)

    backup_cmd = sub.add_parser("backup", help="create a consistent SQLite backup outside repository")
    backup_cmd.add_argument("output", type=Path)

    return parser.parse_args(argv)


def _run_sync(config: Config, store: Store, *, include_local: bool, gh_runner: Callable) -> tuple[int, int, list[str]]:
    now = now_utc()
    stamp = format_utc(now)
    t0 = time.monotonic()
    repos, remote_gaps = collect_remote(config, runner=gh_runner)
    remote_ms = int((time.monotonic() - t0) * 1000)
    if repos:
        store.save_remote(repos, stamp, remote_ms)

    local_count = 0
    local_gaps: list[str] = []
    if include_local and repos:
        t1 = time.monotonic()
        locals_list = collect_local([r.full_name for r in repos], config, now=now)
        local_ms = int((time.monotonic() - t1) * 1000)
        if locals_list:
            store.save_local(locals_list, stamp, local_ms)
        local_count = len(locals_list)
        local_gaps = [f"{item.repo} (local): {item.sync_gap}" for item in locals_list if item.sync_gap]

    all_gaps = list(remote_gaps) + [f"{r.full_name}: {r.sync_gap}" for r in repos if r.sync_gap] + local_gaps
    return len(repos), local_count, all_gaps


def _emit(payload: object, text: str, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(text)


def main(
    argv: Sequence[str] | None = None,
    *,
    gh_runner: Callable = run_gh,
    repo_root: Path | None = None,
) -> int:
    root = repo_root or REPO_ROOT
    try:
        args = _parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1

    try:
        cfg_path = ensure_outside_repo(args.config, root) if args.config else None
        home_override = ensure_outside_repo(args.home, root) if args.home else None
        config = load_config(cfg_path, home_override=home_override)
        safe_home = ensure_outside_repo(config.home, root)
        store = Store(safe_home)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    now = now_utc()
    stamp = format_utc(now)

    try:
        if args.command == "sync":
            repo_count, local_count, gaps = _run_sync(
                config, store, include_local=not args.no_local, gh_runner=gh_runner
            )
            payload = {"synced_at": stamp, "repos": repo_count, "locals": local_count, "gaps": gaps}
            text = f"synced {repo_count} remote repos and {local_count} local checkouts"
            if gaps:
                text += f" ({len(gaps)} gap(s): {', '.join(gaps)})"
            _emit(payload, text, args.json)
            return 2 if gaps else 0

        if args.command == "brief":
            extra_gaps: list[str] = []
            if args.sync:
                _, _, sync_gaps = _run_sync(
                    config, store, include_local=not args.no_local, gh_runner=gh_runner
                )
                extra_gaps = [g for g in sync_gaps if ":" not in g]
            repos, locals_map, decisions = store.load_state()
            brief = evaluate(repos, locals_map, decisions, config, now, extra_gaps=extra_gaps)
            _emit(brief_to_dict(brief), format_brief_text(brief), args.json)
            return 2 if brief.gaps else 0

        if args.command == "snooze":
            if args.days < 1:
                raise ValueError("days must be >= 1")
            until = format_utc(now + timedelta(days=args.days))
            decision = Decision(
                target_key=args.target,
                action="snooze",
                reason=args.reason,
                snooze_until=until,
                fingerprint=args.fingerprint,
                created_at=stamp,
            )
            store.set_decision(decision)
            _emit({"target": args.target, "action": "snooze", "snooze_until": until}, f"snoozed {args.target} until {until}", args.json)
            return 0

        if args.command == "mute":
            decision = Decision(target_key=args.target, action="mute", reason=args.reason, created_at=stamp)
            store.set_decision(decision)
            _emit({"target": args.target, "action": "mute"}, f"muted {args.target}", args.json)
            return 0

        if args.command == "unmute":
            removed = store.remove_decision(args.target, stamp)
            _emit({"target": args.target, "removed": removed}, f"{'unmuted' if removed else 'not found'}: {args.target}", args.json)
            return 0

        if args.command == "decide":
            until = format_utc(now + timedelta(days=args.days)) if args.action == "snooze" else None
            if args.action == "snooze" and args.days < 1:
                raise ValueError("days must be >= 1")
            decision = Decision(
                target_key=args.target,
                action=args.action,
                reason=args.reason,
                snooze_until=until,
                fingerprint=args.fingerprint,
                created_at=stamp,
            )
            store.set_decision(decision, evidence=args.evidence)
            _emit({"target": args.target, "action": args.action, "snooze_until": until}, f"recorded {args.action} for {args.target}", args.json)
            return 0

        if args.command == "stats":
            stats = store.query_stats(args.days, now)
            lines = [
                f"最近 {stats['window_days']} 天统计（自 {stats['since']}）",
                f"- 同步次数：{stats['runs_count']}｜活跃仓：{len(stats['active_repos'])}",
                f"- 当前开放项：{stats['open_items_count']}｜窗口内收尾项：{stats['closed_items_count']}",
                f"- CI 失败记录：{len(stats['recurring_ci_failures'])} 个仓｜本地未推送/脏工作区：{len(stats['unpushed_locals'])} 个仓",
            ]
            _emit(stats, "\n".join(lines), args.json)
            return 0

        if args.command == "backup":
            output = ensure_outside_repo(args.output, root)
            store.backup(output)
            _emit({"backup": str(output)}, f"backup created: {output}", args.json)
            return 0
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 1
