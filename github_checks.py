"""Read-only GitHub observations for the overview."""
import re
import subprocess
from datetime import datetime
from time import monotonic
from urllib.parse import quote, urlencode

from local_inspect import LocalGap, local_status
from scan import get, now

SHA = re.compile(r"[0-9a-f]{40}")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
HTTP_STATUS = re.compile(r"\(HTTP ([1-5][0-9]{2})\)(?:\s|$)")
META_FIELDS = {
    "activity": "pushed_at",
    "description": "description",
    "license": "spdx_id:.license.spdx_id",
    "issues": "has_issues",
    "security_status": "security_and_analysis:{secret_scanning:.security_and_analysis.secret_scanning.status,"
    "push_protection:.security_and_analysis.secret_scanning_push_protection.status}",
}
HEAD_CHECKS = {"ci", "paired_revision", "upstream_sync"}
BRANCH_FIELDS = "{name,protected,sha:.commit.sha}"
PULL_FIELDS = 'if type == "array" then map([.number,.base.repo.id,.state,.draft]) else null end'
ISSUE_FIELDS = 'if type == "array" then map([.number,.state,has("pull_request")]) else null end'
WORKFLOW_FIELDS = '.workflows | if type == "array" then map({id,path,state}) else null end'
RUN_FIELDS = ('.workflow_runs | if type == "array" then map({workflow_id,head_sha,head_branch,status,conclusion}) '
              'else null end')
PERSONAL_PULL_FIELDS = 'if type == "array" then map([.number,.base.repo.id,.state,.draft,.title]) else null end'
PERSONAL_ISSUE_FIELDS = ('if type == "array" then map([.number,.state,has("pull_request"),'
                         '(if has("pull_request") then null else .title end)]) else null end')
PERSONAL_WORKFLOW_FIELDS = '.workflows | if type == "array" then map({id,path,state,name}) else null end'
PERSONAL_RUN_FIELDS = ('.workflow_runs | if type == "array" then '
                       'map({workflow_id,head_sha,head_branch,status,conclusion,id}) else null end')
BATCH_RUN_FIELDS = ('{total_count,workflow_runs:(.workflow_runs | if type == "array" then '
                    'map(if type == "object" and has("conclusion") then '
                    '{workflow_id,head_sha,head_branch,status,conclusion,id} else null end) else null end)}')
RELEASE_FIELDS = 'if type == "array" then map([.id,.draft,.prerelease,.published_at]) else null end'
COMPARE_FIELDS = "{status,ahead_by,behind_by,base_sha:.base_commit.sha}"
DISCOVERY_FIELDS = 'if type == "array" then map({id,full_name}) else null end'
API_CODES = {"ok": "API000", "timeout": "API001", "rate_limited": "API002", "denied": "AUTH002",
             "unauthenticated": "AUTH001"}


class Gap(Exception):
    """An observation could not be completed."""


def require(condition, reason="invalid_response"):
    if not condition:
        raise Gap(reason)


def positive(value):
    return type(value) is int and value > 0


def valid_sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def utc_stamp(value):
    require(isinstance(value, str) and UTC.fullmatch(value))
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Gap("invalid_response") from None
    return value


def api_gap(error):
    if isinstance(error, subprocess.TimeoutExpired):
        return "timeout"
    if isinstance(error, subprocess.CalledProcessError):
        message = error.stderr
        if isinstance(message, bytes):
            message = message.decode(errors="replace")
        if isinstance(message, str):
            match = HTTP_STATUS.search(message)
            status = match[1] if match else None
            if status == "429" or status == "403" and "rate limit" in message.lower():
                return "rate_limited"
            if status == "401":
                return "unauthenticated"
            if status == "403":
                return "denied"
            if status == "404":
                return "unavailable"
            if status == "409" and "repository is empty" in message.lower():
                return "empty_repository"
    if isinstance(error, ValueError):
        return "invalid_response"
    return "request_failed"


