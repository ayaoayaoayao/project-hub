"""GitHub 只读总览。私有输入及可选输出均应放在仓库之外。"""
import argparse
import json
import sys
import time
from pathlib import Path

from jsonschema.exceptions import ValidationError

import github_checks
import reporting
from diagnostics import Diagnostics, outside_project, private_file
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
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (("scan", "按清单巡检"), ("replay", "离线重放证据"),
                               ("discover", "仅比对可见仓库，不改清单")):
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("source", type=Path, metavar="EVIDENCE" if command == "replay" else "TARGETS")
        sub.add_argument("--format", choices=["json", "markdown"], default="markdown")
        level = sub.add_mutually_exclusive_group()
        level.add_argument("--quiet", action="store_const", dest="level", const="WARNING")
        level.add_argument("--verbose", action="store_const", dest="level", const="DEBUG")
        level.add_argument("--log-level", dest="level", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
        sub.add_argument("--log-file", type=Path, help="新建脱敏 JSONL 文件")
        if command != "discover":
            sub.add_argument("--strict", action="store_true", help="任一覆盖缺口均返回 2")
        if command == "scan":
            sub.add_argument("--save-evidence", type=Path, help="新建可离线重放的证据文件")
        if command == "replay":
            sub.add_argument("--at", help="指定 UTC 基准，默认重现采集时刻的结果")
    return parser.parse_args(argv)


def emit(data, args):
    if args.format == "json":
        print(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2))
    elif args.command == "discover":
        print("# 可见范围比对（不修改清单）")
        for field, label in (("new_ids", "清单外仓库数字 ID"), ("renamed", "名称变化"),
                             ("unseen", "本次不可见")):
            print(f"- {label}　" + ("、".join(map(str, data[field])) or ("未知" if data["gap"] else "无")))
        if data["gap"]:
            print("- 查询不完整　" + data["gap"])
    else:
        print(reporting.markdown(data))


def execute(args, log):
    source = read(outside_project(args.source))
    if args.command == "replay":
        packet = source
    else:
        items = resolve(source)
        log("INFO", "scope_loaded", expected=len(items))
        if args.command == "discover":
            result = github_checks.discover(items)
            emit(result, args)
            return 2 if result["gap"] else 0
        rows = github_checks.collect(items, log=log)
        packet = dict(version=VERSION, policy=snapshot_policy(items), rows=rows,
                      reference_at=now().strftime("%Y-%m-%dT%H:%M:%SZ"))

    reference = validate(packet)
    if getattr(args, "at", None):
        reference = utc(args.at)
    summary = reporting.analyze(packet["policy"], packet["rows"], reference)
    emit(summary, args)
    for finding in summary["findings"]:
        for reason in finding["reasons"]:
            code = {"identity_mismatch": "REPO001", "visibility_mismatch": "REPO002",
                    "ci_failed": "CI001", "ci_timed_out": "CI002",
                    "pin_mismatch": "SYNC001"}.get(reason)
            if code:
                log("WARNING", reason, code=code, alias=finding["id"])
    gaps = {k for k, entries in summary["gaps"].items() if entries}
    if gaps:
        log("WARNING", "coverage_gaps", gaps=sum(map(len, summary["gaps"].values())))
    if args.command == "scan" and args.save_evidence:
        try:
            with private_file(args.save_evidence) as stream:
                json.dump(packet, stream, indent=2, sort_keys=True)
                stream.write("\n")
        except (ValueError, OSError, RuntimeError):
            log("ERROR", "evidence_save_failed", code="DATA003")
            return 1
    return 2 if gaps and (args.strict or gaps & CORE) else 0


def main(argv=None):
    args = arguments(argv)
    log = Diagnostics(args.level or "INFO", args.log_file)
    log("INFO", args.command + "_started")
    try:
        result = execute(args, log)
    except (ValidationError, ValueError, OSError, RuntimeError, OverflowError, RecursionError):
        log("ERROR", "invalid_evidence" if args.command == "replay" else "invalid_input",
            code="DATA001" if args.command == "replay" else "CFG001")
        result = 1
    finally:
        log("INFO", "finished", duration_ms=int((time.monotonic() - log.started) * 1000))
        log.close()
    return 1 if log.failed else result


if __name__ == "__main__":
    sys.exit(main())
