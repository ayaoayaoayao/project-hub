"""Offline acceptance of request scope, evidence, and report boundaries."""
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from jsonschema import ValidationError

import github_checks as gh
import overview
from evidence import validate
from policy import resolve, snapshot_policy
from reporting import analyze, markdown
from review import ROOT, read, utc

DATE = "2026-01-03T10:00:00Z"
SHA = "a" * 40
META = dict(id=1, full_name="example/hidden", visibility="private", pushed_at=DATE,
            has_issues=True, default_branch="main")
BRANCH = dict(name="main", sha=SHA, protected=True)


def target(**options):
    return dict({"id": "demo", "repo_id": 1, "repo": META["full_name"], "fixtures": [],
                 "expected_visibility": "private", "profile": "knowledge-base"}, **options)


def config(*targets):
    return {"version": "0.2", "scope": list(targets)}


def inspect(items, request):
    with patch.object(gh, "now", return_value=utc(DATE)):
        rows = gh.collect(items, request)
    policy = snapshot_policy(items)
    data = dict(version="0.2", reference_at=DATE, rows=rows, policy=policy)
    return analyze(policy, rows, validate(data))


class OverviewTests(unittest.TestCase):
    def test_policy_before_network(self):
        demo = resolve(read(ROOT / "examples/overview.json"))
        self.assertNotIn("issues", demo["alpha"]["checks"])
        self.assertIn("releases", demo["alpha"]["checks"])
        for overrides in ({"disable": ["visibility"]}, {"enable": ["ci"], "disable": ["ci"]},
                          {"enable": ["unknown"]}, {"repo_id": 1.0}, {"review_date": "2026-02-31"},
                          {"pair": {"id": "demo", "path": "../abc"}}, {"fixtures": [1]}):
            with self.subTest(overrides=overrides), self.assertRaises((ValueError, ValidationError)):
                resolve(config(target(**overrides)))
        with self.assertRaises(ValueError):
            resolve(config(target(), target(id="two", repo_id=2, repo="EXAMPLE/hidden")))

    def test_vault_never_requests_contents_or_tasks(self):
        get = Mock(return_value=META)
        result = inspect(resolve(config(target())), get)
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], "repos/example/hidden")
        self.assertEqual(result["gaps"], {"security_status": {"demo": "incomplete"}})
        self.assertEqual(result["coverage"]["pull_requests"]["disabled"], 1)
        self.assertNotIn("example/hidden", markdown(result))
        self.assertIn("未启用 PR 检查", markdown(result))

    def test_identity_and_visibility_stop_at_metadata(self):
        for field, change in (("id", 100), ("visibility", "public")):
            get = Mock(return_value={**META, field: change})
            result = inspect(resolve(config(target(profile="private-app"))), get)
            get.assert_called_once()
            self.assertEqual(result["findings"][0]["priority"], "P0")
            self.assertIn("pull_requests", result["gaps"])

    def test_recheck_drops_details_if_visibility_or_identity_changes(self):
        items = resolve(config(target(enable=["issues"])))
        for second in (dict(META, visibility="public"), dict(META, id=42), OSError()):
            result = inspect(items, Mock(side_effect=[META, [[123, "open", False]], second]))
            self.assertNotIn("issues", result["projects"][0]["observations"])
            self.assertEqual(result["gaps"]["issues"]["demo"], "blocked")

    def test_task_split_and_missing_security(self):
        items = resolve(config(target(profile="sandbox", fixtures=[1])))
        get = Mock(side_effect=[META, [[1, "open", True], [2, "open", True], [4, "open", False]],
                               [[1, 1, "open", False], [2, 1, "open", True], [3, 1, "open", False]], META])
        result = inspect(items, get)
        self.assertEqual((result["candidates"], result["drafts"], result["fixtures"]),
                         (["demo#3"], ["demo#2"], ["demo#1"]))
        self.assertEqual(result["projects"][0]["observations"]["issues"], [4])
        self.assertEqual(result["coverage"]["issues"]["covered"], 1)
        self.assertIn("未知", markdown(result))

    def test_partial_pages_never_report_zero_and_na_excluded(self):
        items = resolve(config(target(profile="sandbox")))
        page = [[i, 1, "open", False] for i in range(1, 101)]
        result = inspect(items, Mock(side_effect=[dict(META, has_issues=False), page, page, META]))
        self.assertEqual(result["gaps"]["pull_requests"]["demo"], "incomplete")
        self.assertNotIn("pull_requests", result["projects"][0]["observations"])
        self.assertEqual(result["coverage"]["issues"]["expected"], 0)
        self.assertEqual(result["coverage"]["issues"]["not_applicable"], 1)
        self.assertIn("PR 和草稿数量未知", markdown(result))

    def test_ci_stale_success_and_deployment_are_distinct(self):
        workflow = ".github/workflows/test.yml"
        items = resolve(config(target(enable=["ci"], expected_workflows=[dict(path=workflow, kind="test")])))
        workflows = [dict(id=2, path=workflow, state="active"),
                     dict(id=3, path="dynamic/pages/pages-build-deployment", state="active")]
        run = dict(workflow_id=2, head_branch="main", head_sha="b"*40, status="completed", conclusion="success")
        for last_head in (SHA, "c"*40):
            get = Mock(side_effect=[META, workflows, BRANCH, [], [run],
                                    [dict(run, workflow_id=3, head_sha=SHA)], META, dict(BRANCH, sha=last_head)])
            result = inspect(items, get)
            if last_head == SHA:
                self.assertEqual(result["projects"][0]["observations"]["ci"],
                                 [dict(kind="deploy", status="success"), dict(kind="test", status="stale")])
            else:
                self.assertEqual(result["gaps"]["ci"]["demo"], "head_changed")

    def test_pair_compares_gitlink_and_intentional_pin(self):
        core = target(id="core", repo_id=2, repo="example/core", profile="paired-core",
                      disable=["ci", "issues", "pull_requests", "branch_protection", "license", "readme"])
        private = target(enable=["paired_revision"], pair={"id": "core", "path": ".core", "pin": "b"*40})
        def get(endpoint, fields):
            if endpoint == "repos/example/core":
                return dict(META, id=2, full_name="example/core", description="private")
            if endpoint == "repos/example/hidden":
                return META
            if endpoint.endswith("/branches/main"):
                return BRANCH
            if "/git/commits/" in endpoint:
                return dict(sha=SHA, tree_sha="d"*40)
            if "/git/trees/" in endpoint:
                return dict(sha="d"*40, truncated=False,
                            tree=[dict(path=".core", type="commit", mode="160000", sha="b"*40)])
            self.fail("unexpected request")
        for expected in ("pinned", "different"):
            requests = Mock(side_effect=get)
            result = inspect(resolve(config(core, private)), requests)
            self.assertEqual(result["projects"][1]["observations"]["paired_revision"], expected)
            if expected == "pinned":
                self.assertNotIn("repos/example/core/branches/main", [c.args[0] for c in requests.call_args_list])
            private["pair"].pop("pin", None)

    def test_replay_requires_identity_before_visibility_or_na(self):
        policy = snapshot_policy(resolve(config(target(profile="sandbox"))))
        checks = {"metadata": {"gap": "denied"}, "issues": {"na": True}}
        packet = dict(version="0.2", reference_at=DATE, policy=policy,
                      rows=[dict(id="demo", observed_at=DATE, checks=checks)])
        with self.assertRaises(ValueError):
            validate(packet)
        checks.pop("issues")
        checks["visibility"] = {"value": "private"}
        with self.assertRaises(ValueError):
            validate(packet)

    def test_root_listing_shared_and_latest_stable_only(self):
        items = resolve(config(target(enable=["license", "readme", "releases"])))
        listing = dict(sha=SHA, truncated=False, tree=[
            dict(path="LICENSE", type="blob", mode="100644", sha=SHA),
            dict(path="README.md", type="commit", mode="160000", sha=SHA),
        ])
        get = Mock(side_effect=[dict(META, spdx_id=None), listing,
                                [[8, False, True, DATE], [7, False, False, DATE], [9, True, False, None]], META])
        data = inspect(items, get)["projects"][0]["observations"]
        self.assertEqual(data["license"], "unrecognized")
        self.assertFalse(data["readme"])
        self.assertEqual(data["releases"]["id"], 7)
        self.assertEqual(get.call_count, 4)

    def test_discover_is_explicit_and_read_only(self):
        get = Mock(return_value=[dict(id=1, full_name="other/new"), dict(id=2, full_name="other/second")])
        result = gh.discover(resolve(config(target())), get)
        self.assertEqual(result, dict(new_ids=[2], renamed=["demo"], unseen=[], gap=None))
        get.assert_called_once()

    def test_rate_limit_blocks_further_requests(self):
        get = Mock(side_effect=subprocess.CalledProcessError(1, "gh", stderr="rate limit (HTTP 403)"))
        result = inspect(resolve(config(target(), target(id="two", repo="example/two", repo_id=2))), get)
        self.assertEqual(result["gaps"]["metadata"], {"demo":"rate_limited", "two":"rate_limited"})
        get.assert_called_once()