class Reader:
    def __init__(self, request, log=None):
        self.request = request
        self.log = log
        self.limited = False
        self.detail_targets = set()

    def get(self, endpoint, fields, alias=None, page=None):
        if self.limited:
            raise Gap("rate_limited")
        start = monotonic()
        code = "ok"
        try:
            data = self.request(endpoint, fields)
            if alias and endpoint.startswith("repos/") and endpoint.count("/") > 2:
                self.detail_targets.add(alias)
            return data
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            code = api_gap(error)
            self.limited = code == "rate_limited"
            raise Gap(code) from None
        finally:
            if self.log is not None:
                details = {"code": API_CODES.get(code, "API003"),
                           "duration_ms": round((monotonic() - start) * 1000)}
                if alias is not None:
                    details["alias"] = alias
                if page is not None:
                    details["page"] = page
                self.log("DEBUG" if code == "ok" else "WARNING", "github_request", **details)

    def pages(self, endpoint, fields, key, alias=None):
        seen = set()
        separator = "&" if "?" in endpoint else "?"
        for page in range(1, 101):
            rows = self.get(f"{endpoint}{separator}per_page=100&page={page}", fields, alias, page)
            require(isinstance(rows, list) and len(rows) <= 100)
            for row in rows:
                ident = key(row)
                require(ident not in seen, "incomplete")
                seen.add(ident)
                yield row
            if len(rows) < 100:
                return
        raise Gap("incomplete")


def row_number(row, width):
    require(isinstance(row, list) and len(row) == width and positive(row[0]))
    return row[0]


def object_id(row):
    require(isinstance(row, dict) and positive(row.get("id")))
    return row["id"]


def path_for(item):
    return "repos/" + item["repo"]


def verify_identity(meta, item):
    ident = object_id(meta)
    require(isinstance(meta.get("full_name"), str))
    require(ident == item["repo_id"] and meta["full_name"] == item["repo"], "identity_mismatch")


def repository_visibility(meta):
    visibility = meta.get("visibility")
    require(isinstance(visibility, str) and visibility in {"public", "private"})
    return visibility


def branch_name(meta):
    name = meta.get("default_branch")
    require(isinstance(name, str) and bool(name) and all(
        part and part not in {".", ".."} for part in name.split("/")))
    return name


def head(reader, item, meta):
    name = branch_name(meta)
    endpoint = f"{path_for(item)}/branches/{quote(name, safe='')}"
    branch = reader.get(endpoint, BRANCH_FIELDS, item["id"])
    require(isinstance(branch, dict) and branch.get("name") == name)
    require(valid_sha(branch.get("sha")))
    return name, branch["sha"], branch.get("protected")


def pull_requests(reader, item, titles=None):
    fields, width = (PULL_FIELDS, 4) if titles is None else (PERSONAL_PULL_FIELDS, 5)
    rows = reader.pages(
        path_for(item) + "/pulls?state=open&sort=created&direction=asc",
        fields, lambda row: row_number(row, width), item["id"])
    result = {"open": [], "draft": []}
    for number, repo_id, state, draft, *extra in rows:
        require(positive(repo_id) and repo_id == item["repo_id"] and state == "open"
                and type(draft) is bool)
        result["draft" if draft else "open"].append(number)
        if titles is not None and isinstance(extra[0], str):
            titles[number] = extra[0]
    return {key: sorted(values) for key, values in result.items()}


def issues(reader, item, titles=None):
    fields, width = (ISSUE_FIELDS, 3) if titles is None else (PERSONAL_ISSUE_FIELDS, 4)
    rows = reader.pages(
        path_for(item) + "/issues?state=open&sort=created&direction=asc",
        fields, lambda row: row_number(row, width), item["id"])
    result = []
    for number, state, is_pull, *extra in rows:
        require(state == "open" and type(is_pull) is bool)
        if not is_pull:
            result.append(number)
            if titles is not None and isinstance(extra[0], str):
                titles[number] = extra[0]
    return sorted(result)


def tree_entries(reader, item, ref, *, exact=False):
    fields = '{sha,truncated,tree:(.tree | if type == "array" then map({path,mode,type,sha}) else null end)}'
    tree = reader.get(f"{path_for(item)}/git/trees/{quote(ref, safe='')}", fields, item["id"])
    require(isinstance(tree, dict) and valid_sha(tree.get("sha")) and isinstance(tree.get("tree"), list)
            and type(tree.get("truncated")) is bool)
    require(not exact or tree["sha"] == ref)
    require(not tree["truncated"], "incomplete")
    entries = {}
    for node in tree["tree"]:
        require(isinstance(node, dict) and isinstance(node.get("path"), str)
                and node["path"] not in entries and valid_sha(node.get("sha")))
        require((node.get("type"), node.get("mode")) in (
            ("tree", "040000"), ("commit", "160000"), ("blob", "100644"),
            ("blob", "100755"), ("blob", "120000")))
        entries[node["path"]] = node
    return entries


