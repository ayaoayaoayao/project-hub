"""Offline triage. No repository access or writes."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

ROOT = Path(__file__).resolve().parent

def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate key")
    return data

def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)

def index(data, name, field):
    schema = read(ROOT / (name + ".schema.json"))
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(data)
    rows = {r["id"]: r for r in data[field]}
    if len(rows) != len(data[field]):
        raise ValueError("duplicate id")
    for row in rows.values():
        if any(type(n) is not int for n in row.get("open_prs", row.get("fixtures", []))):
            raise ValueError("PR numbers must be integer literals")
    return rows

def utc(t):
    return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

def review(policy, snapshot, now):
    scope = index(policy, "policy", "scope")
    rows = index(snapshot, "snapshot", "rows")
    if rows.keys() - scope.keys():
        raise ValueError("outside scope")
    gaps, candidates, fixtures = {}, [], []
    for key in sorted(scope):
        row = rows.get(key)
        if row is None:
            gaps[key] = "missing"
            continue
        age = now - utc(row["observed_at"])
        if age < timedelta(0):
            gaps[key] = "future"
        elif age > timedelta(hours=24):
            gaps[key] = "stale"
        elif row["result"] != "complete":
            gaps[key] = row["result"]
        else:
            for number in sorted(row["open_prs"]):
                target = fixtures if number in scope[key]["fixtures"] else candidates
                target.append(f"{key}#{number}")
    return dict(version="0.1", expected=len(scope), covered=len(scope)-len(gaps),
                gaps=gaps, candidates=candidates, fixtures=fixtures)

if __name__ == "__main__":
    if len(sys.argv) not in (3,4):
        sys.exit("python review.py POLICY SNAPSHOT [UTC_REFERENCE]")
    try:
        now = utc(sys.argv[3]) if len(sys.argv)==4 else datetime.now(timezone.utc)
        report = review(read(sys.argv[1]), read(sys.argv[2]), now)
        print(json.dumps(report, indent=2))
        sys.exit(2 if report["gaps"] else 0)
    except (OSError, ValueError, ValidationError):
        sys.exit("Invalid input. Check files, schemas, UTC times, duplicate keys and scope.")
