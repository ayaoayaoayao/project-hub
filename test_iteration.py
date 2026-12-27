"""Regression checks for per-number history and exact-HEAD CI collection."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import github_checks as gh
import history
import overview
from policy import resolve
from review import ROOT, read, utc
from test_overview import BRANCH, DATE, META, SHA, config, target
from test_personal import live_fixture, scope


class BriefTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.before, self.after = (Path(directory.name) / name for name in ("before.json", "after.json"))
        for path in (self.before, self.after):
            path.write_bytes((ROOT / "examples" / path.name).read_bytes())

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(overview.main(list(map(str, args))), expected, err.getvalue())
        return out.getvalue()

    def test_brief_matches_diff_and_tracks_same_numbers_only(self):
        args = ("replay", self.after, "--previous", self.before)
        with patch("subprocess.run") as run:
            result = json.loads(self.invoke(*args, "--format", "json"))
            self.assertEqual(result["version"], "0.5")
            diff = result["comparison"]
            self.assertEqual(diff, json.loads(self.invoke("diff", self.before, self.after, "--format", "json")))
            self.assertEqual(diff["persistent_findings"],
                             [dict(id="demo", priority="P2", reason="open_issues", numbers=[5])])
            for report in (self.invoke(*args), self.invoke(*args, "--format", "html", "--strict", expected=2)):
                for label in ("草稿转待复核 PR #6", "新见 Issue #7", "有工作流失败（测试上次成功）", "推送保护 · 已启用 → 未知"):
                    self.assertIn(label, report)
                self.assertNotIn("https://", report)
            self.assertEqual(self.invoke("replay", self.before, "--previous", self.after, expected=1), "")
            run.assert_not_called()

    def test_lost_observation_and_urgent_findings_override_release(self):
        left, right = read(self.before), read(self.after)
        right["policy"][0]["action"] = "release"
        self.assertEqual(overview.summarize(right)["next_actions"][0]["action"], "test")
        checks = right["rows"][0]["checks"]
        checks["ci"]["value"][0]["status"] = "success"
        checks["issues"] = {"value": [7]}
        checks["pull_requests"] = {"gap": "denied"}
        current = overview.summarize(right)
        self.assertEqual(current["next_actions"][0]["action"], "review")
        diff = history.compare(overview.summarize(left), current)
        self.assertFalse(diff["persistent_findings"])
        self.assertFalse(any(c["check"] == "pull_requests" for c in diff["changes"]))
        right["policy"][0]["expected_visibility"] = "public"
        right["rows"][0]["checks"] = {"metadata": {"value": True}, "visibility": {"value": "private"}}
        self.assertEqual(overview.summarize(right)["next_actions"][0]["action"], "review")

    def test_private_scan_validates_baseline_before_requests_and_keeps_evidence_separate(self):
        source = self.after.with_name("scope.json")
        source.write_text(json.dumps(scope()))
        args = ("scan", source, "--previous", self.before, "--format", "json", "--personal")
        with patch("github_checks.collect") as collect, patch("overview.now", return_value=utc(DATE)):
            self.invoke("scan", source, "--previous", self.after, expected=1)
            collect.assert_not_called()
        packet = read(self.before)
        packet["rows"][0]["checks"]["issues"] = {"gap": "denied"}
        self.before.write_text(json.dumps(packet))
        evidence = self.after.with_name("evidence.json")
        request = Mock(side_effect=live_fixture())
        collect = gh.collect
        with patch("github_checks.collect", side_effect=lambda items, **kw: collect(items, request, **kw)), \
             patch("overview.now", return_value=utc(DATE)), patch("github_checks.now", return_value=utc(DATE)):
            result = json.loads(self.invoke(*args, "--save-evidence", evidence, expected=2))
        self.assertEqual(request.call_count, 8)
        self.assertEqual(result["view"], "personal")
        self.assertIn("example/hidden", json.dumps(result["projects"]))
        portable = json.dumps(result["comparison"], ensure_ascii=False) + evidence.read_text()
        for text in ("example/hidden", "工具箱", "修复", "https://"):
            self.assertNotIn(text, portable)
        self.assertNotIn("comparison", read(evidence))
        self.assertFalse(any(c["check"] == "issues" for c in result["comparison"]["changes"]))


class BatchTests(unittest.TestCase):
    workflows = [dict(id=i, state="active", path=f"{i}.yml", name=f"CI {i}") for i in (1, 2, 3)]
    runs = [dict(workflow_id=i, head_sha=SHA, head_branch="main", id=100+i,
                 status="completed", conclusion="success") for i in (1, 2, 3)]

    def collect(self, batch, fallbacks=(), final=BRANCH):
        items = resolve(config(target(enable=["ci"])))
        req = Mock(side_effect=[META, self.workflows, BRANCH, batch, *fallbacks, META, final])
        personal = {}
        row, = gh.collect(items, req, personal=personal)
        self.assertEqual(req.call_count, 6 + len(fallbacks))
        endpoint, fields = req.call_args_list[3].args
        self.assertTrue(endpoint.endswith(f"/actions/runs?branch=main&head_sha={SHA}&per_page=100"))
        self.assertEqual(fields, gh.BATCH_RUN_FIELDS)
        return row["checks"]["ci"], personal.get("demo", {}).get("ci", [])

    def test_valid_batch_and_final_head_recheck(self):
        page = dict(total_count=3, workflow_runs=self.runs)
        ci, links = self.collect(page)
        self.assertEqual([item["status"] for item in ci["value"]], ["success"] * 3)
        self.assertEqual([item["run_id"] for item in links], [101, 102, 103])
        self.assertEqual(self.collect(page, final=dict(BRANCH, sha="b"*40)), ({"gap": "head_changed"}, []))

    def test_duplicate_and_absent_workflows_use_individual_results(self):
        first, second, third = self.runs
        page = dict(total_count=3, workflow_runs=[first, second, dict(first, id=104)])
        ci, links = self.collect(page, [[dict(first, conclusion="failure", id=105)], [], [dict(third, head_sha="b"*40)]])
        self.assertEqual([item["status"] for item in ci["value"]], ["failure", "stale", "success"])
        self.assertEqual([item["run_id"] for item in links], [105, None, 102])

    def test_incomplete_or_invalid_batch_cannot_mask_failure(self):
        for page in (dict(total_count=4, workflow_runs=self.runs),
                     dict(total_count=3, workflow_runs=[dict(self.runs[0], head_sha="b"*40), *self.runs[1:]]),
                     OSError()):
            ci, _ = self.collect(page, [[dict(run, conclusion="failure")] for run in self.runs])
            self.assertEqual([item["status"] for item in ci["value"]], ["failure"] * 3)
