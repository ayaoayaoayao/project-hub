"""Read-only GitHub collection via repository discovery, batched GraphQL and public events."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote

from project_hub.models import BranchFact, Config, RepoFact, WorkItemFact, format_utc, now_utc, parse_utc

Runner = Callable[[list[str]], tuple[int, str, str]]
EventLogger = Callable[[dict[str, Any]], None]

BATCH_SIZE = 20
MAX_DISCOVERY_PAGES = 10
FAIL_CONCLUSIONS = frozenset({"failure", "timed_out", "action_required", "startup_failure"})
PENDING_STATUSES = frozenset({"queued", "in_progress", "waiting", "pending", "requested"})
AUTH_ERROR_HINTS = ("not logged in", "gh auth login", "http 401", "bad credentials", "authentication")
REMOTE_GAP_CODES = (
    "gh_not_installed",
    "gh_not_authenticated",
    "remote_discovery_failed",
    "discovery_truncated",
    "protected_repo_missing",
    "public_events_unavailable",
    "public_events_truncated",
    "graphql_batch_failed",
    "remote_detail_unavailable",
    "prs_truncated",
    "issues_truncated",
    "branches_truncated",
)


def run_gh(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    try:
        result = subprocess.run(
            ["gh", *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return result.returncode, result.stdout, result.stderr
    except FileNotFoundError:
        return 127, "", "gh not installed"
    except (OSError, subprocess.SubprocessError):
        return 1, "", "gh execution failed"


def _classify_gh_error(rc: int, stderr: str) -> str:
    if rc == 127:
        return "gh_not_installed"
    lower = stderr.lower()
    if any(hint in lower for hint in AUTH_ERROR_HINTS):
        return "gh_not_authenticated"
    return "remote_discovery_failed"


def check_gh_status(runner: Runner = run_gh) -> tuple[bool, str]:
    """Verify gh CLI presence and authentication without printing credentials."""
    rc, _, stderr = runner(["api", "--hostname", "github.com", "user", "--jq", ".login"])
    if rc == 0:
        return True, "authenticated"
    return False, _classify_gh_error(rc, stderr)


def _discover_repos(config: Config, runner: Runner) -> tuple[list[dict[str, Any]] | None, str | None]:
    discovered: list[dict[str, Any]] = []
    if config.owner:
        base = f"users/{quote(config.owner, safe='')}/repos?per_page=100&sort=pushed"
    else:
        base = "user/repos?per_page=100&sort=pushed&affiliation=owner"

    truncated = False
    for page in range(1, MAX_DISCOVERY_PAGES + 1):
        rc, stdout, stderr = runner([
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            f"{base}&page={page}",
        ])
        if rc != 0:
            return None, _classify_gh_error(rc, stderr)
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            return None, "remote_discovery_failed"
        if not isinstance(payload, list):
            return None, "remote_discovery_failed"
        if any(
            not isinstance(item, dict)
            or not isinstance(item.get("full_name"), str)
            or "/" not in item["full_name"]
            or type(item.get("id")) is not int
            or item["id"] <= 0
            or not isinstance(item.get("private"), bool)
            for item in payload
        ):
            return None, "remote_discovery_failed"
        discovered.extend(payload)
        if len(payload) < 100:
            break
        if page == MAX_DISCOVERY_PAGES:
            truncated = True
    return discovered, ("discovery_truncated" if truncated else None)


# Project at the gh boundary. Never pass titles, payloads or other activity to the application.
_PUBLIC_EVENTS_FILTER = (
    'if type != "array" then error("invalid event page") else '
    '{count: length, events: [.[] | select(.type == "PublicEvent") | '
    '{id: .id, repo_id: .repo.id, created_at: .created_at}]} end'
)


def collect_public_events(
    repos: list[RepoFact], *, runner: Runner = run_gh
) -> tuple[dict[int, dict[str, str]], list[str]]:
    """Recheck the bounded user feed so late events can arrive out of order."""
    if not repos:
        return {}, []
    owners = {r.full_name.split("/", 1)[0].lower() for r in repos}
    if len(owners) != 1:
        return {}, ["public_events_unavailable"]
    owner = quote(owners.pop(), safe="")
    scope = {r.repo_id for r in repos}
    publications: dict[int, dict[str, str]] = {}
    for page in range(1, 4):  # GitHub retains at most 300 events in the public timeline.
        rc, stdout, _ = runner([
            "api", "--hostname", "github.com", "--method", "GET",
            f"users/{owner}/events/public?per_page=100&page={page}", "--jq", _PUBLIC_EVENTS_FILTER,
        ])
        if rc:
            return publications, ["public_events_unavailable"]
        try:
            data = json.loads(stdout)
            count, events = data["count"], data["events"]
            if type(count) is not int or not isinstance(events, list) or not len(events) <= count <= 100:
                raise ValueError("invalid event page")
            for event in events:
                repo_id = event["repo_id"]
                if type(repo_id) is not int:
                    raise ValueError("invalid repository ID")
                if repo_id in scope:
                    stamp = format_utc(parse_utc(event["created_at"]))
                    event_id = str(event["id"])
                    if not event_id.isascii() or not event_id.isdigit() or len(event_id) > 32:
                        raise ValueError("invalid event ID")
                    publications.setdefault(repo_id, {})[event_id] = stamp
        except (ValueError, TypeError, KeyError, OverflowError):
            return publications, ["public_events_unavailable"]
        if count < 100:
            return publications, []
    return publications, ["public_events_truncated"]


def _metadata_fact(raw: dict[str, Any], mode: str, *, sync_gap: str | None = None) -> RepoFact:
    full_name = str(raw.get("full_name") or "")
    return RepoFact(
        full_name=full_name,
        repo_id=raw["id"],
        is_private=raw["private"],
        is_archived=bool(raw.get("archived", False)),
        is_fork=bool(raw.get("fork", False)),
        mode=mode,
        default_branch=raw.get("default_branch") if mode == "normal" else None,
        pushed_at=raw.get("pushed_at"),
        updated_at=raw.get("updated_at"),
        open_issues_count=int(raw.get("open_issues_count") or 0),
        url=raw.get("html_url"),
        sync_gap=sync_gap,
    )


def _build_batch_query(batch: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for idx, raw in enumerate(batch):
        full_name = str(raw["full_name"])
        owner, name = full_name.split("/", 1)
        parts.append(
            f"  r{idx}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{\n"
            "    nameWithOwner\n"
            "    isArchived\n"
            "    isFork\n"
            "    parent { nameWithOwner }\n"
            "    pushedAt\n"
            "    updatedAt\n"
            "    url\n"
            "    defaultBranchRef {\n"
            "      name\n"
            "      target { ... on Commit { oid committedDate statusCheckRollup { state } } }\n"
            "    }\n"
            '    refs(refPrefix: "refs/heads/", first: 30) {\n'
            "      totalCount\n"
            "      nodes {\n"
            "        name\n"
            "        target {\n"
            "          ... on Commit {\n"
            "            committedDate\n"
            "            associatedPullRequests(first: 5) {\n"
            "              nodes { number merged url repository { nameWithOwner } }\n"
            "            }\n"
            "          }\n"
            "        }\n"
            "      }\n"
            "    }\n"
            "    pullRequests(states: OPEN, first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {\n"
            "      totalCount\n"
            "      nodes {\n"
            "        number\n"
            "        title\n"
            "        url\n"
            "        isDraft\n"
            "        createdAt\n"
            "        updatedAt\n"
            "        mergeable\n"
            "        reviewDecision\n"
            "        headRefName\n"
            "        author { login }\n"
            "        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }\n"
            "      }\n"
            "    }\n"
            "    issues(states: OPEN, first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {\n"
            "      totalCount\n"
            "      nodes { number title url createdAt updatedAt }\n"
            "    }\n"
            "    latestRelease { tagName publishedAt }\n"
            "  }"
        )
    return "query {\n" + "\n".join(parts) + "\n}"


def _fallback_actions_ci(full_name: str, branch: str, head_sha: str, runner: Runner) -> str | None:
    endpoint = (
        f"repos/{full_name}/actions/runs"
        f"?branch={quote(branch, safe='')}&head_sha={quote(head_sha, safe='')}&per_page=20"
    )
    rc, stdout, _ = runner(["api", "--hostname", "github.com", "--method", "GET", endpoint])
    if rc != 0:
        return None
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    if not isinstance(runs, list) or not runs:
        return None

    latest_by_workflow: dict[Any, dict[str, Any]] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        wf_id = run.get("workflow_id") or run.get("name") or run.get("id")
        if wf_id not in latest_by_workflow:
            latest_by_workflow[wf_id] = run

    states: list[str] = []
    for run in latest_by_workflow.values():
        status = str(run.get("status") or "").lower()
        conclusion = str(run.get("conclusion") or "").lower()
        if status in PENDING_STATUSES:
            states.append("PENDING")
        elif status == "completed":
            if conclusion in FAIL_CONCLUSIONS:
                states.append("FAILURE")
            elif conclusion == "success":
                states.append("SUCCESS")
    if "FAILURE" in states:
        return "FAILURE"
    if "PENDING" in states:
        return "PENDING"
    if "SUCCESS" in states:
        return "SUCCESS"
    return None


def _extract_ci_state(node: dict[str, Any] | None) -> str | None:
    if not isinstance(node, dict):
        return None
    rollup = node.get("statusCheckRollup")
    if isinstance(rollup, dict) and isinstance(rollup.get("state"), str):
        return rollup["state"].upper()
    return None


def _parse_pr_item(full_name: str, pr: dict[str, Any]) -> WorkItemFact:
    number = int(pr["number"])
    connection = pr.get("commits")
    commits = connection.get("nodes") if isinstance(connection, dict) else None
    latest = commits[0] if isinstance(commits, list) and commits else None
    commit_node = latest.get("commit") if isinstance(latest, dict) else None
    author_node = pr.get("author")
    author = author_node.get("login") if isinstance(author_node, dict) else None
    return WorkItemFact(
        item_key=f"{full_name}#pr:{number}",
        repo=full_name,
        kind="pr",
        number=number,
        title=pr.get("title"),
        url=pr.get("url"),
        state="open",
        is_draft=bool(pr.get("isDraft", False)),
        author=author,
        mergeable=pr.get("mergeable"),
        ci_state=_extract_ci_state(commit_node),
        head_ref=pr.get("headRefName"),
        created_at=pr.get("createdAt"),
        updated_at=pr.get("updatedAt"),
    )


def _parse_issue_item(full_name: str, issue: dict[str, Any]) -> WorkItemFact:
    number = int(issue["number"])
    return WorkItemFact(
        item_key=f"{full_name}#issue:{number}",
        repo=full_name,
        kind="issue",
        number=number,
        title=issue.get("title"),
        url=issue.get("url"),
        state="open",
        created_at=issue.get("createdAt"),
        updated_at=issue.get("updatedAt"),
    )


def _extract_merged_pr(ref_target: dict[str, Any] | None, trusted_repos: frozenset[str]) -> tuple[int | None, str | None]:
    if not isinstance(ref_target, dict):
        return None, None
    assoc = ref_target.get("associatedPullRequests")
    nodes = assoc.get("nodes") if isinstance(assoc, dict) else None
    if not isinstance(nodes, list):
        return None, None
    for pr in nodes:
        if not isinstance(pr, dict) or pr.get("merged") is not True:
            continue
        number = pr.get("number")
        url = pr.get("url")
        repo_node = pr.get("repository")
        repo_name = repo_node.get("nameWithOwner") if isinstance(repo_node, dict) else None
        if (
            type(number) is int
            and isinstance(url, str)
            and isinstance(repo_name, str)
            and repo_name.lower() in trusted_repos
        ):
            return number, url
    return None, None


def _build_normal_fact(
    raw: dict[str, Any],
    node: dict[str, Any],
    *,
    needs_ci_fallback: bool,
    incomplete: bool,
    runner: Runner,
) -> RepoFact:
    full_name = str(node.get("nameWithOwner") or raw.get("full_name") or "")
    is_fork = bool(node.get("isFork", raw.get("fork", False)))
    trusted = {full_name.lower()}
    parent_node = node.get("parent") if is_fork and isinstance(node.get("parent"), dict) else None
    parent_name = parent_node.get("nameWithOwner") if parent_node else None
    if isinstance(parent_name, str) and parent_name.strip():
        trusted.add(parent_name.lower())
    trusted_repos = frozenset(trusted)

    default_ref = node.get("defaultBranchRef") if isinstance(node.get("defaultBranchRef"), dict) else None
    default_branch = default_ref.get("name") if default_ref else raw.get("default_branch")
    target = default_ref.get("target") if default_ref and isinstance(default_ref.get("target"), dict) else None
    head_sha = target.get("oid") if target else None
    ci_state = _extract_ci_state(target)
    if ci_state is None and needs_ci_fallback and default_branch and head_sha:
        ci_state = _fallback_actions_ci(full_name, default_branch, head_sha, runner)

    refs_conn = node.get("refs") if isinstance(node.get("refs"), dict) else {}
    ref_nodes = refs_conn.get("nodes") if isinstance(refs_conn.get("nodes"), list) else []
    extra_branches: list[BranchFact] = []
    for ref in ref_nodes:
        if not isinstance(ref, dict):
            continue
        name = ref.get("name")
        if not isinstance(name, str) or name == default_branch:
            continue
        ref_target = ref.get("target") if isinstance(ref.get("target"), dict) else None
        merged_num, merged_url = _extract_merged_pr(ref_target, trusted_repos)
        extra_branches.append(
            BranchFact(
                name=name,
                committed_at=ref_target.get("committedDate") if ref_target else None,
                merged_pr_number=merged_num,
                merged_pr_url=merged_url,
            )
        )
    extra_branches.sort(key=lambda b: b.committed_at or "")

    prs_conn = node.get("pullRequests") if isinstance(node.get("pullRequests"), dict) else {}
    pr_nodes = prs_conn.get("nodes") if isinstance(prs_conn.get("nodes"), list) else []
    issues_conn = node.get("issues") if isinstance(node.get("issues"), dict) else {}
    issue_nodes = issues_conn.get("nodes") if isinstance(issues_conn.get("nodes"), list) else []

    work_items = [
        _parse_pr_item(full_name, pr) for pr in pr_nodes if isinstance(pr, dict) and isinstance(pr.get("number"), int)
    ] + [
        _parse_issue_item(full_name, iss)
        for iss in issue_nodes
        if isinstance(iss, dict) and isinstance(iss.get("number"), int)
    ]

    latest_rel = node.get("latestRelease") if isinstance(node.get("latestRelease"), dict) else None
    release_tag = latest_rel.get("tagName") if latest_rel else None
    open_issues_count = issues_conn.get("totalCount")
    if type(open_issues_count) is not int:
        open_issues_count = len(issue_nodes)

    # Null/error connections are unknown, never an empty set of PRs or issues.
    sync_gap: str | None = None
    if incomplete or (needs_ci_fallback and ci_state is None):
        sync_gap = "remote_detail_unavailable"
    for connection, nodes, key, expected_type, gap in (
        (prs_conn, pr_nodes, "number", int, "prs_truncated"),
        (issues_conn, issue_nodes, "number", int, "issues_truncated"),
        (refs_conn, ref_nodes, "name", str, "branches_truncated"),
    ):
        total = connection.get("totalCount")
        if (
            type(total) is not int or total < len(nodes)
            or not isinstance(connection.get("nodes"), list)
            or any(not isinstance(item, dict) or type(item.get(key)) is not expected_type for item in nodes)
        ):
            sync_gap = "remote_detail_unavailable"
            break
        if total > len(nodes) and not sync_gap:
            sync_gap = gap

    return RepoFact(
        full_name=full_name,
        repo_id=raw["id"],
        is_private=raw["private"],
        is_archived=bool(node.get("isArchived", raw.get("archived", False))),
        is_fork=bool(node.get("isFork", raw.get("fork", False))),
        mode="normal",
        default_branch=default_branch,
        head_sha=head_sha,
        ci_state=ci_state,
        pushed_at=node.get("pushedAt") or raw.get("pushed_at"),
        updated_at=node.get("updatedAt") or raw.get("updated_at"),
        open_issues_count=open_issues_count,
        extra_branches=tuple(extra_branches),
        latest_release=release_tag,
        url=node.get("url") or raw.get("html_url"),
        sync_gap=sync_gap,
        work_items=tuple(work_items),
    )


def _fetch_batch(
    batch: list[dict[str, Any]],
    runner: Runner,
    *,
    batch_index: int = 1,
    log: EventLogger | None = None,
) -> tuple[list[RepoFact], list[str]]:
    query = _build_batch_query(batch)
    rc, stdout, _ = runner(["api", "graphql", "-f", f"query={query}"])
    try:
        body = json.loads(stdout)
    except json.JSONDecodeError:
        if log:
            log({"event": "remote_graphql", "batch": batch_index, "size": len(batch), "error": "graphql_batch_failed"})
        facts = [_metadata_fact(raw, "normal", sync_gap="remote_detail_unavailable") for raw in batch]
        return facts, ["graphql_batch_failed"]

    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        if log:
            log({"event": "remote_graphql", "batch": batch_index, "size": len(batch), "error": "graphql_batch_failed"})
        facts = [_metadata_fact(raw, "normal", sync_gap="remote_detail_unavailable") for raw in batch]
        return facts, ["graphql_batch_failed"]

    forbidden_ci_aliases: set[str] = set()
    incomplete: set[str] = set()
    error_types: dict[str, int] = {}
    errors = body.get("errors") if isinstance(body.get("errors"), list) else []
    batch_incomplete = bool(rc and not errors)
    for err in errors:
        if not isinstance(err, dict):
            batch_incomplete = True
            continue
        err_type = str(err.get("type") or "UNKNOWN")
        error_types[err_type] = error_types.get(err_type, 0) + 1
        path = err.get("path")
        if not isinstance(path, list) or not path or not isinstance(path[0], str) or path[0] not in data:
            batch_incomplete = True
        elif err_type == "FORBIDDEN" and path[1:] == ["defaultBranchRef", "target", "statusCheckRollup"]:
            forbidden_ci_aliases.add(path[0])
        else:
            incomplete.add(path[0])

    if log:
        event: dict[str, Any] = {
            "event": "remote_graphql",
            "batch": batch_index,
            "size": len(batch),
            "ci_fallback": len(forbidden_ci_aliases),
        }
        if error_types:
            event["graphql_errors"] = dict(sorted(error_types.items()))
        log(event)

    facts: list[RepoFact] = []
    for idx, raw in enumerate(batch):
        alias = f"r{idx}"
        node = data.get(alias)
        if not isinstance(node, dict) or str(node.get("nameWithOwner")).lower() != raw["full_name"].lower():
            facts.append(_metadata_fact(raw, "normal", sync_gap="remote_detail_unavailable"))
            continue
        facts.append(
            _build_normal_fact(
                raw,
                node,
                needs_ci_fallback=alias in forbidden_ci_aliases,
                incomplete=batch_incomplete or alias in incomplete,
                runner=runner,
            )
        )
    return facts, []


def collect_remote(
    config: Config,
    runner: Runner = run_gh,
    *,
    log: EventLogger | None = None,
    restricted_ids: frozenset[int] = frozenset(),
    now: datetime | None = None,
) -> tuple[list[RepoFact], list[str]]:
    """Collect GitHub repository facts using discovery REST + batched GraphQL.

    Restricted, muted, and archived repositories are structurally excluded from
    GraphQL detail queries so only metadata from discovery is retained.
    """
    current_now = now or now_utc()
    discovered, discovery_gap = _discover_repos(config, runner)
    if discovered is None:
        code = discovery_gap or "remote_discovery_failed"
        if log:
            log({"event": "remote_discovery", "ok": False, "code": code})
        return [], [code]

    facts: list[RepoFact] = []
    normal_targets: list[dict[str, Any]] = []
    counts = {"normal": 0, "restricted": 0, "muted": 0, "archived": 0}
    for raw in discovered:
        full_name = raw.get("full_name")
        if not isinstance(full_name, str) or "/" not in full_name:
            continue
        if bool(raw.get("archived", False)):
            if config.include_archived:
                facts.append(_metadata_fact(raw, "archived"))
                counts["archived"] += 1
            continue
        if raw["id"] in restricted_ids or config.matches(config.restricted_repos, full_name):
            facts.append(_metadata_fact(raw, "restricted"))
            counts["restricted"] += 1
            continue
        if config.matches(config.muted_repos, full_name) or config.is_temporarily_muted(full_name, current_now):
            facts.append(_metadata_fact(raw, "muted"))
            counts["muted"] += 1
            continue
        normal_targets.append(raw)
        counts["normal"] += 1

    if log:
        event = {"event": "remote_discovery", "ok": True, "total": len(discovered), **counts}
        if discovery_gap:
            event["gap"] = discovery_gap
        log(event)

    gaps: list[str] = [discovery_gap] if discovery_gap else []
    for batch_num, start in enumerate(range(0, len(normal_targets), BATCH_SIZE), start=1):
        batch = normal_targets[start : start + BATCH_SIZE]
        batch_facts, batch_gaps = _fetch_batch(batch, runner, batch_index=batch_num, log=log)
        facts.extend(batch_facts)
        gaps.extend(batch_gaps)

    facts.sort(key=lambda r: r.full_name.lower())
    return facts, gaps
