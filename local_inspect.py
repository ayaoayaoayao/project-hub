"""Opt-in observations of a local checkout."""
import os
import re
import subprocess
from pathlib import Path


class LocalGap(Exception):
    """The local checkout cannot safely be summarized."""


def require(condition, reason):
    if not condition:
        raise LocalGap(reason)


ORIGIN = re.compile(
    rb"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/|ssh://git@ssh\.github\.com:443/)"
    rb"([a-z0-9-]+/[a-z0-9_.-]+)", re.IGNORECASE,
)
COUNTS = re.compile(rb"\+([0-9]+) -([0-9]+)")


def git(cwd, *args, git_dir=None, missing=False):
    env = {
        "PATH": os.defpath,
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
    command = ["git", "--no-pager", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
               "-c", "core.untrackedCache=false"]
    if git_dir is not None:
        command.append(f"--git-dir={git_dir}")
    try:
        result = subprocess.run(command + list(args), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise LocalGap("local_unavailable") from None
    if missing and result.returncode == 1:
        return None
    require(result.returncode == 0, "local_unavailable")
    return result.stdout


def verify_local_config(config, item):
    # Read only this file, without discovering a checkout or following includes.
    records = git(config.anchor, "config", "--file", str(config), "--no-includes", "--null", "--list")
    origins = []
    for record in records.split(b"\0"):
        key, _, value = record.partition(b"\n")
        require(not key.startswith((b"include.", b"includeif.", b"filter.", b"extensions.", b"url."))
                and key not in {b"core.worktree", b"core.alternaterefscommand"}, "local_unavailable")
        if key == b"remote.origin.url":
            origins.append(value)
    match = ORIGIN.fullmatch(origins[0]) if len(origins) == 1 else None
    require(match is not None and match[1].lower().removesuffix(b".git") == item["repo"].lower().encode("ascii"),
            "local_mismatch")


def local_status(item):
    """Read a standalone checkout using cached local refs and no Git transport."""
    location = item.get("local_path")
    require(isinstance(location, (str, Path)) and Path(location).is_absolute(), "local_unavailable")
    try:
        root = Path(location).resolve(strict=True)
        git_dir = root / ".git"
        config = git_dir / "config"
        require(git_dir.is_dir() and not git_dir.is_symlink() and not (git_dir / "commondir").exists()
                and config.is_file() and not config.is_symlink(), "local_unavailable")
        shallow = (git_dir / "shallow").exists()
    except (OSError, RuntimeError, ValueError):
        raise LocalGap("local_unavailable") from None
    verify_local_config(config, item)
    top = git(root, "rev-parse", "--show-toplevel", git_dir=git_dir)
    require(top == os.fsencode(root) + b"\n", "local_mismatch")
    # Never recurse into a submodule's configuration or worktree. A checkout
    # with gitlinks cannot provide a complete dirty observation this way.
    index = git(root, "ls-files", "--stage", "-z", git_dir=git_dir)
    require(not any(row.startswith(b"160000 ") for row in index.split(b"\0")), "local_unavailable")
    status = git(root, "status", "--porcelain=v2", "--branch", "--ahead-behind", "-z", "--no-renames",
                 "--untracked-files=normal", "--ignore-submodules=dirty", git_dir=git_dir)
    headers = {}
    dirty = False
    for row in status.split(b"\0"):
        if row.startswith(b"# "):
            key, _, value = row[2:].partition(b" ")
            headers[key] = value
        elif row:
            dirty = True
    require(b"branch.head" in headers, "local_unavailable")
    if headers[b"branch.head"] == b"(detached)":
        return {"dirty": dirty, "ahead": None, "behind": None, "tracking": "detached"}
    if b"branch.upstream" not in headers:
        return {"dirty": dirty, "ahead": None, "behind": None, "tracking": "untracked"}
    upstream = git(root, "rev-parse", "--verify", "--quiet", "--symbolic-full-name", "@{upstream}",
                   git_dir=git_dir, missing=True)
    counts = COUNTS.fullmatch(headers.get(b"branch.ab", b""))
    require(counts and upstream and upstream.startswith(b"refs/remotes/") and not shallow, "local_unavailable")
    ahead, behind = map(int, counts.groups())
    return {"dirty": dirty, "ahead": ahead, "behind": behind, "tracking": "tracked"}
