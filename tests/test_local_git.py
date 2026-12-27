"""Offline unit tests for hub.local_git using real temporary Git repositories."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from hub.local_git import collect_local, inspect_repo
from hub.models import Config


def _git(cwd: Path, *args: str, allow_file_protocol: bool = False) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    cmd = ["git"]
    if allow_file_protocol:
        cmd.extend(["-c", "protocol.file.allow=always"])
    cmd.extend(args)
    result = subprocess.run(cmd, cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return result.stdout


def _init_repo_with_origin(path: Path, full_name: str, *, bare_remote: Path | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")
    if bare_remote is not None:
        _git(path, "init", "--bare", str(bare_remote))
        _git(path, "remote", "add", "origin", str(bare_remote))
        _git(path, "push", "-u", "origin", "main")
        _git(path, "remote", "set-url", "origin", f"https://github.com/{full_name}.git")
    else:
        _git(path, "remote", "add", "origin", f"https://github.com/{full_name}.git")


class TestLocalGit(unittest.TestCase):
    def test_clean_dirty_untracked_and_ahead_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            repo = root / "app"
            _init_repo_with_origin(repo, "example/app", bare_remote=remote)

            clean = inspect_repo("example/app", repo)
            self.assertIsNone(clean.sync_gap)
            self.assertEqual(clean.branch, "main")
            self.assertEqual(clean.dirty_count, 0)
            self.assertEqual(clean.untracked_count, 0)
            self.assertEqual(clean.ahead, 0)
            self.assertEqual(clean.behind, 0)
            self.assertIsNotNone(clean.last_commit_at)

            # Create dirty, untracked, and unpushed commit.
            (repo / "new.txt").write_text("ahead\n", encoding="utf-8")
            _git(repo, "add", "new.txt")
            _git(repo, "commit", "-m", "local commit")
            (repo / "README.md").write_text("modified\n", encoding="utf-8")
            (repo / "temp.txt").write_text("untracked\n", encoding="utf-8")

            dirty = inspect_repo("example/app", repo)
            self.assertEqual(dirty.dirty_count, 1)
            self.assertEqual(dirty.untracked_count, 1)
            self.assertEqual(dirty.ahead, 1)
            self.assertEqual(dirty.tracking, "tracked")

    def test_origin_mismatch_and_detached_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "wrong"
            _init_repo_with_origin(repo, "example/other")
            mismatch = inspect_repo("example/expected", repo)
            self.assertEqual(mismatch.sync_gap, "origin_mismatch")

            _git(repo, "checkout", "--detach", "HEAD")
            detached = inspect_repo("example/other", repo)
            self.assertIsNone(detached.sync_gap)
            self.assertEqual(detached.tracking, "detached")
            self.assertIsNone(detached.branch)

    def test_submodule_clean_drift_and_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            core = root / "core"
            _init_repo_with_origin(core, "example/core")

            parent = root / "parent"
            _init_repo_with_origin(parent, "example/parent")
            _git(parent, "submodule", "add", str(core), "deps/core", allow_file_protocol=True)
            _git(parent, "commit", "-m", "add submodule")

            sub_clean = inspect_repo("example/parent", parent)
            self.assertIsNone(sub_clean.sync_gap)
            self.assertEqual(sub_clean.dirty_count, 0)
            self.assertEqual(sub_clean.submodule_dirty, 0)
            self.assertEqual(sub_clean.submodule_drift, 0)

            # Dirty worktree inside submodule.
            sub_dir = parent / "deps" / "core"
            (sub_dir / "README.md").write_text("sub dirty\n", encoding="utf-8")
            sub_dirty = inspect_repo("example/parent", parent)
            self.assertEqual(sub_dirty.submodule_dirty, 1)

            # Clean submodule worktree, then advance submodule HEAD to create pointer drift.
            (sub_dir / "README.md").write_text("hello\n", encoding="utf-8")
            (sub_dir / "next.txt").write_text("drift\n", encoding="utf-8")
            _git(sub_dir, "add", "next.txt")
            _git(sub_dir, "commit", "-m", "advance sub")
            sub_drift = inspect_repo("example/parent", parent)
            self.assertGreaterEqual(sub_drift.submodule_drift, 1)

    def test_collect_local_uses_local_roots_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo_with_origin(root / "one", "example/one")
            _init_repo_with_origin(root / "two", "example/two")
            cfg = Config(local_roots=(root,))
            results = collect_local(["example/one", "example/two", "example/missing"], cfg)
            self.assertEqual([r.repo for r in results], ["example/one", "example/two"])


if __name__ == "__main__":
    unittest.main()
