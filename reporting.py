"""Summarize sanitized overview evidence without fetching repository data."""

from datetime import date, datetime, timedelta, timezone

import personal
from policy import CAPABILITIES, CORE, VERSION


ATTENTION_ORDER = ("focus", "active", "stable", "reference")
PRIORITIES = ("P0", "P1", "P2", "P3")
FRESHNESS = timedelta(hours=24)

CAPABILITY_LABELS = {
    "metadata": "身份",
    "visibility": "可见性",
    "activity": "活动",
    "description": "描述",
    "readme": "README",
    "license": "许可证",
    "pull_requests": "PR",
    "issues": "Issue",
    "ci": "默认分支 CI",
    "branch_protection": "分支保护",
    "releases": "发布",
    "security_status": "安全设置",
    "paired_revision": "配对版本",
    "local_git": "本地 Git",
    "upstream_sync": "Fork 上游",
}
GAP_LABELS = {
    "missing": "缺少观测",
    "future": "观测时间晚于基准",
    "stale": "观测超过 24 小时",
    "identity_mismatch": "身份不符",
    "visibility_mismatch": "可见性不符",
    "blocked": "被阻断",
    "unavailable": "不可用",
    "denied": "访问被拒绝",
    "timeout": "请求超时",
    "request_failed": "请求失败",
    "invalid_response": "响应无效",
    "incomplete": "证据不完整",
    "head_changed": "采集时提交发生变化",
    "empty_repository": "空仓库",
    "rate_limited": "请求受限",
    "unauthenticated": "未认证",
    "not_found": "资源未找到",
    "local_unavailable": "无法安全读取本地仓库",
    "local_mismatch": "本地仓库与清单不匹配",
    "upstream_mismatch": "上游与清单不匹配",
}
FINDING_LABELS = {
    "identity_mismatch": "身份不符",
    "visibility_mismatch": "可见性不符",
    "ci_failed": "有工作流失败",
    "workflow_missing": "未发现工作流或指定配置缺失",
    "ci_timed_out": "有工作流运行超时",
    "pin_mismatch": "配对版本与固定值不符",
    "open_pull_requests": "待复核 PR",
    "open_issues": "开放 Issue",
    "review_due": "到期复核",
    "paired_different": "配对版本不同",
    "description_missing": "缺少描述",
    "readme_missing": "缺少 README",
    "license_missing": "缺少许可证",
    "license_unrecognized": "许可证无法识别",
    "release_missing": "缺少发布记录",
    "branch_protection_disabled": "分支保护未启用",
    "secret_scanning_disabled": "密钥扫描未启用",
    "push_protection_disabled": "推送保护未启用",
    "paired_missing": "缺少配对版本",
    "fork_behind": "Fork 落后于上游",
    "local_changes": "本地有未提交变更",
    "local_divergence": "本地分支与缓存的跟踪引用不同",
}
ACTION_LABELS = {
    "review": "复核",
    "test": "检查测试或工作流",
    "release": "检查发布",
    "sync": "核对同步状态",
    "document": "补充文档",
    "plan": "安排复核",
    "none": "未安排动作",
}
REASON_ACTIONS = {
    "ci_failed": "test",
    "ci_timed_out": "test",
    "pin_mismatch": "sync",
    "fork_behind": "sync",
    "local_divergence": "sync",
    "paired_different": "sync",
    "paired_missing": "sync",
    "review_due": "plan",
    "description_missing": "document",
    "readme_missing": "document",
    "license_missing": "document",
    "license_unrecognized": "document",
    "release_missing": "release",
}
ATTENTION_LABELS = dict(zip(ATTENTION_ORDER, ("关注", "活跃", "稳定", "参考")))
STAGE_LABELS = {
    "idea": "构想",
    "planning": "规划",
    "development": "开发",
    "verification": "验证",
    "released": "已发布",
    "maintenance": "维护",
    "paused": "暂停",
    "archived": "已归档",
    "unspecified": "未指定",
}
WORKFLOW_LABELS = {
    "test": "测试",
    "build": "构建",
    "security": "安全",
    "sanitization": "脱敏",
    "compatibility": "兼容性",
    "deploy": "部署",
    "other": "其他",
}
STATUS_LABELS = {
    "success": "成功",
    "failure": "失败",
    "pending": "待完成",
    "missing": "缺失",
    "never": "默认分支无可见记录",
    "stale": "结果过期",
    "disabled": "已禁用",
    "cancelled": "已取消",
    "skipped": "已跳过",
    "timed_out": "运行超时",
    "unknown": "未知",
    "enabled": "已启用",
    "unsupported": "不支持",
    "denied": "访问被拒绝",
    "aligned": "一致",
    "different": "不同",
    "pinned": "符合固定值",
    "pin_mismatch": "与固定值不符",
    "unrecognized": "未识别",
    "present": "存在",
    "public": "公开",
    "private": "私有",
}