class Contents:
    """One non-recursive tree. Do not count submodules or links as regular files."""
    def __init__(self, reader, item, meta):
        self.reader = reader
        self.item = item
        self.meta = meta
        self.listing = None

    def root_files(self):
        entries = tree_entries(self.reader, self.item, branch_name(self.meta))
        return {name.casefold().split(".")[0] for name, node in entries.items()
                if node["mode"] in ("100644", "100755")}

    def present(self, names):
        if self.listing is None:
            self.listing = perform(self.root_files)
        if "gap" in self.listing:
            raise Gap(self.listing["gap"])
        return bool(names & self.listing["value"])

    def readme(self):
        return self.present({"readme"})

    def license(self):
        require("spdx_id" in self.meta)
        spdx = self.meta["spdx_id"]
        require(spdx is None or isinstance(spdx, str) and bool(spdx))
        if spdx == "NOASSERTION":
            return "unrecognized"
        if spdx is not None:
            return "present"
        return "unrecognized" if self.present({"license", "licence", "copying"}) else "missing"


def releases(reader, item):
    rows = reader.pages(path_for(item) + "/releases", RELEASE_FIELDS,
                        lambda row: row_number(row, 4), item["id"])
    latest = None
    for ident, draft, prerelease, published_at in rows:
        require(type(draft) is bool and type(prerelease) is bool)
        if not draft and not prerelease:
            stable = (utc_stamp(published_at), ident)
            if latest is None or stable > latest:
                latest = stable
    if latest is None:
        return None
    return {"id": latest[1], "published_at": latest[0]}


def security(meta):
    status = meta.get("security_and_analysis")
    if status is None:
        status = {}
    require(isinstance(status, dict))
    result = {}
    for feature in ("secret_scanning", "push_protection"):
        value = status.get(feature)
        require(value is None or isinstance(value, str))
        result[feature] = value if value in {"enabled", "disabled", "unsupported"} else "unknown"
    return result


def validate_run(run, name, sha):
    require(isinstance(run, dict) and positive(run.get("workflow_id")) and run.get("head_branch") == name
            and valid_sha(run.get("head_sha")) and (sha is None or run["head_sha"] == sha))
    require(isinstance(run.get("status"), str) and "conclusion" in run
            and (run["conclusion"] is None or isinstance(run["conclusion"], str)))


def current_runs(reader, item, name, sha):
    params = {"branch": name, "head_sha": sha, "per_page": 100}
    endpoint = f"{path_for(item)}/actions/runs?{urlencode(params)}"
    page = reader.get(endpoint, BATCH_RUN_FIELDS, item["id"])
    require(isinstance(page, dict))
    rows, total = page.get("workflow_runs"), page.get("total_count")
    require(isinstance(rows, list) and len(rows) <= 100 and type(total) is int and total == len(rows))
    runs = {}
    run_ids = set()
    for run in rows:
        validate_run(run, name, sha)
        run_id = object_id(run)
        require(run_id not in run_ids, "incomplete")
        run_ids.add(run_id)
        workflow_id = run["workflow_id"]
        runs[workflow_id] = None if workflow_id in runs else run
    return runs


def latest_run(reader, item, workflow_id, name, sha=None, *, include_id=False):
    params = {"branch": name, "per_page": 1}
    if sha is not None:
        params["head_sha"] = sha
    endpoint = f"{path_for(item)}/actions/workflows/{workflow_id}/runs?{urlencode(params)}"
    rows = reader.get(endpoint, PERSONAL_RUN_FIELDS if include_id else RUN_FIELDS, item["id"])
    require(isinstance(rows, list) and len(rows) <= 1)
    if not rows:
        return None
    run = rows[0]
    validate_run(run, name, sha)
    require(run["workflow_id"] == workflow_id)
    return run


