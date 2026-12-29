"""Offline unit tests for project_hub.remote_github."""

from __future__ import annotations

import json
import unittest

from project_hub.models import Config, parse_utc
from project_hub.remote_github import BATCH_SIZE, MAX_DISCOVERY_PAGES, collect_remote


def _raw_repo(name: str, repo_id: int, *, private: bool = False, archived: bool = False, open_issues: int = 0) -> dict:
    return {
        "id": repo_id,
        "full_name": name,
        "private": private,
        "archived": archived,
        "fork": False,
        "default_branch": "main",
        "pushed_at": "2026-12-26T00:00:00Z",
        "updated_at": "2026-12-26T00:00:00Z",
        "open_issues_count": open_issues,
        "html_url": f"https://github.com/{name}",
    }


def _graphql_node(name: str, *, private: bool = False, ci_state: str | None = "SUCCESS", prs: list | None = None) -> dict:
    return {
        "nameWithOwner": name,
        "isPrivate": private,
        "isArchived": False,
        "isFork": False,
        "pushedAt": "2026-12-26T00:00:00Z",
        "updatedAt": "2026-12-26T00:00:00Z",
        "url": f"https://github.com/{name}",
        "defaultBranchRef": {
            "name": "main",
            "target": {
                "oid": "abcdef1234567890",
                "committedDate": "2026-12-26T00:00:00Z",
                "statusCheckRollup": {"state": ci_state} if ci_state else None,
            },
        },
        "refs": {
            "totalCount": 2,
            "nodes": [
                {"name": "main", "target": {"committedDate": "2026-12-26T00:00:00Z"}},
                {"name": "feat/old", "target": {"committedDate": "2026-12-10T00:00:00Z"}},
            ],
        },
        "pullRequests": {"totalCount": len(prs or []), "nodes": prs or []},
        "issues": {"totalCount": 0, "nodes": []},
        "latestRelease": {"tagName": "v1.0.0", "publishedAt": "2026-12-20T00:00:00Z"},
    }