def _time_gap(row, reference):
    if row is None:
        return "missing"
    observed = datetime.strptime(row["observed_at"], "%Y-%m-%dT%H:%M:%SZ")
    age = reference - observed.replace(tzinfo=timezone.utc)
    if age < timedelta(0):
        return "future"
    if age > FRESHNESS:
        return "stale"
    return None


def _has_unknown(capability, value):
    if capability == "local_git":
        return value["tracking"] != "tracked"
    if capability == "ci":
        return any(workflow["status"] == "unknown" for workflow in value)
    if capability == "security_status":
        return bool({"unknown", "denied"}.intersection(value.values()))
    return False


def _observation(capability, value, fixture_numbers):
    if capability == "pull_requests":
        fixtures = set(fixture_numbers)
        return {
            "candidates": sorted(set(value["open"]) - fixtures),
            "drafts": sorted(set(value["draft"]) - fixtures),
            "fixtures": sorted((set(value["open"]) | set(value["draft"])) & fixtures),
        }
    if capability == "issues":
        return sorted(value)
    if capability == "ci":
        return sorted(value, key=lambda workflow: (workflow["kind"], workflow["status"]))
    return value


def _collect_project(project, row, reference, coverage):
    enabled = set(project["checks"])
    gap_in_time = _time_gap(row, reference)
    checks = row["checks"] if not gap_in_time else {}
    identity_mismatch = checks.get("metadata", {}).get("gap") == "identity_mismatch"
    observations, gaps, not_applicable = {}, {}, []
    for capability, totals in coverage.items():
        if capability not in enabled:
            totals["disabled"] += 1
            continue
        check = checks.get(capability, {"gap": "missing"})
        if "na" in check and not identity_mismatch:
            not_applicable.append(capability)
            totals["not_applicable"] += 1
            continue
        totals["expected"] += 1
        if gap_in_time:
            gaps[capability] = gap_in_time
        elif identity_mismatch and "gap" not in check:
            gaps[capability] = "blocked"
        elif "gap" in check:
            gaps[capability] = check["gap"]
        else:
            value = check["value"]
            observations[capability] = _observation(capability, value, project["fixtures"])
            if _has_unknown(capability, value):
                gaps[capability] = "incomplete"
            else:
                totals["covered"] += 1
    return observations, gaps, not_applicable


def _finding_reasons(project, observations, gaps, reference):
    results = {priority: [] for priority in PRIORITIES}
    visibility = observations.get("visibility")
    if "identity_mismatch" in gaps.values():
        results["P0"].append("identity_mismatch")
    if "visibility_mismatch" in gaps.values() or (
        visibility is not None and visibility != project["expected_visibility"]
    ):
        results["P0"].append("visibility_mismatch")

    ci_statuses = {workflow["status"] for workflow in observations.get("ci", [])}
    if "missing" in ci_statuses:
        results["P3"].append("workflow_missing")
    if "failure" in ci_statuses:
        results["P1"].append("ci_failed")
    if "timed_out" in ci_statuses:
        results["P1"].append("ci_timed_out")
    paired = observations.get("paired_revision")
    if paired == "pin_mismatch":
        results["P1"].append("pin_mismatch")

    if observations.get("pull_requests", {}).get("candidates"):
        results["P2"].append("open_pull_requests")
    if observations.get("issues"):
        results["P2"].append("open_issues")
    if project.get("review_date") and date.fromisoformat(project["review_date"]) <= reference.date():
        results["P2"].append("review_due")
    if observations.get("upstream_sync", {}).get("behind"):
        results["P2"].append("fork_behind")
    local = observations.get("local_git", {})
    if local.get("dirty"):
        results["P2"].append("local_changes")
    if local.get("ahead") or local.get("behind"):
        results["P2"].append("local_divergence")
    if paired == "different":
        results["P2"].append("paired_different")

    for capability, reason in (
        ("description", "description_missing"),
        ("readme", "readme_missing"),
        ("branch_protection", "branch_protection_disabled"),
    ):
        if observations.get(capability) is False:
            results["P3"].append(reason)
    if "releases" in observations and observations["releases"] is None:
        results["P3"].append("release_missing")
    license_status = observations.get("license")
    if license_status in {"missing", "unrecognized"}:
        results["P3"].append(f"license_{license_status}")
    for control in ("secret_scanning", "push_protection"):
        if observations.get("security_status", {}).get(control) == "disabled":
            results["P3"].append(f"{control}_disabled")
    if paired == "missing":
        results["P3"].append("paired_missing")

    return {priority: reasons for priority, reasons in results.items() if reasons}


def _project_details(project, row, observations, not_applicable):
    details = {
        field: project[field]
        for field in ("id", "profile", "attention", "stage", "expected_visibility", "review_date", "action")
        if field in project
    }
    details["observed_at"] = row["observed_at"] if row is not None else None
    details["observations"] = observations
    details["not_applicable"] = not_applicable
    return details


