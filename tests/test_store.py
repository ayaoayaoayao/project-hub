"""Offline unit tests for project_hub.store."""

from __future__ import annotations

import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

from project_hub.models import BranchFact, Decision, LocalFact, RepoFact, WorkItemFact, parse_utc
from project_hub.store import Store, storage_contract


class TestStore(unittest.TestCase):
    def test_lifecycle_gap_safety_and_ghost_repo_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "hub-home"
            store = Store(home)
            self.assertFalse(store.has_remote_sync())
            self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(store.db_path.stat().st_mode), 0o600)
            with sqlite3.connect(store.db_path) as conn:
                for table, expected_cols in storage_contract()["tables"].items():
                    actual_cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
                    self.assertEqual(actual_cols, expected_cols)

            pr1 = WorkItemFact(
                item_key="example/app#pr:1",
                repo="example/app",
                kind="pr",
                number=1,
                title="First PR",
                url="https://github.com/example/app/pull/1",
                state="open",
                head_ref="feat/one",
                created_at="2026-12-20T00:00:00Z",
                updated_at="2026-12-20T00:00:00Z",
            )
            repo_app = RepoFact(
                full_name="example/app",
                repo_id=1,
                is_private=False,
                is_archived=False,
                is_fork=False,
                mode="normal",
                default_branch="main",
                head_sha="1111111",
                ci_state="FAILURE",
                pushed_at="2026-12-25T00:00:00Z",
                extra_branches=(BranchFact("feat/one", "2026-12-20T00:00:00Z"),),
                work_items=(pr1,),
            )
            repo_ghost = RepoFact(
                full_name="example/deleted-later",
                repo_id=2,
                is_private=False,
                is_archived=False,
                is_fork=False,
                mode="normal",
                default_branch="main",
            )
            store.save_remote([repo_app, repo_ghost], "2026-12-26T00:00:00Z", 120)
            self.assertTrue(store.has_remote_sync())

            # Gapped sync must NOT close previously open PRs or remove repos when discovery is incomplete.
            repo_gap = RepoFact(
                full_name="example/app",
                repo_id=1,
                is_private=False,
                is_archived=False,
                is_fork=False,
                mode="normal",
                sync_gap="remote_detail_unavailable",
                work_items=(),
            )
            store.save_remote([repo_gap], "2026-12-26T12:00:00Z", 80, complete_discovery=False)
            repos, _, _ = store.load_state()
            self.assertEqual(len(repos), 2)
            self.assertEqual(len(repos[0].work_items), 1)

            # Complete clean sync closes PR #1 and reconciles removed repo_ghost.
            repo_clean = RepoFact(
                full_name="example/app",
                repo_id=1,
                is_private=False,
                is_archived=False,
                is_fork=False,
                mode="normal",
                default_branch="main",
                head_sha="2222222",
                ci_state="SUCCESS",
                pushed_at="2026-12-27T00:00:00Z",
                work_items=(),
            )
            store.save_remote([repo_clean], "2026-12-27T00:00:00Z", 95, complete_discovery=True)
            store.save_local(
                [LocalFact(repo="example/app", local_path="/tmp/app", ahead=2, observed_at="2026-12-27T00:00:00Z")],
                "2026-12-27T00:00:00Z",
                40,
            )

            repos, locals_map, _ = store.load_state()
            self.assertEqual([r.full_name for r in repos], ["example/app"])
            self.assertEqual(repos[0].work_items, ())
            self.assertEqual(locals_map["example/app"].ahead, 2)

            stats = store.query_stats(30, parse_utc("2026-12-27T01:00:00Z"))
            self.assertEqual(stats["closed_items_count"], 1)
            self.assertEqual(stats["recurring_ci_failures"], [{"repo": "example/app", "failures": 1}])

    def test_decisions_tsv_sanitization_list_and_backup_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "hub-home"
            store = Store(home)
            store.set_decision(
                Decision(
                    target_key="example/app",
                    action="snooze",
                    reason="=cmd\tline\nnext",
                    snooze_until="2027-01-03T00:00:00Z",
                    created_at="2026-12-27T00:00:00Z",
                ),
                evidence="@evidence",
            )
            self.assertEqual(len(store.list_decisions()), 1)
            lines = store.tsv_path.read_text(encoding="utf-8").splitlines()
            self.assertIn("'=cmd line next", lines[1])
            self.assertIn("'@evidence", lines[1])

            self.assertTrue(store.remove_decision("example/app", "2026-12-27T01:00:00Z"))
            self.assertEqual(store.list_decisions(), [])

            backup = Path(tmp) / "backup.db"
            store.backup(backup)
            self.assertTrue(backup.exists())
            with self.assertRaises(FileExistsError):
                store.backup(backup)

    def test_branch_merged_pr_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "hub-home")
            repo = RepoFact(
                full_name="example/pub-dated",
                repo_id=201,
                is_private=False,
                is_archived=False,
                is_fork=False,
                mode="normal",
                default_branch="main",
                extra_branches=(
                    BranchFact(
                        name="feat/done",
                        committed_at="2026-12-10T00:00:00Z",
                        merged_pr_number=42,
                        merged_pr_url="https://github.com/example/pub-dated/pull/42",
                    ),
                    BranchFact(name="feat/plain", committed_at="2026-12-11T00:00:00Z"),
                ),
            )
            store.save_remote([repo], "2026-12-27T00:00:00Z", 50)
            loaded, _, _ = store.load_state()
            by_name = {b.name: b for b in loaded[0].extra_branches}
            self.assertEqual(by_name["feat/done"].merged_pr_number, 42)
            self.assertEqual(by_name["feat/done"].merged_pr_url, "https://github.com/example/pub-dated/pull/42")
            self.assertIsNone(by_name["feat/plain"].merged_pr_number)
            self.assertIsNone(by_name["feat/plain"].merged_pr_url)


if __name__ == "__main__":
    unittest.main()