def workflow_status(reader, item, workflow, name, sha, detail=None, *, run=None):
    state = workflow.get("state")
    require(isinstance(state, str))
    if state in {"disabled_fork", "disabled_inactivity", "disabled_manually", "deleted"}:
        return "disabled"
    if state != "active":
        return "unknown"
    if run is None:
        run = latest_run(reader, item, workflow["id"], name, sha, include_id=detail is not None)
    if run is None:
        previous = latest_run(reader, item, workflow["id"], name)
        if previous is None:
            return "never"
        require(previous["head_sha"] != sha, "incomplete")
        return "stale"
    status = "unknown"
    if run["status"] in {"queued", "in_progress", "requested", "waiting", "pending"}:
        status = "pending"
    elif run["status"] == "completed":
        conclusion = run["conclusion"]
        if conclusion in {"success", "failure", "cancelled", "skipped", "timed_out", "stale"}:
            status = conclusion
        elif conclusion in {"action_required", "startup_failure"}:
            status = "failure"
    if detail is not None and status not in {"unknown", "stale"} and positive(run.get("id")):
        detail["run_id"] = run["id"]
    return status


def ci(reader, item, get_branch, details=None):
    fields = WORKFLOW_FIELDS if details is None else PERSONAL_WORKFLOW_FIELDS
    workflows = list(reader.pages(path_for(item) + "/actions/workflows", fields, object_id, item["id"]))
    use_batch = sum(workflow.get("state") == "active" for workflow in workflows) >= 3
    batch_head = None
    batched_runs = {}
    expected = {workflow["path"]: workflow["kind"] for workflow in item["expected_workflows"]}
    seen = set()
    results = []
    for workflow in workflows:
        path = workflow.get("path")
        require(isinstance(path, str) and bool(path))
        require(path not in seen, "incomplete")
        seen.add(path)
        kind = "deploy" if path.startswith("dynamic/pages/") else expected.get(path, "other")
        detail = None
        if details is not None:
            label = workflow.get("name")
            detail = {"name": label if isinstance(label, str) and label.strip() else path, "run_id": None}
        try:
            name, sha, _ = get_branch()
            if use_batch and batch_head is None and workflow.get("state") == "active":
                batch_head = name, sha
                try:
                    batched_runs = current_runs(reader, item, name, sha)
                except Gap:
                    # An unavailable or incomplete page leaves each lookup to the workflow endpoint.
                    pass
            run = batched_runs.get(workflow["id"]) if batch_head == (name, sha) else None
            result = workflow_status(reader, item, workflow, name, sha, detail, run=run)
        except Gap:
            # Preserve results for other workflows, but never claim full coverage.
            result = "unknown"
        results.append({"kind": kind, "status": result})
        if detail is not None:
            details.append({"kind": kind, "status": result, **detail})
    for path in sorted(expected.keys() - seen):
        result = {"kind": expected[path], "status": "missing"}
        results.append(result)
        if details is not None:
            details.append({**result, "name": path, "run_id": None})
    if not results:
        result = {"kind": "other", "status": "missing"}
        results.append(result)
        if details is not None:
            details.append({**result, "name": "", "run_id": None})

    def status_key(result):
        return result["kind"], result["status"]

    if details is not None:
        details.sort(key=status_key)
    return sorted(results, key=status_key)


def gitlink(reader, item, commit_sha, path):
    base = path_for(item)
    alias = item["id"]
    commit = reader.get(f"{base}/git/commits/{commit_sha}", "{sha,tree_sha:.tree.sha}", alias)
    require(isinstance(commit, dict) and commit.get("sha") == commit_sha and valid_sha(commit.get("tree_sha")))
    tree_sha = commit["tree_sha"]
    parts = path.split("/")
    for index, part in enumerate(parts):
        node = tree_entries(reader, item, tree_sha, exact=True).get(part)
        if node is None:
            return None
        if index == len(parts) - 1:
            return node["sha"] if node["mode"] == "160000" and node["type"] == "commit" else None
        if node["mode"] != "040000" or node["type"] != "tree":
            return None
        tree_sha = node["sha"]
    return None


def paired_revision(reader, item, branch, core_branch):
    pair = item["pair"]
    link = gitlink(reader, item, branch[1], pair["path"])
    if link is None:
        return "missing"
    if "pin" in pair:
        return "pinned" if link == pair["pin"] else "pin_mismatch"
    return "aligned" if link == core_branch[1] else "different"