class TestRemoteGitHub(unittest.TestCase):
    def test_two_request_happy_path_and_restricted_isolation(self) -> None:
        calls: list[list[str]] = []

        def runner(args: list[str]) -> tuple[int, str, str]:
            calls.append(args)
            if args[1] == "--hostname":
                return 0, json.dumps([
                    _raw_repo("example/app", 1, private=False),
                    _raw_repo("example/secret-vault", 2, private=True, open_issues=1),
                    _raw_repo("example/old-archive", 3, archived=True),
                    _raw_repo("example/muted-sandbox", 4, private=True),
                ]), ""
            query = args[3]
            self.assertNotIn("secret-vault", query)
            self.assertNotIn("old-archive", query)
            self.assertNotIn("muted-sandbox", query)
            pr = {
                "number": 7,
                "title": "Add docs",
                "url": "https://github.com/example/app/pull/7",
                "isDraft": False,
                "createdAt": "2026-12-25T00:00:00Z",
                "updatedAt": "2026-12-25T00:00:00Z",
                "mergeable": "MERGEABLE",
                "headRefName": "feat/docs",
                "author": {"login": "alice"},
                "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]},
            }
            return 0, json.dumps({"data": {"r0": _graphql_node("example/app", prs=[pr])}}), ""

        cfg = Config(
            restricted_repos=frozenset({"example/secret-vault"}),
            muted_repos=frozenset({"example/muted-sandbox"}),
        )
        facts, gaps = collect_remote(cfg, runner=runner)
        self.assertEqual(gaps, [])
        self.assertEqual(len(calls), 2)
        by_name = {f.full_name: f for f in facts}
        self.assertEqual(by_name["example/secret-vault"].mode, "restricted")
        self.assertEqual(by_name["example/secret-vault"].work_items, ())
        self.assertEqual(by_name["example/app"].work_items[0].head_ref, "feat/docs")

    def test_partial_graphql_forbidden_triggers_targeted_actions_fallback(self) -> None:
        calls: list[list[str]] = []

        def runner(args: list[str]) -> tuple[int, str, str]:
            calls.append(args)
            if args[1] == "--hostname" and "user/repos" in args[5]:
                return 0, json.dumps([
                    _raw_repo("example/private-app", 10, private=True),
                    _raw_repo("example/public-app", 11, private=False),
                ]), ""
            if args[1] == "graphql":
                payload = {
                    "data": {
                        "r0": _graphql_node("example/private-app", private=True, ci_state=None),
                        "r1": _graphql_node("example/public-app", private=False, ci_state="SUCCESS"),
                    },
                    "errors": [{
                        "type": "FORBIDDEN",
                        "path": ["r0", "defaultBranchRef", "target", "statusCheckRollup"],
                        "message": "Resource not accessible by integration",
                    }],
                }
                return 1, json.dumps(payload), "gh: Resource not accessible by integration"
            return 0, json.dumps({
                "workflow_runs": [{"workflow_id": 1, "status": "completed", "conclusion": "failure"}]
            }), ""

        facts, gaps = collect_remote(Config(), runner=runner)
        self.assertEqual(gaps, [])
        self.assertEqual(len(calls), 3)
        by_name = {f.full_name: f for f in facts}
        self.assertEqual(by_name["example/private-app"].ci_state, "FAILURE")
        self.assertEqual(by_name["example/public-app"].ci_state, "SUCCESS")

    def test_auth_error_null_node_and_pagination_truncation_gaps(self) -> None:
        facts, gaps = collect_remote(Config(), runner=lambda _: (1, "", "gh auth login required"))
        self.assertEqual(facts, [])
        self.assertEqual(gaps, ["gh_not_authenticated"])

        def null_runner(args: list[str]) -> tuple[int, str, str]:
            if args[1] == "--hostname":
                return 0, json.dumps([_raw_repo("example/missing", 20)]), ""
            return 1, json.dumps({"data": {"r0": None}}), ""

        facts, gaps = collect_remote(Config(), runner=null_runner)
        self.assertEqual(facts[0].sync_gap, "remote_detail_unavailable")

        node = _graphql_node("example/app")

        def partial_runner(args: list[str]) -> tuple[int, str, str]:
            if args[1] == "--hostname":
                return 0, json.dumps([_raw_repo("example/app", 1)]), ""
            return 0, json.dumps({"data": {"r0": node}}), ""

        node["refs"]["totalCount"] += 1
        self.assertEqual(collect_remote(Config(), runner=partial_runner)[0][0].sync_gap, "branches_truncated")
        node["issues"] = None
        self.assertEqual(collect_remote(Config(), runner=partial_runner)[0][0].sync_gap, "remote_detail_unavailable")

        # Full pages hitting MAX_DISCOVERY_PAGES must report discovery_truncated.
        full_page = [_raw_repo(f"example/r-{i}", i + 1, archived=True) for i in range(100)]
        pages_called = 0

        def trunc_runner(args: list[str]) -> tuple[int, str, str]:
            nonlocal pages_called
            pages_called += 1
            return 0, json.dumps(full_page), ""

        _, trunc_gaps = collect_remote(Config(), runner=trunc_runner)
        self.assertEqual(pages_called, MAX_DISCOVERY_PAGES)
        self.assertIn("discovery_truncated", trunc_gaps)

    def test_batch_chunking_over_batch_size(self) -> None:
        count = BATCH_SIZE + 2
        repos = [_raw_repo(f"example/repo-{i}", i + 1) for i in range(count)]
        graphql_calls = 0

        def runner(args: list[str]) -> tuple[int, str, str]:
            nonlocal graphql_calls
            if args[1] == "--hostname":
                return 0, json.dumps(repos), ""
            graphql_calls += 1
            start = (graphql_calls - 1) * BATCH_SIZE
            size = min(BATCH_SIZE, count - start)
            return 0, json.dumps({"data": {f"r{i}": _graphql_node(f"example/repo-{start + i}") for i in range(size)}}), ""

        facts, gaps = collect_remote(Config(), runner=runner)
        self.assertEqual(gaps, [])
        self.assertEqual(graphql_calls, 2)
        self.assertEqual(len(facts), count)

    def test_branch_associated_prs_trust_and_muted_until_ttl(self) -> None:
        # 1. Trust same-repo & fork-parent merged PRs; ignore third-party fork PRs and missing nodes.
        def pr_runner(args: list[str]) -> tuple[int, str, str]:
            if args[1] == "--hostname":
                return 0, json.dumps([
                    _raw_repo("example/forked", 1),
                    _raw_repo("example/plain", 2),
                ]), ""
            forked_node = _graphql_node("example/forked")
            forked_node["isFork"] = True
            forked_node["parent"] = {"nameWithOwner": "upstream/orig"}
            forked_node["refs"] = {
                "totalCount": 4,
                "nodes": [
                    {"name": "main", "target": {"committedDate": "2026-12-26T00:00:00Z"}},
                    {
                        "name": "feat/upstream-merged",
                        "target": {
                            "committedDate": "2026-12-10T00:00:00Z",
                            "associatedPullRequests": {
                                "nodes": [
                                    {
                                        "number": 99,
                                        "merged": True,
                                        "url": "https://github.com/evil/fork/pull/99",
                                        "repository": {"nameWithOwner": "evil/fork"},
                                    },
                                    {
                                        "number": 48,
                                        "merged": True,
                                        "url": "https://github.com/upstream/orig/pull/48",
                                        "repository": {"nameWithOwner": "upstream/orig"},
                                    },
                                ]
                            },
                        },
                    },
                    {
                        "name": "feat/untrusted-only",
                        "target": {
                            "committedDate": "2026-12-11T00:00:00Z",
                            "associatedPullRequests": {
                                "nodes": [
                                    {
                                        "number": 7,
                                        "merged": True,
                                        "url": "https://github.com/other/repo/pull/7",
                                        "repository": {"nameWithOwner": "other/repo"},
                                    }
                                ]
                            },
                        },
                    },
                    {
                        "name": "feat/self-merged",
                        "target": {
                            "committedDate": "2026-12-12T00:00:00Z",
                            "associatedPullRequests": {
                                "nodes": [
                                    {
                                        "number": 12,
                                        "merged": True,
                                        "url": "https://github.com/example/forked/pull/12",
                                        "repository": {"nameWithOwner": "example/forked"},
                                    }
                                ]
                            },
                        },
                    },
                ],
            }
            plain_node = _graphql_node("example/plain")
            return 0, json.dumps({"data": {"r0": forked_node, "r1": plain_node}}), ""

        facts, gaps = collect_remote(Config(), runner=pr_runner)
        self.assertEqual(gaps, [])
        by_name = {f.full_name: f for f in facts}
        branches = {b.name: b for b in by_name["example/forked"].extra_branches}
        self.assertEqual(branches["feat/upstream-merged"].merged_pr_number, 48)
        self.assertEqual(
            branches["feat/upstream-merged"].merged_pr_url,
            "https://github.com/upstream/orig/pull/48",
        )
        self.assertIsNone(branches["feat/untrusted-only"].merged_pr_number)
        self.assertEqual(branches["feat/self-merged"].merged_pr_number, 12)
        self.assertIsNone(by_name["example/plain"].extra_branches[0].merged_pr_number)

        # 2. muted_until skips GraphQL while active, resumes after expiry; restricted stays restricted always.
        seen_queries: list[str] = []

        def mute_runner(args: list[str]) -> tuple[int, str, str]:
            if args[1] == "--hostname":
                return 0, json.dumps([
                    _raw_repo("example/temp", 10),
                    _raw_repo("example/priv", 11, private=True),
                ]), ""
            seen_queries.append(args[3])
            return 0, json.dumps({"data": {"r0": _graphql_node("example/temp")}}), ""

        cfg = Config(
            restricted_repos=frozenset({"example/priv"}),
            muted_until={"example/temp": "2027-01-10T00:00:00Z", "example/priv": "2027-01-10T00:00:00Z"},
        )
        active_facts, _ = collect_remote(cfg, runner=mute_runner, now=parse_utc("2026-12-28T00:00:00Z"))
        self.assertEqual(seen_queries, [])
        modes_active = {f.full_name: f.mode for f in active_facts}
        self.assertEqual(modes_active, {"example/temp": "muted", "example/priv": "restricted"})

        expired_facts, _ = collect_remote(cfg, runner=mute_runner, now=parse_utc("2027-01-10T00:00:00Z"))
        self.assertEqual(len(seen_queries), 1)
        self.assertNotIn("example/priv", seen_queries[0])
        modes_expired = {f.full_name: f.mode for f in expired_facts}
        self.assertEqual(modes_expired, {"example/temp": "normal", "example/priv": "restricted"})


if __name__ == "__main__":
    unittest.main()
