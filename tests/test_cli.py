"""End-to-end offline tests for project_hub.cli."""

from __future__ import annotations

import io
import json
import plistlib
import runpy
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from project_hub.cli import main
from project_hub.models import LocalFact


def _mock_gh(args: list[str]) -> tuple[int, str, str]:
    if args[:3] == ["api", "--hostname", "github.com"] and args[3] == "user":
        return 0, "example-user\n", ""
    if args[1] == "--hostname" and "/events/public" in args[5]:
        return 0, '{"count":0,"events":[]}', ""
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
            quick = {item["kind"]: item for item in json.loads(out.getvalue())["quick"]}
            self.assertEqual(set(quick), {"public_review", "open_issue"})
            review = quick["public_review"]
            self.assertEqual(review["next_actions"], [])
            with redirect_stdout(io.StringIO()):
                rc = main(
                    ["decide", review["item_key"], "--action", "confirm-public", "--reason", "public by design",
                     "--fingerprint", review["fingerprint"], "--home", str(home)],
                    gh_runner=_mock_gh,
                    repo_root=fake_repo,
                )
            self.assertEqual(rc, 0)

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

    def test_live_and_cached_briefs_respect_scope_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            config.write_text("{}", encoding="utf-8")
            flags = ["--config", str(config), "--home", str(Path(tmp) / "state"), "--json"]

            def read(*args: str) -> dict:
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(main([*args, *flags], gh_runner=_mock_gh), 0)
                return json.loads(out.getvalue())

            dirty = LocalFact(repo="example/app", local_path="checkout", dirty_count=1)
            with patch("project_hub.cli.collect_local", return_value=[dirty]):
                self.assertEqual(read("brief", "--sync")["urgent"][0]["kind"], "local_unpushed_or_dirty")
            self.assertFalse(read("brief", "--sync", "--no-local")["urgent"])
            self.assertTrue(read("stats")["longest_open_items"])

            config.write_text('{"restricted_repos": ["APP"]}', encoding="utf-8")
            for args in [("brief",), ("brief", "--sync")]:
                with patch("project_hub.local_git.resolve_local_path") as resolve:
                    report = read(*args)
                    resolve.assert_not_called()
                self.assertEqual(report["local_checkouts"], 0)
                self.assertNotIn("Check copy", str(report))
                self.assertEqual(report["urgent"][0]["kind"], "visibility_drift")
                stats = read("stats")
                self.assertEqual(stats["longest_open_items"], [])
                self.assertEqual(stats["unpushed_locals"], [])

    def test_unavailable_pending_checkout_is_a_gap_until_rechecked_or_removed_from_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            primary, spare = root / "first", root / "second"
            cfg = root / "config.json"
            cfg.write_text(json.dumps({"local_roots": [str(primary), str(spare)]}), encoding="utf-8")
            flags = ["--config", str(cfg), "--home", str(root / "state"), "--json"]

            def brief(*args: str, expected: int = 0) -> dict:
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = main(["brief", *args, *flags], gh_runner=_mock_gh)
                self.assertEqual(rc, expected, out.getvalue())
                return json.loads(out.getvalue())

            self.assertEqual(brief("--sync")["local_checkouts"], 0)
            path = primary / "app"
            (path / ".git").mkdir(parents=True)
            dirty = LocalFact(repo="example/app", local_path=str(path), untracked_count=1)
            with patch("project_hub.local_git.inspect_repo", return_value=dirty):
                self.assertEqual(brief("--sync")["urgent"][0]["kind"], "local_unpushed_or_dirty")

            # A second clone cannot prove that work in the first one was saved.
            primary.rename(root / "offline")
            (spare / "app" / ".git").mkdir(parents=True)
            with patch("project_hub.local_git.inspect_repo") as inspect:
                for args in [("--sync",), (), ("--sync",)]:
                    report = brief(*args, expected=2)
                    self.assertEqual(report["gaps"], ["example/app (local): local_unavailable"])
                    self.assertEqual(report["urgent"], [])
                self.assertEqual(brief("--sync", "--no-local")["local_checkouts"], 0)
                inspect.assert_not_called()

            cfg.write_text(json.dumps({"local_roots": [str(spare)]}), encoding="utf-8")
            clean = LocalFact(repo="example/app", local_path=str(spare / "app"))
            with patch("project_hub.local_git.inspect_repo", return_value=clean) as inspect:
                self.assertFalse(brief("--sync")["gaps"])
                self.assertEqual(inspect.call_args.args[1], spare / "app")
            spare.rename(root / "removed")
            self.assertEqual(brief("--sync")["local_checkouts"], 0)

    def test_private_watch_follows_identity_and_confirmation_is_one_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            config.write_text('{"muted_repos": ["app", "renamed"]}', encoding="utf-8")
            flags = ["--config", str(config), "--home", str(Path(tmp) / "state"), "--json"]
            repo = {"id": 7, "full_name": "example/app", "private": False}

            def runner(args):
                self.assertIn("GET", args)
                if "/events/public" in args[5]:
                    return 0, '{"count":0,"events":[]}', ""
                return 0, json.dumps([repo] if repo else []), ""

            def run(*args, expected=0):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(main([*args, *flags], gh_runner=runner), expected, out.getvalue())
                return json.loads(out.getvalue())

            sync = ("brief", "--sync", "--no-local")
            (review,) = run(*sync)["quick"]
            self.assertEqual(review["kind"], "public_review")
            self.assertEqual(run("brief")["quick"], [review])
            run("decide", review["item_key"], "--action", "confirm-public",
                "--reason", "reviewed baseline", "--fingerprint", review["fingerprint"])
            repo["full_name"] = "example/renamed"
            self.assertTrue(run(*sync)["is_quiet"])
            repo["full_name"] = "example/app"
            repo["private"] = True
            self.assertFalse(run(*sync)["urgent"])
            repo.clear()  # A missing observation must not forget the private baseline.
            self.assertFalse(run(*sync)["urgent"])
            repo.update(id=8, full_name="example/app", private=False)
            replacement = run(*sync)  # Reused name, unrelated repository.
            self.assertFalse(replacement["urgent"])
            (pending,) = replacement["quick"]
            self.assertEqual(pending["kind"], "public_review")
            self.assertNotEqual(pending["fingerprint"], review["fingerprint"])
            repo.update(id=7, full_name="example/renamed")
            exposed = run(*sync)
            self.assertFalse(exposed["quick"])
            (alert,) = exposed["urgent"]
            self.assertEqual(alert["kind"], "visibility_drift")
            self.assertEqual(alert["item_key"], "example/renamed#visibility")
            confirm = (
                "decide", alert["item_key"], "--action", "confirm-public",
                "--reason", "intentional release", "--fingerprint", alert["fingerprint"],
            )
            run(*confirm, "--dry-run")
            self.assertEqual(run("brief")["urgent"], [alert])
            self.assertEqual(run(*sync)["urgent"], [alert])
            config.write_text('{"restricted_repos": ["renamed"]}', encoding="utf-8")
            run(*confirm, expected=1)
            config.write_text('{"muted_repos": ["renamed"]}', encoding="utf-8")
            run(*confirm)
            self.assertTrue(run(*sync)["is_quiet"])
            repo["private"] = True
            self.assertFalse(run(*sync)["urgent"])
            repo["private"] = False
            (new_alert,) = run(*sync)["urgent"]
            self.assertNotEqual(new_alert["fingerprint"], alert["fingerprint"])
            run(*confirm, expected=1)
            self.assertEqual(run("brief")["urgent"], [new_alert])

    def test_restricted_identity_survives_loss_and_rename_before_detail_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text('{"restricted_repos":["example/vault"]}', encoding="utf-8")
            flags = ["--config", str(cfg), "--home", str(Path(tmp) / "state"), "--json"]
            repos = [{"id": 9, "full_name": "example/vault", "private": True}]

            def runner(args):
                self.assertIn("GET", args)  # No GraphQL details, even after rename.
                if "/events/public" in args[5]:
                    return 0, '{"count":0,"events":[]}', ""
                return 0, json.dumps(repos), ""

            def run(*args, expected=0):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(main([*args, *flags], gh_runner=runner), expected, out.getvalue())
                return json.loads(out.getvalue())

            self.assertTrue(run("brief", "--sync")["is_quiet"])
            repos.clear()
            missing = run("brief", "--sync", expected=2)
            self.assertEqual(missing["gaps"], ["example/vault: protected_repo_missing"])
            self.assertEqual(run("brief", expected=2)["gaps"], missing["gaps"])
            repos.append({"id": 9, "full_name": "example/renamed", "private": False})
            with patch("project_hub.local_git.resolve_local_path") as resolve:
                (alert,) = run("brief", "--sync")["urgent"]
                resolve.assert_not_called()
            self.assertEqual(alert["kind"], "visibility_drift")
            run("decide", alert["item_key"], "--action", "confirm-public", "--reason", "test",
                "--fingerprint", alert["fingerprint"], expected=1)
            self.assertEqual(run("brief")["urgent"], [alert])

    def test_public_event_backfill_is_scoped_replay_safe_and_independent_of_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            config.write_text('{"restricted_repos":["vault"]}', encoding="utf-8")
            flags = ["--config", str(config), "--home", str(Path(tmp) / "state"), "--json"]
            repo = {"id": 42, "full_name": "example/vault", "private": True}
            event = {"id": "231", "repo_id": 42, "created_at": "2025-05-02T01:00:00Z"}
            fail = False

            def runner(args):
                self.assertEqual(args[:5], ["api", "--hostname", "github.com", "--method", "GET"])
                if args[5].startswith("user/repos?"):
                    return 0, json.dumps([repo]), ""
                self.assertTrue(args[5].startswith("users/example/events/public?per_page=100&page="))
                self.assertIn("PublicEvent", args[args.index("--jq") + 1])
                if fail:
                    return 1, "", "untrusted error"
                if args[5].endswith("page=1"):
                    return 0, json.dumps({"count": 100, "events": [dict(event, repo_id=99)]}), ""
                self.assertTrue(args[5].endswith("page=2"))
                return 0, json.dumps({"count": 2, "events": [event, event]}), ""

            def run(*args, expected=0):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(main([*args, *flags], gh_runner=runner), expected, out.getvalue())
                return json.loads(out.getvalue())

            sync = ("brief", "--sync", "--no-local")
            (alert,) = run(*sync)["urgent"]
            self.assertEqual(alert["kind"], "past_exposure")
            self.assertIn(event["created_at"], alert["evidence"])
            self.assertEqual(run("brief")["urgent"], [alert])
            run("mute", "example/vault")
            self.assertEqual(run(*sync)["urgent"], [alert])
            run("decide", alert["item_key"], "--action", "ack", "--fingerprint", alert["fingerprint"],
                "--reason", "reviewed security log")
            self.assertTrue(run(*sync)["is_quiet"])
            event.update(id="232", created_at="2025-05-03T01:00:00Z")
            (fresh,) = run(*sync)["urgent"]
            self.assertNotEqual(fresh["fingerprint"], alert["fingerprint"])
            fail = True
            repo["private"] = False
            report = run(*sync, expected=2)
            self.assertEqual(report["gaps"], ["public_events_unavailable"])
            self.assertEqual([a["kind"] for a in report["urgent"]], ["visibility_drift"])
            self.assertNotIn("untrusted error", str(report))

            # Only the exact events seen at confirmation have been reviewed.
            config.write_text('{"muted_repos":["vault"]}', encoding="utf-8")
            fail = False
            (drift,) = run(*sync)["urgent"]
            run("decide", drift["item_key"], "--action", "confirm-public",
                "--reason", "intentional release", "--fingerprint", drift["fingerprint"])
            self.assertTrue(run(*sync)["is_quiet"])
            event.update(id="233", created_at="2025-05-01T01:00:00Z")
            (late,) = run(*sync)["urgent"]
            self.assertNotEqual(late["fingerprint"], drift["fingerprint"])
            self.assertEqual(late["kind"], "visibility_drift")
            repo["private"] = True
            self.assertEqual(run(*sync)["urgent"][0]["kind"], "past_exposure")

    def test_review_only_relaxes_history_gaps_for_live_findings(self) -> None:
        script = Path(__file__).resolve().parents[1] / "skills/project-hub-brief/check_in.py"
        check_in = runpy.run_path(str(script))["check_in"]
        item = {"item_key": "example/app#visibility", "fingerprint": "one", "kind": "visibility_drift"}
        report = {"source": "live", "gaps": ["public_events_truncated"], "urgent": [item], "quick": []}
        for kind, expected in [("visibility_drift", "current"), ("past_exposure", "incomplete")]:
            item["kind"] = kind
            initial, state = check_in(report, {"pending": {}, "coverage": []}, None)
            ref = initial["items"][0]["ref"]
            result, unchanged = check_in(report, state, ref)
            self.assertEqual(result["review"], expected)
            self.assertEqual(result["gaps"], report["gaps"])
            self.assertEqual(unchanged, state)
            blocked = {**report, "gaps": ["example/app: protected_repo_missing"]}
            self.assertEqual(check_in(blocked, state, ref)[0]["review"], "incomplete")

    def test_mac_timer_metadata_excludes_credentials(self) -> None:
        script = Path(__file__).resolve().parents[1] / "skills/project-hub-brief/mac_timer.py"
        timer = runpy.run_path(str(script))
        with patch.dict("os.environ", {"GH_TOKEN": "mock-only"}, clear=True), patch(
            "shutil.which", side_effect=lambda exe: f"/bin/{exe}"
        ):
            spec = plistlib.loads(plistlib.dumps(timer["specification"]()))
        self.assertNotIn("mock-only", str(spec))
        self.assertEqual(spec["StartInterval"], 3600)
        self.assertEqual(spec["ProgramArguments"][-2:], [str(script), "run"])

    def test_mac_timer_reports_urgent_work_and_gaps_in_one_private_notification(self) -> None:
        script = Path(__file__).resolve().parents[1] / "skills/project-hub-brief/mac_timer.py"
        timer = runpy.run_path(str(script))
        with patch("subprocess.run") as run:
            run.return_value.returncode = 2
            run.return_value.stdout = json.dumps({
                "notify": True, "gaps": ["public_events_truncated"],
                "items": [{"level": "urgent", "item_key": "example/app#visibility"}],
            })
            self.assertEqual(timer["run_once"](), 2)
            self.assertEqual(run.call_count, 2)  # one check-in, one notification
            message = run.call_args.args[0][-1]
            self.assertIn("紧急", message)
            self.assertIn("覆盖不完整", message)
            self.assertNotIn("example/app", message)

    def test_agent_native_schema_jsonl_telemetry_dry_run_and_structured_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_repo = root / "repo"
            fake_repo.mkdir()
            home = root / "home"
            cfg_path = root / "config.json"

            # 1. Runtime schema introspection (full + single command + unknown command error).
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["schema"], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            schema = json.loads(out.getvalue())
            self.assertTrue(schema["read_only_github"])
            self.assertIn("brief", schema["commands"])
            self.assertEqual(set(schema["storage"]["tables"]), {"runs", "repos", "work_items", "local_state", "decisions"})

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["schema", "--command", "snooze"], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            self.assertTrue(json.loads(out.getvalue())["supports_dry_run"])

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["schema", "--command", "bogus"], gh_runner=_mock_gh, repo_root=fake_repo), 1)
            self.assertEqual(json.loads(out.getvalue())["error"]["code"], "unknown_command")

            # 2. --dry-run validates with zero filesystem writes.
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(
                    main(["init", "--output", str(cfg_path), "--dry-run", "--json"], gh_runner=_mock_gh, repo_root=fake_repo),
                    0,
                )
            self.assertTrue(json.loads(out.getvalue())["dry_run"])
            self.assertFalse(cfg_path.exists())

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(
                    main(["mute", "example/app", "--dry-run", "--home", str(home), "--json"], gh_runner=_mock_gh, repo_root=fake_repo),
                    0,
                )
            self.assertTrue(json.loads(out.getvalue())["dry_run"])
            self.assertFalse(home.exists())

            # 3. Structured JSON errors on bad flags and bad target keys.
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["brief", "--bogus-flag", "--json"], gh_runner=_mock_gh, repo_root=fake_repo), 1)
            err = json.loads(out.getvalue())
            self.assertFalse(err["ok"])
            self.assertEqual(err["error"]["code"], "invalid_arguments")

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(
                    main(["mute", "example/app?bad=1", "--home", str(home), "--json"], gh_runner=_mock_gh, repo_root=fake_repo),
                    1,
                )
            self.assertEqual(json.loads(out.getvalue())["error"]["code"], "invalid_target")

            # 4. --verbose emits compact JSONL to stderr without polluting stdout JSON, and brief exposes next_actions.
            out, err_buf = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err_buf):
                rc = main(
                    ["brief", "--sync", "--no-local", "--home", str(home), "--json", "-v"],
                    gh_runner=_mock_gh,
                    repo_root=fake_repo,
                )
            self.assertEqual(rc, 0)
            brief_payload = json.loads(out.getvalue())
            issue = next(item for item in brief_payload["quick"] if item["kind"] == "open_issue")
            self.assertTrue(issue["next_actions"])
            events = [json.loads(line) for line in err_buf.getvalue().splitlines() if line.strip()]
            self.assertGreaterEqual(len(events), 4)
            self.assertTrue(all("ts" in ev and "event" in ev for ev in events))
            self.assertNotIn("example/app", err_buf.getvalue())

    def test_brief_level_filter_and_schema_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_repo = root / "repo"
            fake_repo.mkdir()
            home = root / "home"
            cfg_path = root / "config.json"

            # 1. Schema exposes muted_until and --level filter without ID-baseline keys.
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["schema"], gh_runner=_mock_gh, repo_root=fake_repo), 0)
            schema = json.loads(out.getvalue())
            self.assertNotIn("export-baseline", schema["commands"])
            self.assertIn("muted_until", schema["config"]["allowed_keys"])
            for removed in ("protected_repo_ids", "confirmed_public", "baseline_path"):
                self.assertNotIn(removed, schema["config"]["allowed_keys"])
            self.assertEqual(schema["triage"]["brief_level_filters"], ["all", "urgent", "quick"])

            # 2. --level all returns quick items; --level urgent reports quiet with deferred count.
            cfg_path.write_text(json.dumps({"home": str(home)}), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(
                    main(
                        ["brief", "--sync", "--no-local", "--config", str(cfg_path), "--json"],
                        gh_runner=_mock_gh,
                        repo_root=fake_repo,
                    ),
                    0,
                )
            all_brief = json.loads(out.getvalue())
            self.assertEqual(all_brief["level"], "all")
            self.assertEqual({i["kind"] for i in all_brief["quick"]}, {"public_review", "open_issue"})

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(
                    main(
                        ["brief", "--no-local", "--level", "urgent", "--config", str(cfg_path), "--json"],
                        gh_runner=_mock_gh,
                        repo_root=fake_repo,
                    ),
                    0,
                )
            urgent_brief = json.loads(out.getvalue())
            self.assertEqual(urgent_brief["level"], "urgent")
            self.assertTrue(urgent_brief["is_quiet"])
            self.assertEqual(urgent_brief["deferred_quick_count"], 2)


if __name__ == "__main__":
    unittest.main()