def upstream_sync(reader, core, base_branch, fork_branch):
    """Compare exact heads after the caller validates both targets and their relationship."""
    base_sha, fork_sha = base_branch[1], fork_branch[1]
    require(valid_sha(base_sha) and valid_sha(fork_sha))
    if base_sha == fork_sha:
        return {"ahead": 0, "behind": 0}
    compare = reader.get(f"{path_for(core)}/compare/{base_sha}...{fork_sha}?per_page=1&page=2",
                         COMPARE_FIELDS, core["id"])
    require(isinstance(compare, dict) and valid_sha(compare.get("base_sha")))
    require(compare["base_sha"] == base_sha, "incomplete")
    ahead, behind = compare.get("ahead_by"), compare.get("behind_by")
    require(type(ahead) is int and ahead >= 0 and type(behind) is int and behind >= 0)
    relation = {(True, False): "ahead",
                (False, True): "behind", (True, True): "diverged"}
    require((ahead or behind) and compare.get("status") == relation[bool(ahead), bool(behind)], "incomplete")
    return {"ahead": ahead, "behind": behind}


def value(result):
    return {"value": result}


def gap(reason):
    return {"gap": reason}


def perform(action):
    try:
        return value(action())
    except (Gap, LocalGap) as error:
        return gap(str(error))


