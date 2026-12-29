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

    def test_stale_branch_merged_verdicts_and_inactive_settings_link(self) -> None:
        merged_single = _repo(
            "example/one",
            extra_branches=(
                BranchFact(
                    "feat/done",
                    "2026-12-01T00:00:00Z",
                    merged_pr_number=42,
                    merged_pr_url="https://github.com/example/one/pull/42",
                ),
            ),
        )
        b_zh = evaluate([merged_single], {}, {}, Config(), NOW, lang="zh")
        self.assertIn("已合入 PR #42", b_zh.quick[0].summary)
        self.assertIn("https://github.com/example/one/branches", b_zh.quick[0].evidence)
        self.assertIn("https://github.com/example/one/pull/42", b_zh.quick[0].evidence)
        b_en = evaluate([merged_single], {}, {}, Config(), NOW, lang="en")
        self.assertIn("merged in PR #42", b_en.quick[0].summary)

        all_merged = _repo(
            "example/all",
            extra_branches=(
                BranchFact("a", "2026-12-01T00:00:00Z", 1, "https://github.com/example/all/pull/1"),
                BranchFact("b", "2026-12-02T00:00:00Z", 2, "https://github.com/example/all/pull/2"),
            ),
        )
        self.assertIn("2 个已合入", evaluate([all_merged], {}, {}, Config(), NOW, lang="zh").quick[0].summary)
        self.assertIn("2 merged stale branches", evaluate([all_merged], {}, {}, Config(), NOW, lang="en").quick[0].summary)

        mixed = _repo(
            "example/mixed",
            extra_branches=(
                BranchFact("a", "2026-12-01T00:00:00Z", 1, "https://github.com/example/mixed/pull/1"),
                BranchFact("b", "2026-12-02T00:00:00Z"),
            ),
        )
        self.assertIn("1 个已合入，1 个未合入", evaluate([mixed], {}, {}, Config(), NOW, lang="zh").quick[0].summary)
        self.assertIn("1 merged, 1 unmerged", evaluate([mixed], {}, {}, Config(), NOW, lang="en").quick[0].summary)

        unmerged = _repo("example/raw", extra_branches=(BranchFact("old", "2026-12-01T00:00:00Z"),))
        raw_item = evaluate([unmerged], {}, {}, Config(), NOW, lang="zh").quick[0]
        self.assertNotIn("已合入", raw_item.summary)
        self.assertEqual(raw_item.evidence, "https://github.com/example/raw/branches")

        inactive = _repo("example/idle", pushed_at="2026-10-01T00:00:00Z")
        self.assertEqual(
            evaluate([inactive], {}, {}, Config(), NOW).quick[0].evidence,
            "https://github.com/example/idle/settings",
        )

    def test_muted_until_and_level_filtering(self) -> None:
        cfg_active = Config(
            restricted_repos=frozenset({"example/priv"}),
            muted_until={"example/priv": "2027-01-10T00:00:00Z"},
        )
        cfg_expired = Config(
            restricted_repos=frozenset({"example/priv"}),
            muted_until={"example/priv": "2026-12-20T00:00:00Z"},
        )
        priv_open = _repo("example/priv", is_private=True, mode="restricted", open_issues_count=2)
        self.assertTrue(evaluate([priv_open], {}, {}, cfg_active, NOW).is_quiet)
        self.assertEqual([i.kind for i in evaluate([priv_open], {}, {}, cfg_expired, NOW).urgent], ["restricted_attention"])

        # Never suppresses visibility_drift even while muted_until is active.
        priv_leaked = _repo("example/priv", is_private=False, mode="restricted", open_issues_count=2)
        self.assertEqual([i.kind for i in evaluate([priv_leaked], {}, {}, cfg_active, NOW).urgent], ["visibility_drift"])

        # Level filter defers quick items and keeps gaps visible.
        quick_only = _repo("example/q", extra_branches=(BranchFact("old", "2026-12-01T00:00:00Z"),))
        urgent_only = evaluate([quick_only], {}, {}, Config(), NOW, level="urgent")
        self.assertTrue(urgent_only.is_quiet)
        self.assertEqual(urgent_only.deferred_quick_count, 1)
        self.assertIn("已延后 1 项快捷待办", format_brief_text(urgent_only, lang="zh"))
        self.assertIn("1 quick item(s) deferred", format_brief_text(urgent_only, lang="en"))

        with_gap = evaluate([quick_only], {}, {}, Config(), NOW, extra_gaps=["discovery_truncated"], level="urgent")
        self.assertFalse(with_gap.is_quiet)
        self.assertEqual(with_gap.gaps, ("discovery_truncated",))
        self.assertEqual(with_gap.deferred_quick_count, 1)

        quick_view = evaluate([priv_leaked, quick_only], {}, {}, cfg_active, NOW, level="quick")
        self.assertEqual(quick_view.urgent, ())
        self.assertEqual(quick_view.deferred_urgent_count, 1)
        self.assertEqual(len(quick_view.quick), 1)
        self.assertIn("隐藏 1 项紧急待办", format_brief_text(quick_view, lang="zh"))


if __name__ == "__main__":
    unittest.main()
