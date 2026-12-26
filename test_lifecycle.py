"""Offline samples for the evidence lifecycle and opt-in Git boundaries."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import github_checks as gh
import history
import local_inspect
import overview
from evidence import validate
from policy import resolve, snapshot_policy
from review import ROOT, read


class LifecycleTests(unittest.TestCase):
    def test_offline_commands_share_only_sanitized_evidence(self):
        with tempfile.TemporaryDirectory() as folder, patch("subprocess.run") as run:
            first, last, board = (Path(folder) / n for n in ("before.json", "after.json", "board.html"))
            for path in (first, last):
                path.write_bytes((ROOT / "examples" / path.name).read_bytes())

            def invoke(*args, expected=0):
                out = io.StringIO()
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    self.assertEqual(overview.main(list(map(str, args))), expected)
                return out.getvalue()

            diff = json.loads(invoke("diff", first, last, "--format", "json"))
            self.assertEqual({c["number"] for c in diff["changes"] if c["kind"] == "reclassified"}, {4, 6})
            self.assertTrue(any(c["kind"] == "ci_regression" for c in diff["changes"]))
            self.assertIn("不可比较", history.markdown(diff))
            invoke("diff", last, first, expected=1)
            invoke("replay", last, "--format", "html", "--output", board)
            page = board.read_text(encoding="utf-8")
            self.assertIn("default-src 'none'", page)
            self.assertIn("待复核 #6", page)
            self.assertNotIn("https://", page)
            invoke("replay", last, "--output", board, expected=1)
            self.assertEqual(board.read_text(encoding="utf-8"), page)
            self.assertIn("待复核 #6", invoke("handoff", last, "--at", "2026-01-08T09:00:00Z"))
            stale = json.loads(invoke("handoff", last, "--at", "2026-01-10T09:00:00Z",
                                      "--format", "json", expected=2))
            self.assertEqual(stale["projects"][0]["verification_facts"], [])
            run.assert_not_called()

    def test_gaps_and_ambiguous_workflows_never_resolve_findings(self):
        left, right = (read(ROOT / "examples" / name) for name in ("before.json", "after.json"))
        right["rows"][0]["checks"]["issues"] = {"gap": "denied"}
        for packet in (left, right):
            packet["rows"][0]["checks"]["ci"]["value"].append(dict(kind="test", status="success"))
        diff = history.compare(overview.summarize(left), overview.summarize(right))
        for check in ("issues", "ci"):
            self.assertIn(check, {c["check"] for c in diff["non_comparable"]})
            self.assertNotIn(check, {c["check"] for c in diff["changes"]})
        right["version"] = "0.2"
        with self.assertRaises(ValueError):
            validate(right)

    def test_fork_requires_allowlisted_parent_and_stable_heads(self):
        config = read(ROOT / "examples/extended.json")
        items = resolve(config)
        self.assertNotIn("/example/", json.dumps(snapshot_policy(items)))
        config["scope"][1]["upstream"] = "unknown"
        with self.assertRaises(ValueError):
            resolve(config)
        for parent, changed, expected in ((101, False, {"value": {"ahead": 0, "behind": 1}}),
                                          (101, True, {"gap": "blocked"}),
                                          (999, False, {"gap": "upstream_mismatch"})):
            heads = iter(["a"*40, ("c" if changed else "a")*40])
            def request(endpoint, fields):
                source = endpoint.startswith("repos/example/")
                target = items["source" if source else "copy"]
                if "/compare/" in endpoint:
                    self.assertIn("a"*40 + "..." + "b"*40, endpoint)
                    return dict(status="behind", base_sha="a"*40, ahead_by=0, behind_by=1)
                if "/branches/" in endpoint:
                    return dict(name="main", sha=next(heads) if source else "b"*40)
                return dict(id=target["repo_id"], full_name=target["repo"], default_branch="main",
                            visibility="public", parent_id=parent)
            get = Mock(side_effect=request)
            with patch("github_checks.local_status", side_effect=local_inspect.LocalGap("local_unavailable")):
                rows = gh.collect(items, get)
            self.assertEqual(rows[0]["checks"]["upstream_sync"], expected)
            if parent == 999:
                self.assertEqual(get.call_count, 2)

    def test_local_origin_and_filters_checked_before_status(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            subprocess.run(["git", "init", "--quiet", "--template=", str(root)], check=True,
                           env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
            item = dict(repo="example/demo", local_path=str(root))
            config = root / ".git/config"
            with config.open("a") as stream:
                stream.write('[remote "origin"]\n  url = https://github.com/example/demo.git\n')
            (root / "untracked").touch()
            self.assertEqual(local_inspect.local_status(item),
                             dict(tracking="untracked", dirty=True, ahead=None, behind=None))
            with self.assertRaisesRegex(local_inspect.LocalGap, "local_mismatch"):
                local_inspect.local_status(dict(item, repo="example/other"))
            with config.open("a") as stream:
                stream.write('[filter "example"]\n  clean = false\n')
            with self.assertRaisesRegex(local_inspect.LocalGap, "local_unavailable"):
                local_inspect.local_status(item)