def collect(items, request=get, log=None, personal=None):
    """Collect enabled capabilities and optionally populate an in-memory personal details dict."""
    reader = Reader(request, log)
    metadata = {}
    dependencies = {}
    branches = {}
    rows = {}
    personal_candidates = {}
    core_ids = {item["pair"]["id"] for item in items.values()
                if "paired_revision" in item["checks"] and "pin" not in item["pair"]}
    core_ids.update(item["upstream"] for item in items.values() if "upstream_sync" in item["checks"])
    for alias, item in sorted(items.items()):
        checks = {cap: gap("blocked") for cap in sorted(set(item["checks"]) | {"metadata", "visibility"})}
        rows[alias] = {"id": alias, "observed_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "checks": checks}
        fields = ["id", "full_name", "visibility"]
        if "upstream_sync" in checks:
            fields.append("parent_id:.parent.id")
        fields.extend(field for cap, field in META_FIELDS.items() if cap in checks)
        if checks.keys() & (HEAD_CHECKS | {"branch_protection", "readme", "license"}) or alias in core_ids:
            fields.append("default_branch")
        try:
            meta = reader.get(path_for(item), "{" + ",".join(fields) + "}", alias)
            verify_identity(meta, item)
        except Gap as error:
            checks["metadata"] = gap(str(error))
            continue
        checks["metadata"] = value(True)
        visibility = perform(lambda: repository_visibility(meta))
        checks["visibility"] = visibility
        if visibility.get("value") == item["expected_visibility"]:
            metadata[alias] = meta

    def branch_for(alias):
        if alias not in branches:
            branches[alias] = perform(lambda: head(reader, items[alias], metadata[alias]))
        result = branches[alias]
        if "gap" in result:
            raise Gap(result["gap"])
        return result["value"]

    for alias, meta in metadata.items():
        item = items[alias]
        checks = rows[alias]["checks"]
        files = Contents(reader, item, meta)
        details = {"pull_requests": {}, "issues": {}, "ci": []} if personal is not None else {}
        if details:
            personal_candidates[alias] = details

        def description():
            desc = meta.get("description")
            require("description" in meta and (desc is None or isinstance(desc, str)))
            return bool(desc and desc.strip())

        def protection():
            protected = branch_for(alias)[2]
            require(type(protected) is bool)
            return protected

        def pair():
            core = item["pair"]["id"]
            require(core in metadata, "blocked")
            core_head = None if "pin" in item["pair"] else branch_for(core)
            return paired_revision(reader, item, branch_for(alias), core_head)

        def fork_sync():
            core = item["upstream"]
            require(core in metadata, "blocked")
            require(positive(meta.get("parent_id")) and meta["parent_id"] == items[core]["repo_id"],
                    "upstream_mismatch")
            return upstream_sync(reader, items[core], branch_for(core), branch_for(alias))

        actions = {
            "local_git": lambda: local_status(item),
            "upstream_sync": fork_sync,
            "activity": lambda: utc_stamp(meta.get("pushed_at")),
            "description": description,
            "readme": files.readme,
            "license": files.license,
            "pull_requests": lambda: pull_requests(reader, item, details.get("pull_requests")),
            "issues": lambda: issues(reader, item, details.get("issues")),
            "ci": lambda: ci(reader, item, lambda: branch_for(alias), details.get("ci")),
            "branch_protection": protection,
            "releases": lambda: releases(reader, item),
            "security_status": lambda: security(meta),
            "paired_revision": pair,
        }
        for cap in sorted(checks.keys() & actions.keys()):
            if cap == "issues" and meta.get("has_issues") is False:
                checks[cap] = {"na": True}
            elif cap == "issues" and meta.get("has_issues") is not True:
                checks[cap] = gap("invalid_response")
            else:
                checks[cap] = perform(actions[cap])
            if cap in HEAD_CHECKS and "value" in checks[cap] and alias in branches:
                dependencies[(alias, cap)] = {alias}
                if cap == "upstream_sync":
                    dependencies[(alias, cap)].add(item["upstream"])
                if cap == "paired_revision" and "pin" not in item["pair"]:
                    dependencies[(alias, cap)].add(item["pair"]["id"])

        prs = checks.get("pull_requests", {}).get("value", {})
        if set(checks.get("issues", {}).get("value", [])) & set(prs.get("open", []) + prs.get("draft", [])):
            checks["issues"] = gap("invalid_response")

    # Detail endpoints do not all include a repository ID. Discard observations
    # if the repository changed identity or access during the scan.
    changes = {}
    versioned = set().union(*dependencies.values())
    for alias in sorted(reader.detail_targets):
        item = items[alias]
        try:
            fields = "{id,full_name,visibility"
            if alias in versioned:
                fields += ",default_branch"
            if (alias, "upstream_sync") in dependencies:
                fields += ",parent_id:.parent.id"
            fields += "}"
            meta = reader.get(path_for(item), fields, alias)
            verify_identity(meta, item)
            require(repository_visibility(meta) == item["expected_visibility"], "visibility_mismatch")
        except Gap as error:
            reason = str(error)
            changes[alias] = reason
            checks = rows[alias]["checks"]
            checks.update({key: gap("blocked") for key in checks})
            checks["metadata" if reason != "visibility_mismatch" else "visibility"] = gap(reason)
            continue

        if (alias, "upstream_sync") in dependencies and meta.get("parent_id") != metadata[alias]["parent_id"]:
            rows[alias]["checks"]["upstream_sync"] = gap("upstream_mismatch")
        if alias in versioned:
            try:
                require(branch_name(meta) == branch_for(alias)[0], "head_changed")
                require(head(reader, item, meta)[:2] == branch_for(alias)[:2], "head_changed")
            except Gap as error:
                changes[alias] = str(error)
                if "branch_protection" in rows[alias]["checks"]:
                    rows[alias]["checks"]["branch_protection"] = gap(str(error))

    for (alias, cap), aliases in dependencies.items():
        if alias in changes:
            rows[alias]["checks"][cap] = gap(changes[alias])
        elif aliases & changes.keys():
            rows[alias]["checks"][cap] = gap("blocked")
    if personal is not None:
        for alias, details in personal_candidates.items():
            checks = rows[alias]["checks"]
            observed = {cap: detail for cap, detail in details.items() if "value" in checks.get(cap, {})}
            if observed:
                personal[alias] = observed
    return list(rows.values())


def discover(items, request=get):
    """Compare an explicitly requested authenticated repository listing to the local scope."""
    reader = Reader(request)
    try:
        repositories = reader.pages(
            "user/repos?visibility=all&affiliation=owner,collaborator,organization_member&sort=full_name&direction=asc",
            DISCOVERY_FIELDS, object_id)
        names = {}
        for repo in repositories:
            require(isinstance(repo.get("full_name"), str) and bool(repo["full_name"]))
            names[repo["id"]] = repo["full_name"]
    except Gap as error:
        return {"new_ids": [], "renamed": [], "unseen": [], "gap": str(error)}
    known = {item["repo_id"] for item in items.values()}
    return {
        "new_ids": sorted(names.keys() - known),
        "renamed": sorted(alias for alias, item in items.items()
                          if item["repo_id"] in names and names[item["repo_id"]] != item["repo"]),
        "unseen": sorted(alias for alias, item in items.items() if item["repo_id"] not in names),
        "gap": None,
    }
