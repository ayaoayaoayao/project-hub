"""Concurrent, read-only local Git scanner with safe submodule support."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from project_hub.models import Config, LocalFact, format_utc, now_utc

EventLogger = Callable[[dict[str, Any]], None]
LOCAL_GAP_CODES = ("origin_mismatch", "local_unavailable", "ahead_unavailable")

ORIGIN_PATTERN = re.compile(
    r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/|ssh://git@ssh\.github\.com:443/)"
    r"([a-z0-9-]+/[a-z0-9_.-]+)",
    re.IGNORECASE,
)
AB_PATTERN = re.compile(r"\+(\d+)\s+-(\d+)")


def check_git_version() -> tuple[bool, str]:
    try:
        res = subprocess.run(
            ["git", "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return True, res.stdout.strip()
        return False, "git_unavailable"
    except (OSError, subprocess.SubprocessError):
        return False, "git_not_installed"


def _run_git(cwd: Path, args: list[str], timeout: int = 10) -> tuple[int, str]:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    cmd = [
        "git",
        "--no-pager",
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.untrackedCache=false",
        *args,
    ]
    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
        )
        return result.returncode, result.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def resolve_local_path(full_name: str, config: Config, pending_path: str | None = None) -> Path | None:
    """Select a configured checkout. A required path can be temporarily unavailable."""
    override = config.override_for(full_name)
    if override and override.local_path:
        return Path(override.local_path).expanduser()
    short_name = full_name.rsplit("/", 1)[-1]
    candidates = [root / short_name for root in config.local_roots]
    # Rebuild from current scope. Never probe an arbitrary path from the cache
    # or silently replace a pending checkout with a different clean clone.
    if pending_path:
        for candidate in candidates:
            if str(candidate.absolute()) == pending_path:
                return candidate
    return next((path for path in candidates if (path / ".git").exists()), None)


def _origin_matches(local_path: Path, full_name: str) -> bool:
    rc, stdout = _run_git(local_path, ["config", "--get-all", "remote.origin.url"])
    if rc != 0:
        return False
    urls = [line.strip() for line in stdout.splitlines() if line.strip()]
    if len(urls) != 1:
        return False
    match = ORIGIN_PATTERN.fullmatch(urls[0])
    if not match:
        return False
    origin_repo = match.group(1).lower().removesuffix(".git")
    return origin_repo == full_name.lower()


def _parse_porcelain_v2(
    stdout: str,
) -> tuple[str | None, str | None, str, int | None, int | None, int, int, int, int]:
    branch: str | None = None
    head_sha: str | None = None
    tracking = "untracked"
    ahead: int | None = None
    behind: int | None = None
    dirty_count = 0
    untracked_count = 0
    sub_dirty_paths: set[str] = set()
    sub_drift_paths: set[str] = set()

    entries = stdout.split("\0")
    idx = 0
    while idx < len(entries):
        rec = entries[idx]
        idx += 1
        if not rec:
            continue
        if rec.startswith("# "):
            key, _, val = rec[2:].partition(" ")
            if key == "branch.oid":
                head_sha = None if val == "(initial)" else val
            elif key == "branch.head":
                if val == "(detached)":
                    branch = None
                    tracking = "detached"
                else:
                    branch = val
            elif key == "branch.upstream":
                tracking = "tracked"
            elif key == "branch.ab":
                match = AB_PATTERN.fullmatch(val)
                if match:
                    ahead, behind = int(match.group(1)), int(match.group(2))
        elif rec.startswith("? "):
            untracked_count += 1
        elif rec.startswith(("1 ", "2 ", "u ")):
            maxsplit = 8 if rec.startswith("1 ") else (9 if rec.startswith("2 ") else 10)
            fields = rec.split(" ", maxsplit)
            if rec.startswith("2 "):
                idx += 1
            sub_state = fields[2] if len(fields) > 2 else "...."
            path_field = fields[-1] if fields else ""
            if sub_state.startswith("S"):
                is_sub_drift = len(sub_state) > 1 and sub_state[1] == "C"
                is_sub_dirty = len(sub_state) > 3 and (sub_state[2] == "M" or sub_state[3] == "U")
                if is_sub_drift:
                    sub_drift_paths.add(path_field)
                if is_sub_dirty:
                    sub_dirty_paths.add(path_field)
                if not is_sub_drift and not is_sub_dirty:
                    dirty_count += 1
            else:
                dirty_count += 1

    return (
        branch,
        head_sha,
        tracking,
        ahead,
        behind,
        dirty_count,
        untracked_count,
        len(sub_dirty_paths),
        len(sub_drift_paths),
    )


def _check_submodules(local_path: Path) -> tuple[int, int]:
    """Read non-recursive submodule pointers (+ drift, - uninitialized, U conflict)."""
    rc, stdout = _run_git(local_path, ["submodule", "status"])
    if rc != 0 or not stdout.strip():
        return 0, 0
    drift = 0
    dirty = 0
    for line in stdout.splitlines():
        if not line:
            continue
        marker = line[0]
        if marker in {"+", "-"}:
            drift += 1
        elif marker == "U":
            dirty += 1
    return dirty, drift


def inspect_repo(full_name: str, local_path: Path, observed_at: datetime | None = None) -> LocalFact:
    stamp = format_utc(observed_at or now_utc())
    local_path = local_path.absolute()
    try:
        resolved = local_path.resolve(strict=True)
    except OSError:
        return LocalFact(repo=full_name, local_path=str(local_path), observed_at=stamp, sync_gap="local_unavailable")

    if not _origin_matches(resolved, full_name):
        return LocalFact(repo=full_name, local_path=str(local_path), observed_at=stamp, sync_gap="origin_mismatch")

    rc, status_out = _run_git(
        resolved,
        ["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=normal"],
    )
    if rc != 0:
        return LocalFact(repo=full_name, local_path=str(local_path), observed_at=stamp, sync_gap="local_unavailable")

    (
        branch,
        head_sha,
        tracking,
        ahead,
        behind,
        dirty_count,
        untracked_count,
        sub_dirty,
        sub_drift,
    ) = _parse_porcelain_v2(status_out)

    gap = None
    if head_sha and ahead is None:
        # No usable upstream. Compare this exact commit with locally known origin refs.
        rc, count = _run_git(resolved, ["rev-list", "--count", head_sha, "--not", "--remotes=origin"])
        if rc == 0 and count.strip().isdigit():
            ahead = int(count)
        else:
            gap = "ahead_unavailable"

    sm_dirty, sm_drift = _check_submodules(resolved)
    sub_dirty = max(sub_dirty, sm_dirty)
    sub_drift = max(sub_drift, sm_drift)

    rc_log, log_out = _run_git(resolved, ["log", "-1", "--format=%cI"])
    last_commit_at = log_out.strip() if rc_log == 0 and log_out.strip() else None

    return LocalFact(
        repo=full_name,
        local_path=str(local_path),
        branch=branch,
        head_sha=head_sha,
        sync_gap=gap,
        dirty_count=dirty_count,
        untracked_count=untracked_count,
        ahead=ahead,
        behind=behind,
        tracking=tracking,
        submodule_dirty=sub_dirty,
        submodule_drift=sub_drift,
        last_commit_at=last_commit_at,
        observed_at=stamp,
    )


def collect_local(
    repo_names: list[str],
    config: Config,
    now: datetime | None = None,
    max_workers: int = 8,
    *,
    log: EventLogger | None = None,
    pending_paths: dict[str, str] | None = None,
) -> list[LocalFact]:
    targets: list[tuple[str, Path]] = []
    missing: list[LocalFact] = []
    stamp = now or now_utc()
    pending_paths = pending_paths or {}
    for full_name in repo_names:
        if config.matches(config.restricted_repos, full_name):
            continue
        path = resolve_local_path(full_name, config, pending_paths.get(full_name))
        if path is None:
            continue
        try:
            (path / ".git").stat()
        except OSError:
            missing.append(LocalFact(
                repo=full_name, local_path=str(path.absolute()),
                observed_at=format_utc(stamp), sync_gap="local_unavailable",
            ))
        else:
            targets.append((full_name, path))
    if not targets:
        if log:
            log({"event": "local_scan", "matched": 0, "roots": len(config.local_roots), "gaps": len(missing)})
        return missing
    workers = min(max_workers, len(targets))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda pair: inspect_repo(pair[0], pair[1], stamp), targets))
    results.extend(missing)
    results.sort(key=lambda item: item.repo.lower())
    if log:
        gaps = sum(1 for item in results if item.sync_gap)
        log({"event": "local_scan", "matched": len(results), "workers": workers, "gaps": gaps})
    return results
