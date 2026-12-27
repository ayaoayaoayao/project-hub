"""Offline unit tests for project_hub.triage."""

from __future__ import annotations

import unittest

from project_hub.models import (
    BranchFact,
    Config,
    Decision,
    LocalFact,
    RepoFact,
    WorkItemFact,
    parse_utc,
)
from project_hub.triage import evaluate, format_brief_text

NOW = parse_utc("2026-12-27T06:00:00Z")


def _repo(name: str, **kwargs) -> RepoFact:
    defaults = dict(
        full_name=name,
        repo_id=1,
        is_private=False,
        is_archived=False,
        is_fork=False,
        mode="normal",
        default_branch="main",
        ci_state="SUCCESS",
        pushed_at="2026-12-26T00:00:00Z",
        url=f"https://github.com/{name}",
    )
    defaults.update(kwargs)
    return RepoFact(**defaults)


class TestTriage(unittest.TestCase):
    def test_quiet_brief_bilingual_and_not_synced_gap(self) -> None:
        brief = evaluate([_repo("example/calm")], {}, {}, Config(), NOW)
        self.assertTrue(brief.is_quiet)
        self.assertIn("Nothing needs your attention", format_brief_text(brief, lang="en"))
        self.assertEqual(format_brief_text(brief, lang="zh"), "全部 1 个项目安静正常，无需你处理。")

        unsynced = evaluate([], {}, {}, Config(), NOW, has_synced=False)
        self.assertFalse(unsynced.is_quiet)
        self.assertEqual(unsynced.gaps, ("not_synced_yet",))

    def test_visibility_drift_cannot_be_muted_or_snoozed(self) -> None:
        cfg = Config(expected_private=frozenset({"example/secret"}))
        repo = _repo("example/secret", is_private=False, mode="restricted")
        decisions = {"example/secret": Decision("example/secret", "mute", "ignore", created_at="2026-12-26T00:00:00Z")}
        brief = evaluate([repo], {}, decisions, cfg, NOW)
        self.assertEqual([i.kind for i in brief.urgent], ["visibility_drift"])

    def test_pr_stack_collapses_and_excludes_open_pr_branches(self) -> None:
        prs = tuple(
            WorkItemFact(
                item_key=f"example/hub#pr:{n}",
                repo="example/hub",
                kind="pr",
                number=n,
                title=f"PR {n}",
                url=f"https://github.com/example/hub/pull/{n}",
                state="open",
                ci_state="SUCCESS",
                head_ref=f"branch-{n}",
                updated_at="2026-12-26T00:00:00Z",
            )
            for n in (2, 3, 4, 5)
        )
        branches = tuple(BranchFact(f"branch-{n}", "2026-12-01T00:00:00Z") for n in (2, 3, 4, 5))
        brief = evaluate([_repo("example/hub", work_items=prs, extra_branches=branches)], {}, {}, Config(), NOW)
        self.assertEqual([i.kind for i in brief.urgent], ["pr_stack"])
        self.assertEqual(brief.quick, ())

    def test_local_unpushed_days_threshold_and_dirty_always_urgent(self) -> None:
        repo = _repo("example/app")
        fresh_ahead = LocalFact(
            repo="example/app",
            local_path="/tmp/app",
            ahead=1,
            last_commit_at="2026-12-27T04:00:00Z",
        )
        stale_ahead = LocalFact(
            repo="example/app",
            local_path="/tmp/app",
            ahead=1,
            last_commit_at="2026-12-24T00:00:00Z",
        )
        brief_fresh = evaluate([repo], {"example/app": fresh_ahead}, {}, Config(), NOW)
        self.assertEqual(brief_fresh.urgent, ())
        self.assertEqual([i.kind for i in brief_fresh.quick], ["local_unpushed_or_dirty"])

        brief_stale = evaluate([repo], {"example/app": stale_ahead}, {}, Config(), NOW)
        self.assertEqual([i.kind for i in brief_stale.urgent], ["local_unpushed_or_dirty"])

    def test_snooze_expiry_maintenance_and_ack_wake_on_change(self) -> None:
        repo_ci = _repo("example/ci", ci_state="FAILURE", head_sha="aaa")
        repo_old = _repo("example/old", pushed_at="2026-10-01T00:00:00Z")
        repo_old_ci = _repo("example/old-ci", pushed_at="2026-10-01T00:00:00Z", ci_state="FAILURE")

        expired = {"example/ci": Decision("example/ci", "snooze", "later", snooze_until="2026-12-26T00:00:00Z")}
        brief1 = evaluate([repo_ci], {}, expired, Config(), NOW)
        self.assertEqual(len(brief1.urgent), 1)

        active = {"example/ci": Decision("example/ci", "snooze", "later", snooze_until="2026-12-30T00:00:00Z")}
        self.assertTrue(evaluate([repo_ci], {}, active, Config(), NOW).is_quiet)

        maint = {
            "example/old": Decision("example/old", "maintenance", "done"),
            "example/old-ci": Decision("example/old-ci", "maintenance", "done"),
        }
        brief3 = evaluate([repo_old, repo_old_ci], {}, maint, Config(), NOW)
        self.assertEqual(brief3.quick, ())
        self.assertEqual([i.repo for i in brief3.urgent], ["example/old-ci"])

        acked = {"example/ci#ci": Decision("example/ci#ci", "ack", "known", fingerprint=brief1.urgent[0].fingerprint)}
        self.assertTrue(evaluate([repo_ci], {}, acked, Config(), NOW).is_quiet)
        changed = _repo("example/ci", ci_state="FAILURE", head_sha="bbb")
        self.assertEqual(len(evaluate([changed], {}, acked, Config(), NOW).urgent), 1)


if __name__ == "__main__":
    unittest.main()
