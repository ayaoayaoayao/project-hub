"""Check the separation between the live private view and portable outputs."""
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import dashboard
import github_checks as gh
import overview
import personal
import reporting
from policy import resolve, snapshot_policy
from review import ROOT, read, utc
from test_overview import BRANCH, DATE, META, SHA, config, target


def live_fixture():
    return [
        META,
        [dict(id=2, path="test.yml", state="active", name="构建检查")],
        BRANCH,
        [dict(id=135, workflow_id=2, head_sha=SHA, head_branch="main", status="completed", conclusion="failure")],
        [[6, "open", True, None], [7, "open", False, "整理文档"]],
        [[6, 1, "open", False, "修复 <img>\n`错误`"], [8, 1, "open", True, "新草稿"]],
        META, BRANCH,
    ]


def scope():
    return {"version": "0.4", "scope": [target(profile="sandbox", enable=["ci"], display_name="工具箱")]}


class PersonalTests(unittest.TestCase):
    def test_private_scan_and_handoff_do_not_change_evidence_or_logs(self):
        with tempfile.TemporaryDirectory() as folder:
            source, evidence, handoff, log = (Path(folder) / key for key in ("config", "data", "note", "log"))
            source.write_text(json.dumps(scope()))
            out, err = io.StringIO(), io.StringIO()
            replies = [subprocess.CompletedProcess([], 0, json.dumps(data)) for data in live_fixture()]
            with patch("scan.subprocess.run", side_effect=replies) as run, redirect_stderr(err), redirect_stdout(out):
                rc = overview.main(["scan", str(source), "--personal", "--format", "html", "--verbose",
                                    "--save-evidence", str(evidence), "--save-handoff", str(handoff),
                                    "--log-file", str(log)])
            self.assertEqual(rc, 0)
            self.assertEqual(run.call_count, 8)
            board, note = out.getvalue(), handoff.read_text(encoding="utf-8")
            self.assertIn("修复 &lt;img&gt;", board)
            self.assertNotIn("<img>", board)
            self.assertIn("`` 修复 <img> `错误` ``", note)
            packet = read(evidence)
            summary = overview.summarize(packet)
            portable = evidence.read_text() + log.read_text() + err.getvalue() + dashboard.render(summary)
            for value in ("工具箱", "构建检查", "新草稿", "整理文档", "example/hidden", "https://github.com/"):
                self.assertIn(value, board)
                self.assertIn(value, note)
                self.assertNotIn(value, portable)
            for path in ("pull/6", "pull/8", "issues/7", "actions/runs/135"):
                self.assertIn(f'href="https://github.com/example/hidden/{path}"', board)
            self.assertNotIn("/issues/6", board)
            self.assertEqual(summary["version"], "0.3")

    def test_details_follow_rechecks_and_current_runs_only(self):
        items = resolve(scope())
        for change in ("visibility", "head", "stale"):
            replies = live_fixture()
            if change == "visibility":
                replies[-2] = dict(META, visibility="public")
                replies.pop()
            elif change == "head":
                replies[-1] = dict(BRANCH, sha="c"*40)
            else:
                replies[3][0]["head_sha"] = "b"*40
                replies.insert(3, [])
            details = {}
            with patch.object(gh, "now", return_value=utc(DATE)):
                rows = gh.collect(items, Mock(side_effect=replies), personal=details)
            summary = reporting.analyze(snapshot_policy(items), rows, utc(DATE))
            view = personal.enrich(summary, items, details)
            result = reporting.markdown(view)
            self.assertNotIn("/actions/runs/", result)
            if change == "visibility":
                self.assertFalse(details)
                self.assertNotIn("personal", view["projects"][0])
            else:
                self.assertIn("工具箱", result)
                self.assertIn("/pull/6", result)
                self.assertEqual("构建检查" in result, change == "stale")

    def test_personal_mode_does_not_expand_scope_or_overwrite_evidence(self):
        items = resolve(config(target()))
        get = Mock(return_value=META)
        details = {}
        gh.collect(items, get, personal=details)
        get.assert_called_once()
        self.assertFalse(details)
        self.assertEqual(resolve(read(ROOT / "examples/personal.json"))["demo"]["display_name"], "示例工具箱")
        with tempfile.TemporaryDirectory() as folder, patch("scan.subprocess.run") as run:
            source = Path(folder) / "scope"
            source.write_text(json.dumps(scope()))
            same = Path(folder) / "same"
            with redirect_stderr(io.StringIO()):
                self.assertEqual(overview.main(["scan", str(source), "--personal", "--output", str(same),
                                                "--save-evidence", str(same)]), 1)
            self.assertFalse(same.exists())
            run.assert_not_called()
