"""GitHub 只读总览。私有输入及可选输出均应放在仓库之外。"""
import argparse
import json
import sys
import time
from pathlib import Path

from jsonschema.exceptions import ValidationError

import briefing
import dashboard
import github_checks
import handoff
import history
import personal
import reporting
from diagnostics import APP_VERSION, Diagnostics, outside_project, private_file
from evidence import validate
from policy import CORE, VERSION, resolve, snapshot_policy
from review import read, utc
from scan import now


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, "CFG001 参数错误，请参考 --help\n")


def arguments(argv):
    parser = Parser(description=__doc__)
    parser.add_argument("--version", action="version", version=APP_VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (("scan", "按清单巡检"), ("replay", "离线重放证据"),
                               ("diff", "离线比较两份证据"), ("handoff", "生成只读交接摘要"),
                               ("discover", "仅比对可见仓库，不改清单")):
        sub = commands.add_parser(command, help=help_text, allow_abbrev=False)
        source = {"scan": "TARGETS", "discover": "TARGETS", "diff": "PREVIOUS"}.get(command, "EVIDENCE")
        sub.add_argument("source", type=Path, metavar=source)
        if command == "diff":
            sub.add_argument("current", type=Path, metavar="CURRENT")
        formats = ["json", "markdown"]
        if command in ("scan", "replay"):
            formats.append("html")
            sub.add_argument("--previous", type=Path, help="与上次脱敏证据对比，显示变化简报")
        sub.add_argument("--format", choices=formats, default="markdown")
        sub.add_argument("--output", type=Path, help="将报告保存到仓库外的新文件")
        level = sub.add_mutually_exclusive_group()
        level.add_argument("--quiet", action="store_const", dest="level", const="WARNING")
        level.add_argument("--verbose", action="store_const", dest="level", const="DEBUG")
        level.add_argument("--log-level", dest="level", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
        sub.add_argument("--log-file", type=Path, help="新建脱敏 JSONL 文件")
        if command != "discover":
            sub.add_argument("--strict", action="store_true", help="任一覆盖缺口均返回 2")
        if command == "scan":
            sub.add_argument("--personal", action="store_true", help="本次报告显示真实仓库、标题和直达链接")
            sub.add_argument("--save-handoff", type=Path, help="按本次报告的隐私模式另存 Markdown 交接")
            sub.add_argument("--save-evidence", type=Path, help="新建可离线重放的证据文件")
        if command in ("replay", "handoff"):
            sub.add_argument("--at", help="指定 UTC 基准，重放默认使用采集基准，交接默认使用当前时间")
    args = parser.parse_args(argv)
    if args.command == "replay" and args.previous and args.at is not None:
        parser.error("history uses the original observation times")
    return args


def format_report(data, args):
    if args.format == "json":
        return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2)
    if args.command in ("scan", "replay"):
        renderer = dashboard.render if args.format == "html" else reporting.markdown
        return renderer(data, briefing.sections(data) if "comparison" in data else None)
    if args.command == "discover":
        lines = ["# 可见范围比对（不修改清单）"]
        for field, label in (("new_ids", "清单外仓库数字 ID"), ("renamed", "名称变化"),
                             ("unseen", "本次不可见")):
            lines.append(f"- {label}　" + ("、".join(map(str, data[field])) or ("未知" if data["gap"] else "无")))
        if data["gap"]:
            lines.append("- 查询不完整　" + data["gap"])
        return "\n".join(lines)
    renderer = {"diff": history.markdown, "handoff": handoff.markdown}[args.command]
    return renderer(data)


def save_text(path, content, log):
    try:
        with private_file(path) as stream:
            stream.write(content)
    except (ValueError, OSError, RuntimeError):
        log("ERROR", "report_save_failed", code="DATA002")
        log.failed = True


def emit(data, args, log):
    content = format_report(data, args).rstrip() + "\n"
    if not args.output:
        sys.stdout.write(content)
        return
    save_text(args.output, content, log)


def summarize(packet, at=None):
    reference = validate(packet)
    return reporting.analyze(packet["policy"], packet["rows"], at or reference)


def execute(args, log):
    packet = read(outside_project(args.source))
    previous = None
    if getattr(args, "previous", None):
        try:
            previous = summarize(read(outside_project(args.previous)))
            if args.command == "scan" and utc(previous["reference_at"]) >= now():
                raise ValueError("invalid baseline")
        except (ValidationError, ValueError, OSError, RuntimeError, OverflowError, RecursionError):
            log("ERROR", "invalid_evidence", code="DATA001")
            return 1
    if args.command in ("scan", "discover"):
        items = resolve(packet)
        log("INFO", "scope_loaded", expected=len(items))
        if args.command == "discover":
            result = github_checks.discover(items)
            emit(result, args, log)
            return 2 if result["gap"] else 0
        details = {} if args.personal else None
        rows = github_checks.collect(items, log=log, personal=details)
        packet = dict(version=VERSION, policy=snapshot_policy(items), rows=rows,
                      reference_at=now().strftime("%Y-%m-%dT%H:%M:%SZ"))

    at = now() if args.command == "handoff" else None
    if getattr(args, "at", None):
        at = utc(args.at)
    summary = summarize(packet, at)
    summaries = [summary]
    if args.command == "scan":
        result = personal.enrich(summary, items, details) if args.personal else summary
        if args.save_handoff:
            save_text(args.save_handoff, handoff.markdown(handoff.build(result)), log)
    elif args.command == "diff":
        current = summarize(read(outside_project(args.current)))
        summaries.append(current)
        result = history.compare(summary, current)
    elif args.command == "handoff":
        result = handoff.build(summary)
    else:
        result = summary
    gaps = set()
    if previous is not None:
        result = dict(result, version="0.5", comparison=history.compare(previous, summary))
        gaps.update(previous["gaps"])
        if previous["gaps"]:
            log("WARNING", "previous_coverage_gaps", gaps=sum(map(len, previous["gaps"].values())))
    emit(result, args, log)
    for summary in summaries:
        log_findings(summary, log)
        gaps.update(summary["gaps"])
    if args.command == "scan" and args.save_evidence:
        try:
            with private_file(args.save_evidence) as stream:
                json.dump(packet, stream, indent=2, sort_keys=True)
                stream.write("\n")
        except (ValueError, OSError, RuntimeError):
            log("ERROR", "evidence_save_failed", code="DATA003")
            return 1
    return 2 if gaps and (args.strict or gaps & CORE) else 0


def log_findings(summary, log):
    for finding in summary["findings"]:
        for reason in finding["reasons"]:
            code = {"identity_mismatch": "REPO001", "visibility_mismatch": "REPO002",
                    "ci_failed": "CI001", "ci_timed_out": "CI002",
                    "pin_mismatch": "SYNC001"}.get(reason)
            if code:
                log("WARNING", reason, code=code, alias=finding["id"])
    if summary["gaps"]:
        log("WARNING", "coverage_gaps", gaps=sum(map(len, summary["gaps"].values())))


def main(argv=None):
    args = arguments(argv)
    if args.command == "scan":
        # A personal report must never occupy a path designated for portable evidence.
        outputs = (args.output, args.save_handoff, args.save_evidence, args.log_file)
        try:
            paths = [path.resolve() for path in outputs if path]
            if len(set(paths)) != len(paths):
                raise ValueError
        except (OSError, ValueError, RuntimeError):
            print("CFG001 输出路径无效或重复", file=sys.stderr)
            return 1
    log = Diagnostics(args.level or "INFO", args.log_file)
    log("INFO", args.command + "_started")
    try:
        result = execute(args, log)
    except (ValidationError, ValueError, OSError, RuntimeError, OverflowError, RecursionError):
        if args.command in ("replay", "diff", "handoff"):
            log("ERROR", "invalid_evidence", code="DATA001")
        else:
            log("ERROR", "invalid_input", code="CFG001")
        result = 1
    finally:
        log("INFO", "finished", duration_ms=int((time.monotonic() - log.started) * 1000))
        log.close()
    return 1 if log.failed else result


if __name__ == "__main__":
    sys.exit(main())
