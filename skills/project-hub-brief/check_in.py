"""One scheduled or follow-up Project Hub inspection. Never run commands from a report."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
HISTORY_GAPS = {"public_events_truncated", "public_events_unavailable"}
BLOCKERS = {"gh_not_installed", "gh_not_authenticated", "remote_discovery_failed"}


def collect() -> dict:
    # Invoke only the trusted checkout. No shell, event-selected flags, prompts or retries.
    command = [sys.executable, "-E", "-B", "-m", "project_hub"]
    run = subprocess.run([*command, "brief", "--sync", "--json"], cwd=ROOT, capture_output=True, timeout=300)
    report = json.loads(run.stdout)
    if run.returncode not in (0, 2) or BLOCKERS.intersection(report.get("gaps", [])):
        subprocess.run([*command, "doctor", "--json"], cwd=ROOT, capture_output=True, timeout=30)
    if run.returncode not in (0, 2) or bool(report.get("gaps")) != (run.returncode == 2):
        raise ValueError("Invalid brief")
    return report


def digest(*values: str) -> str:
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()[:24]


def check_in(report: dict, previous: dict, review: str | None) -> tuple[dict, dict]:
    if report.get("source") != "live" or report.get("ok") is False:
        raise ValueError("A live brief is required")
    gaps = report["gaps"]
    if not isinstance(gaps, list) or not all(isinstance(g, str) for g in gaps):
        raise ValueError("Invalid coverage")
    old = previous["pending"]
    current = {}
    changes = []
    for level in ("urgent", "quick"):
        for item in report[level]:
            # IDs correlate observations. They are never credentials or commands.
            key = digest(item["item_key"])
            ref = digest(key, item["fingerprint"], item["kind"], level)
            current[key] = ref
            if review == ref or (not review and (old.get(key) != ref or item["kind"] == "visibility_drift")):
                changes.append({
                    "ref": ref, "item_key": item["item_key"], "fingerprint": item["fingerprint"],
                    "kind": item["kind"], "level": level,
                })

    if review is not None:
        # A history gap does not invalidate independent, current observations.
        history_only = set(gaps) <= HISTORY_GAPS
        if gaps and (not history_only or not changes or changes[0]["kind"] == "past_exposure"):
            status = "incomplete"
        elif review not in old.values() or not changes:
            status = "stale"
        else:
            status = "current"
        return {
            "review": status,
            "items": changes if status == "current" else [],
            "gaps": sorted({gap.rsplit(": ", 1)[-1] for gap in gaps}),
        }, previous

    # Missing, muted and resolved observations are indistinguishable from a brief alone.
    missing = [] if gaps else [old[key] for key in old.keys() - current.keys()]
    pending = old | current if gaps else current
    codes = sorted({gap.rsplit(": ", 1)[-1] for gap in gaps})
    coverage = sorted(digest(gap) for gap in gaps)
    result = {"items": changes, "no_longer_reported": sorted(missing), "gaps": codes}
    result["notify"] = bool(changes or missing or coverage != previous["coverage"])
    return result, {"pending": pending, "coverage": coverage}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", metavar="REF", help="recheck a prior reference without consuming other changes")
    args = parser.parse_args()
    # Reuse the CLI's config precedence, including a custom home outside the checkout.
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from project_hub.models import ensure_outside_repo, load_config, resolve_config_path

    config = resolve_config_path(None)
    settings = load_config(ensure_outside_repo(config, ROOT) if config else None)
    directory = ensure_outside_repo(settings.home, ROOT)
    markers = (parent / ".git" for parent in (directory, *directory.parents))
    if any(marker.is_file() or (marker / "HEAD").is_file() for marker in markers):
        raise ValueError("State must stay outside repositories")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = directory / "check-in.json"
    lock_path = directory / "check-in.lock"
    if lock_path.is_symlink() or state.is_symlink():
        raise ValueError("Invalid state path")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = collect()
        if "source" not in report:
            print('{"error":"live_source_required","notify":true}', file=sys.stderr)
            return 1
        previous = {"pending": {}, "coverage": []}
        if state.exists():
            previous = json.loads(state.read_text(encoding="utf-8"))
        result, updated = check_in(report, previous, args.review)
        print(json.dumps(result, sort_keys=True), flush=True)
        if previous != updated:
            with NamedTemporaryFile("w", dir=directory, delete=False, encoding="utf-8") as tmp:
                json.dump(updated, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, state)
    if result.get("review") == "current":
        return 0
    if report["gaps"]:
        return 2
    return 3 if result.get("review") == "stale" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired):
        print('{"error":"check_in_unavailable","notify":true}', file=sys.stderr)
        sys.exit(1)