def _next_action(project, findings, gaps):
    # A planned action must not mask blocking evidence.
    if not ("P0" in findings or "P1" in findings):
        if gaps.keys() & CORE:
            return "review"
        if project.get("action") not in (None, "none"):
            return project["action"]
    if findings:
        first_reason = next(iter(findings.values()))[0]
        return REASON_ACTIONS.get(first_reason, "review")
    return None


def analyze(policy, rows, reference):
    """Return an overview of validated policy and snapshot rows at a UTC instant."""
    coverage = {
        capability: dict(expected=0, covered=0, disabled=0, not_applicable=0)
        for capability in CAPABILITIES
    }
    report = dict(
        version=VERSION,
        reference_at=reference.isoformat(timespec="seconds").replace("+00:00", "Z"),
        coverage=coverage,
        gaps={},
        findings=[],
        projects=[],
        candidates=[],
        drafts=[],
        fixtures=[],
        next_actions=[],
    )
    indexed_rows = {row["id"]: row for row in rows}
    for project in sorted(policy, key=lambda item: (ATTENTION_ORDER.index(item["attention"]), item["id"])):
        alias = project["id"]
        row = indexed_rows.get(alias)
        observations, gaps, not_applicable = _collect_project(project, row, reference, coverage)
        for capability, reason in gaps.items():
            report["gaps"].setdefault(capability, {})[alias] = reason
        report["projects"].append(_project_details(project, row, observations, not_applicable))
        for kind, numbers in observations.get("pull_requests", {}).items():
            report[kind].extend(f"{alias}#{number}" for number in numbers)
        findings = _finding_reasons(project, observations, gaps, reference)
        for priority, reasons in findings.items():
            report["findings"].append(dict(priority=priority, id=alias, reasons=reasons))
        action = _next_action(project, findings, gaps)
        if action is not None:
            report["next_actions"].append(dict(id=alias, action=action))

    report["findings"].sort(key=lambda finding: finding["priority"])
    for kind in ("candidates", "drafts", "fixtures"):
        report[kind].sort(key=_pr_order)
    return report


def _pr_order(reference):
    alias, number = reference.split("#")
    return alias, int(number)


def _list_numbers(numbers):
    return "、".join(f"#{number}" for number in numbers) or "0"


def _format_observation(capability, value):
    if capability == "metadata":
        return "已核对" if value else "未知"
    if capability == "pull_requests":
        return f"待复核 {_list_numbers(value['candidates'])}，草稿 {_list_numbers(value['drafts'])}"
    if capability == "issues":
        return _list_numbers(value)
    if capability == "ci":
        workflows = (f"{WORKFLOW_LABELS[item['kind']]} {STATUS_LABELS[item['status']]}" for item in value)
        return "、".join(workflows) or "无配置工作流"
    if capability == "security_status":
        return f"密钥扫描 {STATUS_LABELS[value['secret_scanning']]}，推送保护 {STATUS_LABELS[value['push_protection']]}"
    if capability == "releases":
        return f"#{value['id']}（{value['published_at']}）" if value else "缺失"
    if capability in {"local_git", "upstream_sync"}:
        prefix = ""
        if capability == "local_git":
            prefix = "有变更，" if value["dirty"] else "干净，"
            if value["tracking"] != "tracked":
                return prefix + ("HEAD 分离" if value["tracking"] == "detached" else "无跟踪引用") + "，差距未知"
            prefix += "相对缓存引用"
        return prefix + f"领先 {value['ahead']}，落后 {value['behind']}"
    if capability == "branch_protection":
        return "已启用" if value else "未启用"
    if capability == "activity":
        return value
    if isinstance(value, bool):
        return "有" if value else "缺失"
    return STATUS_LABELS[value]


def _overview_cell(project, gaps, capabilities):
    observations = project["observations"]
    parts = []
    for capability in capabilities:
        if capability in observations:
            value = _format_observation(capability, observations[capability])
        elif project["id"] in gaps.get(capability, {}):
            value = "未知"
        elif capability in project["not_applicable"]:
            value = "不适用"
        else:
            continue
        parts.append(f"{CAPABILITY_LABELS[capability]} {value}")
    return " · ".join(parts) or "—"


def _coverage_lines(summary):
    complete, lines = {}, []
    for capability, counts in summary["coverage"].items():
        if not counts["expected"]:
            continue
        totals = (
            f"已覆盖 {counts['covered']}/{counts['expected']}"
            f" · 未启用 {counts['disabled']} · 不适用 {counts['not_applicable']}"
        )
        label = CAPABILITY_LABELS[capability]
        gaps = summary["gaps"].get(capability, {})
        if gaps:
            lines.append(f"- {label} · {totals} · 缺口 {len(gaps)}")
            for reason in sorted(set(gaps.values())):
                names = "、".join(f"`{alias}`" for alias in sorted(gaps) if gaps[alias] == reason)
                lines.append(f"  - {GAP_LABELS[reason]}　{names}")
        else:
            complete.setdefault(totals, []).append(label)
    return [f"- {'、'.join(labels)} · {totals}" for totals, labels in complete.items()] + lines


