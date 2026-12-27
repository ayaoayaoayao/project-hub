"""Private runner entry point. No discovery, local checkouts or personal view."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from jsonschema.exceptions import ValidationError

import artifact_reader
import briefing
import github_checks
import history
import overview
import reporting
import scan
from diagnostics import private_file
from policy import BASE, CORE, VERSION, resolve, snapshot_policy
from review import read, unique, utc

RESTRICTED = {"knowledge-base", "private-backup"}
ERRORS = (KeyError, ValueError, OSError, RuntimeError, OverflowError, ValidationError, subprocess.SubprocessError)


def enforce_scope(policy):
    for item in policy:
        checks = set(item["checks"])
        if "local_git" in checks or (item["profile"] in RESTRICTED and checks - BASE):
            raise ValueError("invalid remote scope")


def cloud_summary(packet):
    summary = overview.summarize(packet)
    enforce_scope(packet["policy"])
    if utc(summary["reference_at"]) > scan.now():
        raise ValueError("future observation")
    return summary


def collect(config, standard, restricted):
    items = resolve(config)
    if any("display_name" in item for item in items.values()):
        raise ValueError("use alias-only cloud configuration")
    policy = snapshot_policy(items)
    enforce_scope(policy)
    groups = ({}, {})
    for alias, item in items.items():
        groups[item["profile"] in RESTRICTED][alias] = item
    # Dependencies must stay inside their original permission group.
    for item in groups[0].values():
        if item.get("upstream") in groups[1]:
            raise ValueError("restricted upstream")
    if (groups[0] and not standard) or (groups[1] and not restricted):
        raise ValueError("missing read credential")
    if groups[1] and restricted == standard:
        raise ValueError("use distinct read credentials")
    rows = []
    for group, token in zip(groups, (standard, restricted)):
        if group:
            def request(endpoint, fields):
                return scan.get(endpoint, fields, token=token)
            rows.extend(github_checks.collect(group, request=request))
    return dict(version=VERSION, policy=policy, rows=rows,
                reference_at=scan.now().strftime("%Y-%m-%dT%H:%M:%SZ"))


def previous(repo, directory):
    """Fetch only a prior baseline using the workflow repo token, never a source token."""
    def accept(_, packet):
        summary = cloud_summary(packet)
        if CORE.intersection(summary["gaps"]):
            raise ValueError("incomplete baseline")
        with private_file(directory / "previous.json") as stream:
            json.dump(packet, stream)
    try:
        counts = artifact_reader.sync(repo, lambda _: False, accept, latest_only=True)
        if counts["failed"]:
            print("::warning::历史证据存在缺口，本次仅使用通过校验的基准。")
    except ERRORS:
        print("::warning::历史读取失败，本次仍将巡检。")


def publish(packet, directory, summary_file):
    report = cloud_summary(packet)
    incomplete = bool(CORE.intersection(report["gaps"]))
    baseline = directory / "previous.json"
    if baseline.exists():
        before = cloud_summary(read(baseline))
        if not CORE.intersection(before["gaps"]) and before["reference_at"] < report["reference_at"]:
            report["comparison"] = history.compare(before, report)
    sections = briefing.sections(report) if "comparison" in report else None
    notice = "本轮核心覆盖不完整，保留证据，不作为下次比较基准。" if incomplete else "本轮核心检查已覆盖。"
    if sections is None:
        notice += " 未找到可用的上轮基准。"
    text = f"> {notice} 仅远端观测，核对采集时间后再使用。\n\n" + reporting.markdown(report, sections)
    # Bare task numbers in a GitHub summary must not link to the hub's own issues.
    text = re.sub(r"(?<![a-z0-9_-])#([0-9]+)", r"`#\1`", text)
    if len(text.encode()) > 950_000:
        text = notice + " 摘要超出显示上限，请在本地重放证据。"
    contents = json.dumps(packet, sort_keys=True, separators=(",", ":"))
    if len(contents) > artifact_reader.MAX_EVIDENCE:
        raise ValueError("oversized artifact")
    with private_file(directory / "evidence.json") as stream:
        stream.write(contents)
    with summary_file.open("a", encoding="utf-8") as stream:
        stream.write(text)
    return incomplete


def main():
    try:
        if os.environ["GITHUB_REF"] != "refs/heads/main" or os.environ["GITHUB_EVENT_NAME"] not in (
            "workflow_dispatch", "schedule"
        ):
            raise ValueError("untrusted event")
        directory = Path(os.environ["RUNNER_TEMP"])
        if sys.argv[1:] == ["previous"]:
            previous(os.environ["GITHUB_REPOSITORY"], directory)
            return 0
        if sys.argv[1:] != ["scan"]:
            raise ValueError("unknown command")
        config = json.loads(os.environ.pop("HUB_TARGETS"), object_pairs_hook=unique)
        packet = collect(config, os.environ.pop("HUB_READ", ""), os.environ.pop("HUB_METADATA", ""))
        partial = publish(packet, directory, Path(os.environ["GITHUB_STEP_SUMMARY"]))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"partial={str(partial).lower()}", file=output)
        return 0
    except ERRORS:
        print("CLOUD001 巡检失败，请核对执行来源、私有清单及只读授权。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
