"""Offline trends from synthetic evidence packets."""

import unittest

import overview
import trends


def summary(day, *, candidates=(), drafts=(), issues=(), ci=(), issue_gap=False, absent=False):
    stamp = f"2026-01-{day:02d}T09:00:00Z"
    checks = {
        "metadata": {"value": True}, "visibility": {"value": "private"},
        "pull_requests": {"value": {"open": list(candidates), "draft": list(drafts)}},
        "issues": {"gap": "denied"} if issue_gap else {"value": list(issues)},
        "ci": {"value": [dict(kind=kind, status=status) for kind, status in ci]},
    }
    policy = [dict(id="sample", profile="private-app", expected_visibility="private", attention="focus",
                   stage="development", action="none", fixtures=[], checks=list(checks))]
    rows = [] if absent else [dict(id="sample", observed_at=stamp, checks=checks)]
    return overview.summarize(dict(version="0.2", reference_at=stamp, policy=policy, rows=rows))


class TrendsTests(unittest.TestCase):
    def test_latest_suffix_and_endpoint_changes(self):
        reports = [
            summary(1, candidates=(11,), drafts=(13,), issues=(21,), ci=[("test", "success")]),
            summary(2, candidates=(11, 12), drafts=(13,), issues=(21,), ci=[("test", "failure")]),
            summary(3, candidates=(11, 12, 13), issues=(21, 22), ci=[("test", "failure")]),
        ]
        output = trends.markdown(reports)
        priority, changes = output.split("## 首末次对比")
        self.assertIn("归档巡检 3 次", output)
        self.assertIn("覆盖缺口 0 项", output)
        self.assertIn("测试失败 · 检查工作流 · 最近连续 2 次", priority)
        self.assertIn("PR #11 · 复核 · 最近连续 3 次", priority)
        self.assertIn("PR #12 · 复核 · 最近连续 2 次", priority)
        self.assertIn("Issue #21 · 复核 · 最近连续 3 次", priority)
        self.assertNotIn("#13", priority)
        self.assertIn("草稿转待复核 PR #13", changes)
        self.assertIn("新见 Issue #22", changes)
        self.assertIn("CI 回退", changes)

    def test_gaps_reclassification_and_ambiguous_work_break_continuity(self):
        reports = [
            summary(1, candidates=(11,), issues=(21,), ci=[("test", "failure")]),
            summary(2, drafts=(11,), issue_gap=True, ci=[("test", "failure"), ("test", "failure")]),
            summary(3, candidates=(11,), issues=(21,), ci=[("test", "failure")]),
        ]
        latest = reports[-1]["projects"][0]
        latest.update(repo="fictional-owner/private-demo", title="Private text", url="https://example.invalid/")
        output = trends.markdown(reports)
        self.assertIn("覆盖缺口 1 项，涉及 1 次巡检", output)
        self.assertIn("没有符合条件的连续观测", output)
        self.assertIn("可比较范围内未见此类变化", output)
        for private in (latest["repo"], latest["title"], latest["url"]):
            self.assertNotIn(private, output)

    def test_empty_and_single_scan(self):
        self.assertIn("归档巡检 0 次", trends.markdown([]))
        output = trends.markdown([summary(1, absent=True)])
        self.assertIn("归档巡检 1 次", output)
        self.assertIn("覆盖缺口 5 项", output)
        self.assertIn("至少需要两个不同巡检时点才能比较", output)