class CommandTests(unittest.TestCase):
    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = overview.main(list(map(str, args)) + ["--format", "json"])
        return rc, out.getvalue(), err.getvalue()

    def test_private_outputs_replay_strictness_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            source, log, evidence = (Path(folder) / n for n in ("config", "log", "packet"))
            source.write_text(json.dumps(config(target())), encoding="utf-8")
            response = subprocess.CompletedProcess([], 0, json.dumps(META))
            with patch("scan.subprocess.run", return_value=response) as run:
                rc, out, err = self.invoke("scan", source, "--save-evidence", evidence,
                                           "--verbose", "--log-file", log)
                self.assertEqual(rc, 0)
                self.assertEqual(run.call_args.args[0][4:6], ["--method", "GET"])
                self.assertEqual(json.loads(out)["gaps"], {"security_status": {"demo": "incomplete"}})
                self.assertIn("github_request", log.read_text())
                self.assertNotIn("example/hidden", out + err + log.read_text() + evidence.read_text())
                self.assertEqual(self.invoke("replay", evidence, "--strict")[:2], (2, out))
                self.assertEqual(self.invoke("replay", evidence, "--at", "2099-01-01T00:00:00Z")[0], 2)
                run.assert_called_once()
                original = log.read_bytes()
                self.assertEqual(self.invoke("replay", evidence, "--log-file", log)[:2], (1, out))
                self.assertEqual(log.read_bytes(), original)
            data = read(evidence)
            data["rows"][0]["checks"]["issues"] = {"value": []}
            with self.assertRaises(ValueError):
                validate(data)

    def test_error_redaction_and_no_default_file(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "config"
            source.write_text(json.dumps(config(target())), encoding="utf-8")
            failure = subprocess.CalledProcessError(1, "gh", stderr="private-path (HTTP 404)")
            with patch("scan.subprocess.run", side_effect=failure):
                rc, out, err = self.invoke("scan", source, "--verbose")
            self.assertEqual(rc, 2)
            self.assertNotIn("private-path", out + err)
            self.assertEqual(list(Path(folder).iterdir()), [source])
            self.assertEqual(self.invoke("scan", ROOT / "examples/overview.json")[0], 1)
