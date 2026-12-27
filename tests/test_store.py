"""Offline unit tests for hub.store."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from hub.models import BranchFact, Decision, LocalFact, RepoFact, WorkItemFact, parse_utc
from hub.store import Store


class TestStore(unittest.TestCase):
    def test_permissions_lifecycle_and_gap_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "hub-home"
            store = Store(home)
            self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(store.db_path.stat().st_mode), 0o600)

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
            repo_v1 = RepoFact(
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
            store.save_remote([repo_v1], "2026-12-26T00:00:00Z", 120)

            # A gapped sync must NOT close previously open PRs.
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
            store.save_remote([repo_gap], "2026-12-26T12:00:00Z", 80)
            repos, _, _ = store.load_state()
            self.assertEqual(len(repos[0].work_items), 1)
            self.assertEqual(repos[0].work_items[0].head_ref, "feat/one")

            # A clean sync without PR #1 marks it closed and preserves CI failure history.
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
            store.save_remote([repo_clean], "2026-12-27T00:00:00Z", 95)
            store.save_local(
                [LocalFact(repo="example/app", local_path="/tmp/app", ahead=2, observed_at="2026-12-27T00:00:00Z")],
                "2026-12-27T00:00:00Z",
                40,
            )

            repos, locals_map, _ = store.load_state()
            self.assertEqual(repos[0].work_items, ())
            self.assertEqual(locals_map["example/app"].ahead, 2)

            stats = store.query_stats(30, parse_utc("2026-12-27T01:00:00Z"))
            self.assertEqual(stats["closed_items_count"], 1)
            self.assertEqual(stats["open_items_count"], 0)
            self.assertEqual(stats["recurring_ci_failures"], [{"repo": "example/app", "failures": 1}])
            self.assertEqual(len(stats["unpushed_locals"]), 1)

    def test_decisions_tsv_sanitization_and_backup_exclusive(self) -> None:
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
            lines = store.tsv_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn("'=cmd line next", lines[1])
            self.assertIn("'@evidence", lines[1])

            self.assertTrue(store.remove_decision("example/app", "2026-12-27T01:00:00Z"))
            self.assertFalse(store.remove_decision("example/app", "2026-12-27T02:00:00Z"))
            self.assertEqual(len(store.tsv_path.read_text(encoding="utf-8").splitlines()), 3)

            backup = Path(tmp) / "backup.db"
            store.backup(backup)
            self.assertTrue(backup.exists())
            with self.assertRaises(FileExistsError):
                store.backup(backup)


if __name__ == "__main__":
    unittest.main()
