"""Collect only PR numbers from explicitly approved GitHub repositories."""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from jsonschema.exceptions import ValidationError
from review import ROOT, index, read, review, unique


def now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def get(endpoint, fields, *, token=None):
    response = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint,
         "--jq", fields], timeout=45, capture_output=True, text=True, check=True,
        env=None if token is None else {**os.environ, "GH_TOKEN": token, "GH_PROMPT_DISABLED": "1"})
    return json.loads(response.stdout, object_pairs_hook=unique)


def observe(item, request=get):
    stamp = now().strftime("%Y-%m-%dT%H:%M:%SZ")
    path = "repos/" + item["repo"]
    status = "error"
    numbers = set()
    try:
        meta = request(path, "{id, full_name}")
        if (not isinstance(meta, dict) or meta.get("id") != item["repo_id"]
                or meta.get("full_name") != item["repo"]):
            raise ValueError("repository identity mismatch")
        for page in range(1, 101):
            rows = request(
                f"{path}/pulls?state=open&sort=created&direction=asc&per_page=100&page={page}",
                "map([.number, .base.repo.id, .state])")
            if not isinstance(rows, list) or len(rows) > 100:
                raise ValueError("invalid page")
            for row in rows:
                if (not isinstance(row, list) or len(row) != 3 or type(row[0]) is not int
                        or row[0] < 1 or row[0] in numbers or row[1:] != [item["repo_id"], "open"]):
                    raise ValueError("invalid or inconsistent record")
                numbers.add(row[0])
            if len(rows) < 100:
                status = "complete"
                break
            status = "partial"
    except (OSError, ValueError, subprocess.SubprocessError):
        if numbers:
            status = "partial"
    return dict(id=item["id"], observed_at=stamp, result=status,
                open_prs=sorted(numbers) if status == "complete" else [])


def scan(config, request=get):
    items = index(config, "targets", "scope")
    for key in ("repo_id", "repo"):
        if len({str(i[key]).casefold() for i in items.values()}) != len(items):
            raise ValueError("repeated repository")
    policy = dict(version="0.1", scope=[dict(id=i["id"], fixtures=i["fixtures"])
                                       for i in items.values()])
    snapshot = dict(version="0.1", rows=[observe(i, request) for i in items.values()])
    result = review(policy, snapshot, now())
    return dict(summary=result, snapshot=snapshot, policy=policy)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", type=Path)
    parser.add_argument("--evidence", action="store_true", help="include snapshot and policy")
    args = parser.parse_args()
    try:
        if args.targets.resolve().is_relative_to(ROOT):
            raise ValueError("private input must be outside project")
        report = scan(read(args.targets))
    except (ValueError, OSError, ValidationError):
        print("Invalid private file. Check location, targets.schema.json and duplicates.", file=sys.stderr)
        return 1
    print(json.dumps(report if args.evidence else report["summary"], indent=2))
    return 2 if report["summary"]["gaps"] else 0


if __name__ == "__main__":
    sys.exit(main())
