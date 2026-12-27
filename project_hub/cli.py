"""Thin CLI entrypoint composing remote_github, local_git, store, and triage."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from project_hub import APP_VERSION
from project_hub.local_git import check_git_version, collect_local
from project_hub.models import (
    DEFAULT_CONFIG,
    Config,
    Decision,
    ensure_outside_repo,
    format_utc,
    load_config,
    now_utc,
    resolve_config_path,
)
from project_hub.remote_github import check_gh_status, collect_remote, run_gh
from project_hub.store import Store
from project_hub.triage import brief_to_dict, evaluate, format_brief_text

REPO_ROOT = Path(__file__).resolve().parent.parent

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


def _shared_flags_parser(*, suppress_defaults: bool) -> argparse.ArgumentParser:
    default = argparse.SUPPRESS if suppress_defaults else None
    common = argparse.ArgumentParser(add_help=False)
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
    return common


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    root_common = _shared_flags_parser(suppress_defaults=False)
    sub_common = _shared_flags_parser(suppress_defaults=True)

    parser = argparse.ArgumentParser(
        prog="project-hub",
        description="Project Hub · Read-only Attention Firewall for personal GitHub and local Git repositories",
        parents=[root_common],
    )
    parser.add_argument("--version", action="version", version=f"project-hub {APP_VERSION}")

    sub = parser.add_subparsers(dest="command", required=True)

    init_cmd = sub.add_parser("init", help="create a starter config file outside the repository", parents=[sub_common])
    init_cmd.add_argument("--output", type=Path, default=DEFAULT_CONFIG, help="target config file path")
    init_cmd.add_argument("--force", action="store_true", help="overwrite an existing config file")

    sub.add_parser("doctor", help="verify Python, gh auth, git, config, and database health", parents=[sub_common])

    sync_cmd = sub.add_parser("sync", help="collect remote GitHub and local Git facts", parents=[sub_common])
    sync_cmd.add_argument("--no-local", action="store_true", help="skip local checkout scanning")

    brief_cmd = sub.add_parser("brief", help="render quiet-by-default attention brief", parents=[sub_common])
    brief_cmd.add_argument("--sync", action="store_true", help="sync before evaluating brief")
    brief_cmd.add_argument("--no-local", action="store_true", help="skip local scanning when --sync is used")

    snooze_cmd = sub.add_parser("snooze", help="temporarily suppress a repo or item", parents=[sub_common])
    snooze_cmd.add_argument("target", help="repo name or item key")
    snooze_cmd.add_argument("--days", type=int, default=7, help="days to snooze (default: 7)")
    snooze_cmd.add_argument("--reason", default="snoozed by user")
    snooze_cmd.add_argument("--fingerprint", default=None)

    mute_cmd = sub.add_parser("mute", help="mute non-security reminders for a repo or item", parents=[sub_common])
    mute_cmd.add_argument("target", help="repo name or item key")
    mute_cmd.add_argument("--reason", default="muted by user")

    unmute_cmd = sub.add_parser("unmute", help="remove a snooze, mute, or maintenance decision", parents=[sub_common])
    unmute_cmd.add_argument("target", help="repo name or item key")

    decide_cmd = sub.add_parser("decide", help="record an explicit triage decision", parents=[sub_common])
    decide_cmd.add_argument("target", help="repo name or item key")
    decide_cmd.add_argument("--action", choices=["ack", "maintenance", "mute", "snooze"], required=True)
    decide_cmd.add_argument("--days", type=int, default=7, help="days when action=snooze")
    decide_cmd.add_argument("--reason", required=True)
    decide_cmd.add_argument("--fingerprint", default=None)
    decide_cmd.add_argument("--evidence", default="")

    sub.add_parser("decisions", help="list active snooze, mute, ack, and maintenance rules", parents=[sub_common])

    stats_cmd = sub.add_parser("stats", help="query historical metrics from SQLite", parents=[sub_common])
    stats_cmd.add_argument("--days", type=int, default=30)

    backup_cmd = sub.add_parser("backup", help="create a consistent SQLite backup outside repository", parents=[sub_common])
    backup_cmd.add_argument("output", type=Path)

    return parser.parse_args(argv)


def _run_sync(
    config: Config,
    store: Store,
    *,
    include_local: bool,
    gh_runner: Callable,
) -> tuple[int, int, list[str], list[str]]:
    now = now_utc()
    stamp = format_utc(now)
    t0 = time.monotonic()
    repos, global_gaps = collect_remote(config, runner=gh_runner)
    remote_ms = int((time.monotonic() - t0) * 1000)
    if repos or not global_gaps:
        store.save_remote(repos, stamp, remote_ms, complete_discovery=not global_gaps)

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

    all_gaps = list(global_gaps) + [f"{r.full_name}: {r.sync_gap}" for r in repos if r.sync_gap] + local_gaps
    return len(repos), local_count, global_gaps, all_gaps


def _emit(payload: object, text: str, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(text)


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

    if args.command == "init":
        try:
            target = ensure_outside_repo(args.output, root)
            _write_starter_config(target, force=args.force)
            lang = args.lang or "en"
            _emit(
                {"config": str(target), "created": True},
                _t(lang, f"starter config created: {target}", f"已创建初始配置：{target}"),
                args.json,
            )
            return 0
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    try:
        discovered_cfg = resolve_config_path(args.config)
        cfg_path = ensure_outside_repo(discovered_cfg, root) if discovered_cfg else None
        home_override = ensure_outside_repo(args.home, root) if args.home else None
        config = load_config(cfg_path, home_override=home_override, lang_override=args.lang)
        safe_home = ensure_outside_repo(config.home, root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    lang = config.lang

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
        lines = [
            f"project-hub {APP_VERSION} doctor: {'OK' if healthy else 'ISSUES FOUND'}",
            *(f"- {name}: {'ok' if info['ok'] else 'FAIL'} ({info['detail']})" for name, info in checks.items()),
        ]
        _emit({"version": APP_VERSION, "ok": healthy, "checks": checks}, "\n".join(lines), args.json)
        return 0 if healthy else 1

    try:
        store = Store(safe_home)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    now = now_utc()
    stamp = format_utc(now)

    try:
        if args.command == "sync":
            repo_count, local_count, _, gaps = _run_sync(
                config, store, include_local=not args.no_local, gh_runner=gh_runner
            )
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
                _, _, global_gaps, _ = _run_sync(
                    config, store, include_local=not args.no_local, gh_runner=gh_runner
                )
            repos, locals_map, decisions = store.load_state()
            brief = evaluate(
                repos,
                locals_map,
                decisions,
                config,
                now,
                extra_gaps=global_gaps,
                has_synced=store.has_remote_sync(),
                lang=lang,
            )
            _emit(brief_to_dict(brief), format_brief_text(brief, lang=lang), args.json)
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
            _emit(
                {"target": args.target, "action": "snooze", "snooze_until": until},
                _t(lang, f"snoozed {args.target} until {until}", f"已暂缓 {args.target} 至 {until}"),
                args.json,
            )
            return 0

        if args.command == "mute":
            decision = Decision(target_key=args.target, action="mute", reason=args.reason, created_at=stamp)
            store.set_decision(decision)
            _emit(
                {"target": args.target, "action": "mute"},
                _t(lang, f"muted {args.target}", f"已静音 {args.target}"),
                args.json,
            )
            return 0

        if args.command == "unmute":
            removed = store.remove_decision(args.target, stamp)
            _emit(
                {"target": args.target, "removed": removed},
                _t(
                    lang,
                    f"{'unmuted' if removed else 'not found'}: {args.target}",
                    f"{'已解除' if removed else '未找到记录'}：{args.target}",
                ),
                args.json,
            )
            return 0

        if args.command == "decide":
            if args.action == "snooze" and args.days < 1:
                raise ValueError("days must be >= 1")
            until = format_utc(now + timedelta(days=args.days)) if args.action == "snooze" else None
            decision = Decision(
                target_key=args.target,
                action=args.action,
                reason=args.reason,
                snooze_until=until,
                fingerprint=args.fingerprint,
                created_at=stamp,
            )
            store.set_decision(decision, evidence=args.evidence)
            _emit(
                {"target": args.target, "action": args.action, "snooze_until": until},
                _t(lang, f"recorded {args.action} for {args.target}", f"已为 {args.target} 记录 {args.action}"),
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
                {"backup": str(output)},
                _t(lang, f"backup created: {output}", f"已创建一致备份：{output}"),
                args.json,
            )
            return 0
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 1