def _overview_lines(summary):
    lines = [
        "| 项目 | 关注度 / 阶段 | 活动 / 采集 | CI / 同步 | 安全 | PR / Issue |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    details = []
    for project in summary["projects"]:
        alias = project["id"]
        attention = ATTENTION_LABELS[project["attention"]]
        stage = STAGE_LABELS[project["stage"]]
        gaps = summary["gaps"]
        activity = _overview_cell(project, gaps, ("activity",))
        if project["observed_at"]:
            observed = f"采集 {project['observed_at']}"
            activity = f"{activity} · {observed}" if activity != "—" else observed
        cells = [personal.reference(project), f"{attention} / {stage}", activity]
        cells.extend(_overview_cell(project, gaps, caps) for caps in (
            ("ci", "paired_revision", "upstream_sync", "local_git"), ("visibility", "branch_protection", "security_status"), ("pull_requests", "issues"),
        ))
        lines.append("| " + " | ".join(cells) + " |")

        links = personal.detail_lines(project, STATUS_LABELS, WORKFLOW_LABELS)
        if links:
            details.extend(["", "### " + personal.reference(project), "", *links, ""])
        current = project["observations"]
        if current.get("visibility") and current["visibility"] != project["expected_visibility"]:
            actual = STATUS_LABELS[current["visibility"]]
            expected = STATUS_LABELS[project["expected_visibility"]]
            details.append(f"- `{alias}` · 实际{actual}，预期{expected}")
        if current.get("releases"):
            release = _format_observation("releases", current["releases"])
            details.append(f"- `{alias}` · 发布 {release}")
        if project.get("review_date"):
            details.append(f"- `{alias}` · 复核日 {project['review_date']}")
    return lines + ([""] + details if details else [])


def markdown(summary, brief=None):
    """Render an overview with coverage before project details."""
    names = {p["id"]: personal.reference(p) for p in summary["projects"]}
    pr = summary["coverage"]["pull_requests"]
    if not pr["expected"]:
        label = "未启用 PR 检查"
    elif not pr["covered"]:
        label = "PR 和草稿数量未知"
    else:
        label = (f"已覆盖 {pr['covered']}/{pr['expected']} 个 PR 检查目标"
                 f" · 待核对 {len(summary['candidates'])} 个 · 草稿 {len(summary['drafts'])} 个")
        if pr["covered"] < pr["expected"]:
            label += "（仅计已查全的项目）"
    lines = [
        "# 项目总览", "",
        f"基准时间 `{summary['reference_at']}` · {len(summary['projects'])} 个项目 · {label}",
    ]
    if summary.get("view") == "personal":
        lines[1:2] = ["", "> " + personal.NOTICE, ""]
    if brief is not None:
        lines.extend(("", "## 自上次巡检以来", "", f"对比基准 `{summary['comparison']['from_at']}`"))
        if not brief:
            lines.append("可比较范围内未见变化。")
        for heading, rows in brief:
            lines.extend(("", f"### {heading}", ""))
            lines.extend(f"- `{alias}` · {message}" for alias, message in rows)
    lines.extend(("", "## 覆盖与缺口", ""))
    lines.extend(_coverage_lines(summary))

    lines.extend(("", "## 优先事项", ""))
    for finding in summary["findings"]:
        reasons = "、".join(FINDING_LABELS[reason] for reason in finding["reasons"])
        lines.append(f"- **{finding['priority']}** {names[finding['id']]} · {reasons}")
    if not summary["findings"]:
        lines.append("现有证据未触发优先事项。")

    lines.extend(("", "## 项目概况", ""))
    lines.extend(_overview_lines(summary))

    lines.extend(("", "## 下一步", ""))
    for item in summary["next_actions"]:
        lines.append(f"- {names[item['id']]} · {ACTION_LABELS[item['action']]}")
    if not summary["next_actions"]:
        lines.append("未安排动作。")

    lines.extend(("", "## 演练 PR", ""))
    fixtures = ", ".join(f"`{item}`" for item in summary["fixtures"])
    if not fixtures and ("pull_requests" in summary["gaps"] or
                         not summary["coverage"]["pull_requests"]["expected"]):
        lines.append("没有可列出的演练编号，PR 覆盖不足或未启用。")
    else:
        lines.append(fixtures or "已覆盖范围内没有标记为演练的开放 PR。")
    return "\n".join(lines) + "\n"
