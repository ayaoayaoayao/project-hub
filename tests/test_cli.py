"""End-to-end offline tests for project_hub.cli."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from project_hub.cli import main


def _mock_gh(args: list[str]) -> tuple[int, str, str]:
    if args[:3] == ["api", "--hostname", "github.com"] and args[3] == "user":
        return 0, "example-user\n", ""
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
                    "target": {
                        "oid": "abc1234",
                        "committedDate": "2026-12-26T00:00:00Z",
                        "statusCheckRollup": {"state": "SUCCESS"},
                    },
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
    def test_end_to_end_init_doctor_flags_after_subcommand_and_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_repo = root / "repo"
            fake_repo.mkdir()
            home = root / "home"
            cfg_path = root / "config.json"
            backup = root / "backup.db"

            # Reject home inside repo.
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["stats", "--home", str(fake_repo / "bad")], gh_runner=_mock_gh, repo_root=fake_repo), 1)

            # Init + doctor with flags AFTER subcommand.
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", "--output", str(cfg_path), "--json"], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            self.assertTrue(cfg_path.exists())

            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["doctor", "--config", str(cfg_path), "--home", str(home), "--json"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            # Brief before first sync exits 2 with not_synced_yet gap.
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["brief", "--config", str(cfg_path), "--home", str(home), "--json"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 2)
            self.assertIn("not_synced_yet", json.loads(out.getvalue())["gaps"])

            # Brief --sync --json works with flags after subcommand.
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(
                    ["brief", "--sync", "--no-local", "--config", str(cfg_path), "--home", str(home), "--json"],
                    gh_runner=_mock_gh,
                    repo_root=fake_repo,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(json.loads(out.getvalue())["quick"]), 1)

            # Mute -> decisions list -> quiet brief in Chinese -> backup.
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(["mute", "example/app", "--reason", "later", "--home", str(home)], gh_runner=_mock_gh, repo_root=fake_repo),
                    0,
                )
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["decisions", "--home", str(home), "--json"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 0)
            self.assertEqual(len(json.loads(out.getvalue())), 1)

            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["brief", "--home", str(home), "--lang", "zh"], gh_runner=_mock_gh, repo_root=fake_repo)
            self.assertEqual(rc, 0)
            self.assertIn("无需你处理", out.getvalue())

            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["backup", str(backup), "--home", str(home)], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            self.assertTrue(backup.exists())


if __name__ == "__main__":
    unittest.main()
