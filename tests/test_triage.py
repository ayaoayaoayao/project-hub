"""Offline unit tests for hub.triage."""

from __future__ import annotations

import unittest

from hub.models import (
    BranchFact,
    Config,
    Decision,
    LocalFact,
    RepoFact,
    WorkItemFact,
    parse_utc,
)
from hub.triage import evaluate, format_brief_text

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
    def test_quiet_brief_is_one_line(self) -> None:
        brief = evaluate([_repo("example/calm")], {}, {}, Config(), NOW)
        self.assertTrue(brief.is_quiet)
        self.assertEqual(format_brief_text(brief), "全部 1 个项目安静正常，无需你处理。")

    def test_visibility_drift_cannot_be_muted_or_snoozed(self) -> None:
        cfg = Config(expected_private=frozenset({"example/secret"}))
        repo = _repo("example/secret", is_private=False, mode="restricted")
        decisions = {
            "example/secret": Decision("example/secret", "mute", "ignore all", created_at="2026-12-26T00:00:00Z")
        }
        brief = evaluate([repo], {}, decisions, cfg, NOW)
        self.assertEqual(len(brief.urgent), 1)
        self.assertEqual(brief.urgent[0].kind, "visibility_drift")

    def test_pr_stack_collapses_into_one_urgent_item(self) -> None:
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
        self.assertEqual(len(brief.urgent), 1)
        self.assertEqual(brief.urgent[0].kind, "pr_stack")
        # Branches covered by open PRs must NOT trigger stale_branch noise.
        self.assertEqual(brief.quick, ())

    def test_dependabot_green_stale_branch_and_inactive_rules(self) -> None:
        dep_pr = WorkItemFact(
            item_key="example/lib#pr:9",
            repo="example/lib",
            kind="pr",
            number=9,
            title="Bump deps",
            url="https://github.com/example/lib/pull/9",
            state="open",
            author="dependabot[bot]",
            ci_state="SUCCESS",
            head_ref="dep/bump",
            updated_at="2026-12-26T20:00:00Z",
        )
        repos = [
            _repo("example/lib", work_items=(dep_pr,)),
            _repo("example/fork", is_fork=True, extra_branches=(BranchFact("old-docs", "2026-12-10T00:00:00Z"),)),
            _repo("example/dormant", pushed_at="2026-10-01T00:00:00Z"),
        ]
        brief = evaluate(repos, {}, {}, Config(), NOW)
        kinds = {item.repo: item.kind for item in brief.quick}
        self.assertEqual(kinds["example/lib"], "pr_ready")
        self.assertIn("依赖升级且 CI 已通过", next(i.recommendation for i in brief.quick if i.repo == "example/lib"))
        self.assertEqual(kinds["example/fork"], "stale_branch")
        self.assertEqual(kinds["example/dormant"], "inactive_repo")

    def test_snooze_expiry_maintenance_and_ack_wake_on_change(self) -> None:
        repo_ci = _repo("example/ci", ci_state="FAILURE", head_sha="aaa")
        repo_old = _repo("example/old", pushed_at="2026-10-01T00:00:00Z")
        repo_old_ci = _repo("example/old-ci", pushed_at="2026-10-01T00:00:00Z", ci_state="FAILURE")

        # Expired snooze wakes up.
        expired = {"example/ci": Decision("example/ci", "snooze", "later", snooze_until="2026-12-26T00:00:00Z")}
        brief1 = evaluate([repo_ci], {}, expired, Config(), NOW)
        self.assertEqual(len(brief1.urgent), 1)

        # Active snooze suppresses.
        active = {"example/ci": Decision("example/ci", "snooze", "later", snooze_until="2026-12-30T00:00:00Z")}
        brief2 = evaluate([repo_ci], {}, active, Config(), NOW)
        self.assertTrue(brief2.is_quiet)

        # Maintenance suppresses inactive_repo but NOT ci_failure.
        maint = {
            "example/old": Decision("example/old", "maintenance", "done"),
            "example/old-ci": Decision("example/old-ci", "maintenance", "done"),
        }
        brief3 = evaluate([repo_old, repo_old_ci], {}, maint, Config(), NOW)
        self.assertEqual(brief3.quick, ())
        self.assertEqual([i.repo for i in brief3.urgent], ["example/old-ci"])

        # Ack suppresses only matching fingerprint; new SHA wakes it up.
        first_fp = brief1.urgent[0].fingerprint
        acked = {"example/ci#ci": Decision("example/ci#ci", "ack", "known", fingerprint=first_fp)}
        self.assertTrue(evaluate([repo_ci], {}, acked, Config(), NOW).is_quiet)
        changed_ci = _repo("example/ci", ci_state="FAILURE", head_sha="bbb")
        self.assertEqual(len(evaluate([changed_ci], {}, acked, Config(), NOW).urgent), 1)

    def test_local_drift_restricted_count_and_gaps_surface(self) -> None:
        repos = [
            _repo("example/secret", is_private=True, mode="restricted", open_issues_count=2),
            _repo("example/secret-clean", is_private=True, mode="restricted", open_issues_count=0),
            _repo("example/gapped", sync_gap="remote_detail_unavailable"),
        ]
        locals_map = {
            "example/secret-clean": LocalFact(
                repo="example/secret-clean",
                local_path="/tmp/secret-clean",
                dirty_count=1,
                submodule_drift=1,
            )
        }
        brief = evaluate(repos, locals_map, {}, Config(), NOW)
        kinds = {i.repo: i.kind for i in brief.urgent}
        self.assertEqual(kinds["example/secret"], "restricted_attention")
        self.assertEqual(kinds["example/secret-clean"], "local_unpushed_or_dirty")
        self.assertEqual(brief.gaps, ("example/gapped: remote_detail_unavailable",))
        self.assertFalse(brief.is_quiet)


if __name__ == "__main__":
    unittest.main()
