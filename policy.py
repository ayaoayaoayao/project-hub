"""Resolve the allowlist before issuing any GitHub request."""
from datetime import date
from pathlib import Path

from review import ROOT, index, read

VERSION = "0.3"
EXTENSIONS = {"local_git", "upstream_sync"}
DEFS = read(ROOT / "overview.schema.json")["$defs"]
CAPABILITIES = tuple(DEFS["checks"]["items"]["enum"])
REQUIRED = {"metadata", "visibility"}
CORE = REQUIRED | {"pull_requests", "issues"}
BASE = REQUIRED | {"activity", "security_status"}
TASKS = {"pull_requests", "issues"}
APP = BASE | TASKS | {"description", "readme", "ci", "branch_protection"}
PROFILES = {
    "private-app": APP,
    "open-source": APP | {"license"},
    "knowledge-base": BASE,
    "private-backup": BASE,
    "paired-core": APP | {"license"},
    "paired-private": APP | {"paired_revision"},
    "sandbox": BASE | TASKS,
    "fork": BASE,
    "public-resource": BASE | TASKS | {"description", "readme", "license"},
}


def resolve(config):
    items = index(config, "overview", "scope")
    for field in ("repo_id", "repo"):
        if len({str(t[field]).casefold() for t in items.values()}) != len(items):
            raise ValueError("duplicate repository")
    resolved = {}
    for alias, target in items.items():
        if type(target["repo_id"]) is not int:
            raise ValueError("invalid id")
        if "display_name" in target:
            label = target["display_name"]
            if not label.strip() or not label.isprintable():
                raise ValueError("invalid display name")
        profile = target["profile"]
        enable = set(target.get("enable", []))
        disable = set(target.get("disable", []))
        if disable & (enable | REQUIRED):
            raise ValueError("conflicting checks")
        checks = (PROFILES[profile] | enable) - disable
        if config["version"] == "0.2" and (enable | disable) & EXTENSIONS:
            raise ValueError("extended checks require 0.3")
        if ("local_git" in checks) != ("local_path" in target):
            raise ValueError("missing or unused local path")
        if "local_path" in target and (not Path(target["local_path"]).is_absolute()
                                       or "\0" in target["local_path"]):
            raise ValueError("invalid local path")
        if ("upstream_sync" in checks) != ("upstream" in target):
            raise ValueError("missing or unused upstream")
        if "upstream" in target and (profile != "fork" or target["upstream"] not in items
                                     or target["upstream"] == alias):
            raise ValueError("invalid upstream")
        if "review_date" in target:
            date.fromisoformat(target["review_date"])
        workflows = target.get("expected_workflows", [])
        if len({w["path"] for w in workflows}) != len(workflows):
            raise ValueError("repeated workflow")
        if workflows and "ci" not in checks:
            raise ValueError("ci disabled")
        if target["fixtures"] and "pull_requests" not in checks:
            raise ValueError("PR checks disabled")
        pair = target.get("pair")
        if ("paired_revision" in checks) != bool(pair) or (profile == "paired-private" and not pair):
            raise ValueError("missing or unused pair")
        if pair:
            core = items.get(pair["id"])
            if not core or core["profile"] != "paired-core" or pair["id"] == alias:
                raise ValueError("invalid core reference")
            if any(part in (".", "..") for part in pair["path"].split("/")):
                raise ValueError("unsafe pair path")
        resolved[alias] = {
            **target, "checks": sorted(checks), "expected_workflows": workflows,
            "stage": target.get("stage", "unspecified"),
            "attention": target.get("attention", "active"),
            "action": target.get("next_action", "none"),
        }
    return resolved


def snapshot_policy(items):
    """Persist resolved capabilities, never live repository coordinates."""
    fields = ("id", "fixtures", "profile", "expected_visibility", "checks",
              "attention", "stage", "action", "review_date")
    return [{key: t[key] for key in fields if key in t} for t in items.values()]
