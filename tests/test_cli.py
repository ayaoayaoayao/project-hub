"""End-to-end offline tests for hub.cli."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from hub.cli import main


def _mock_gh(args: list[str]) -> tuple[int, str, str]:
    if args[1] == "--hostname":
        return 0, json.dumps([
            {
                "id": 1,
                "full_name": "example/app",
                "private": False,
                "archived": False,
                "fork": False,
                "default_branch": "main",
                "pushed_at": "2026-12-26T00:00:00Z",
                "updated_at": "2026-12-26T00:00:00Z",
                "open_issues_count": 1,
                "html_url": "https://github.com/example/app",
            }
        ]), ""
    return 0, json.dumps({
        "data": {
            "r0": {
                "nameWithOwner": "example/app",
                "isPrivate": False,
                "isArchived": False,
                "isFork": False,
                "pushedAt": "2026-12-26T00:00:00Z",
                "updatedAt": "2026-12-26T00:00:00Z",
                "url": "https://github.com/example/app",
                "defaultBranchRef": {
                    "name": "main",
                    "target": {"oid": "abc1234", "committedDate": "2026-12-26T00:00:00Z", "statusCheckRollup": {"state": "SUCCESS"}},
                },
                "refs": {"totalCount": 1, "nodes": [{"name": "main", "target": {"committedDate": "2026-12-26T00:00:00Z"}}]},
                "pullRequests": {"totalCount": 0, "nodes": []},
                "issues": {
                    "totalCount": 1,
                    "nodes": [{
                        "number": 3,
                        "title": "Check copy",
                        "url": "https://github.com/example/app/issues/3",
                        "createdAt": "2026-12-26T00:00:00Z",
                        "updatedAt": "2026-12-26T00:00:00Z",
                    }],
                },
                "latestRelease": None,
            }
        }
    }), ""


class TestCLI(unittest.TestCase):
    def test_end_to_end_sync_brief_mute_unmute_stats_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_repo = root / "repo"
            fake_repo.mkdir()
            home = root / "home"
            backup = root / "backup.db"

            # Reject home inside repository tree.
            err = io.StringIO()
            with redirect_stderr(err):
                rc = main(["--home", str(fake_repo / "bad"), "stats"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 1)

            # Sync + brief JSON.
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["--home", str(home), "--json", "brief", "--sync", "--no-local"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 0)
            brief = json.loads(out.getvalue())
            self.assertFalse(brief["is_quiet"])
            self.assertEqual(len(brief["quick"]), 1)

            # Mute -> quiet.
            self.assertEqual(main(["--home", str(home), "mute", "example/app", "--reason", "later"], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["--home", str(home), "brief"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 0)
            self.assertIn("无需你处理", out.getvalue())

            # Snooze/unmute/decide/stats/backup.
            self.assertEqual(main(["--home", str(home), "unmute", "example/app"], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            self.assertEqual(main(["--home", str(home), "snooze", "example/app", "--days", "3"], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            self.assertEqual(
                main(["--home", str(home), "decide", "example/app", "--action", "maintenance", "--reason", "stable"], gh_runner=_mock_gh, repo_root=fake_repo),
                0,
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["--home", str(home), "--json", "stats", "--days", "7"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 0)
            stats = json.loads(out.getvalue())
            self.assertEqual(stats["runs_count"], 1)

            self.assertEqual(main(["--home", str(home), "backup", str(backup)], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            self.assertTrue(backup.exists())


if __name__ == "__main__":
    unittest.main()
