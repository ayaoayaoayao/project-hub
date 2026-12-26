"""Portable evidence. Validate saved and untrusted replay input alike."""
from datetime import date

from jsonschema import Draft202012Validator

from policy import CAPABILITIES, DEFS, EXTENSIONS, REQUIRED, VERSION
from review import utc

GAP_REASONS = (
    "identity_mismatch", "visibility_mismatch", "blocked", "unavailable", "denied",
    "timeout", "request_failed", "invalid_response", "incomplete", "head_changed",
    "local_unavailable", "local_mismatch", "upstream_mismatch",
    "empty_repository", "rate_limited", "unauthenticated", "not_found",
)
STATES = ("enabled", "disabled", "unknown", "unsupported", "denied")
CI_STATES = ("success", "failure", "pending", "missing", "never", "stale", "disabled",
             "cancelled", "skipped", "timed_out", "unknown")
STAMP = {"type": "string", "pattern": r"^[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z\Z"}


def record(fields, required=None):
    return {"type": "object", "properties": fields, "additionalProperties": False,
            "required": list(fields) if required is None else required}


def array(schema):
    return {"type": "array", "items": schema}


COUNT = {"type": "integer", "minimum": 0}
COUNTS = {"ahead": COUNT, "behind": COUNT}
VALUES = {
    "upstream_sync": record(COUNTS),
    "local_git": {"oneOf": [
        record({**COUNTS, "dirty": {"type": "boolean"}, "tracking": {"const": "tracked"}}),
        record({"ahead": {"type": "null"}, "behind": {"type": "null"},
                "dirty": {"type": "boolean"}, "tracking": {"enum": ["untracked", "detached"]}}),
    ]},
    "metadata": {"const": True},
    "visibility": DEFS["visibility"],
    "activity": STAMP,
    "license": {"enum": ["present", "unrecognized", "missing"]},
    "pull_requests": record({"open": DEFS["numbers"], "draft": DEFS["numbers"]}),
    "issues": DEFS["numbers"],
    "ci": {"minItems": 1, **array(record({"kind": DEFS["kind"], "status": {"enum": CI_STATES}}))},
    "security_status": record({k: {"enum": STATES} for k in ("secret_scanning", "push_protection")}),
    "paired_revision": {"enum": ["aligned", "different", "pinned", "pin_mismatch", "missing"]},
    "releases": {"oneOf": [{"type": "null"}, record({"id": {"type":"integer","minimum":1}, "published_at": STAMP})]},
    **{k: {"type": "boolean"} for k in ("description", "readme", "branch_protection")},
}
CHECKS = {
    cap: {"oneOf": [record({"value": VALUES[cap]}), record({"gap": {"enum": GAP_REASONS}})]
          + ([record({"na": {"const": True}})] if cap == "issues" else [])}
    for cap in CAPABILITIES
}
FIELDS = dict(id=DEFS["alias"], profile=DEFS["profile"], checks=DEFS["checks"],
              attention=DEFS["attention"], stage=DEFS["stage"], action=DEFS["action"],
              fixtures=DEFS["numbers"], expected_visibility=DEFS["visibility"])
POLICY = record({**FIELDS, "review_date": DEFS["date"]}, list(FIELDS))
ROW = record(dict(id=DEFS["alias"], observed_at=STAMP, checks=record(CHECKS, [])))
VALIDATOR = Draft202012Validator(record({
    "version": {"enum": ["0.2", VERSION]}, "reference_at": STAMP,
    "policy": {"minItems": 1, **array(POLICY)}, "rows": array(ROW),
}))


def validate(data):
    VALIDATOR.validate(data)
    reference = utc(data["reference_at"])
    scope = {}
    for item in data["policy"]:
        key = item["id"]
        if key in scope or not REQUIRED.issubset(item["checks"]):
            raise ValueError("invalid scope")
        if data["version"] == "0.2" and EXTENSIONS.intersection(item["checks"]):
            raise ValueError("extended checks require 0.3")
        if "upstream_sync" in item["checks"] and item["profile"] != "fork":
            raise ValueError("invalid fork policy")
        if any(type(n) is not int for n in item["fixtures"]):
            raise ValueError("invalid fixture")
        if "review_date" in item:
            date.fromisoformat(item["review_date"])
        scope[key] = item

    seen = set()
    for row in data["rows"]:
        key = row["id"]
        if key in seen or key not in scope:
            raise ValueError("duplicate or unexpected observation")
        seen.add(key)
        utc(row["observed_at"])
        checks = row["checks"]
        if checks.keys() - set(scope[key]["checks"]):
            raise ValueError("observation outside scope")
        for cap in EXTENSIONS:
            values = checks.get(cap, {}).get("value", {})
            if any(v is not None and type(v) is not int for k, v in values.items() if k in COUNTS):
                raise ValueError("invalid commit count")
        activity = checks.get("activity", {}).get("value")
        if activity:
            utc(activity)
        release = checks.get("releases", {}).get("value")
        if release is not None:
            utc(release["published_at"])
            if type(release["id"]) is not int:
                raise ValueError("invalid release id")
        prs = checks.get("pull_requests", {}).get("value", {})
        numbers = prs.get("open", []) + prs.get("draft", []) + checks.get("issues", {}).get("value", [])
        if len(set(numbers)) != len(numbers) or any(type(n) is not int for n in numbers):
            raise ValueError("inconsistent issue or PR numbers")
        verified = checks.get("metadata", {}).get("value") is True
        if not verified and "value" in checks.get("visibility", {}):
            raise ValueError("visibility without a verified identity")
        if not verified or checks.get("visibility", {}).get("value") != scope[key]["expected_visibility"]:
            if any("gap" not in result for cap, result in checks.items() if cap not in REQUIRED):
                raise ValueError("untrusted observations after identity check")
    return reference
