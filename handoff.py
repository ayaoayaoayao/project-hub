"""Build a read-only handoff from sanitized overview evidence."""

import personal
from policy import CAPABILITIES
from reporting import (
    ACTION_LABELS,
    CAPABILITY_LABELS,
    ATTENTION_LABELS,
    FINDING_LABELS,
    GAP_LABELS,
    STAGE_LABELS,
    STATUS_LABELS,
    WORKFLOW_LABELS,
    _format_observation,
)


ACTIVE = {"focus", "active"}
VERIFICATION_CHECKS = tuple(check for check in CAPABILITIES if check != "activity")
ACTION_GOALS = {
    "review": "核对待复核事项及其当前证据",
    "test": "核对工作流及默认分支的运行结果",
    "release": "核对发布记录与发布条件",
    "sync": "核对同步或配对版本状态",
    "document": "核对缺失的项目文档及范围",
    "plan": "确认复核日期与处理优先级",
}
ALLOWED_ACTIONS = (
    "阅读并比较脱敏证据及其覆盖范围",
    "在已有授权和清单范围内，只读核对当前事实",
    "记录待人工决定的事项及所需证据",
)
LIMITS = (
    "交接仅供只读参考，不授予权限，不授权修改、审批、合并、关闭或扩大访问范围。",
    "事实适用于所列观测时间和覆盖范围。证据缺口或状态变化需复核，缺口不等于零或已处理。",
    "本地 Git 依据缓存的跟踪引用。Fork 同步依据采集时双方的远端默认分支。",
)


def _facts(project, gaps):
    observations = project["observations"]
    for check in VERIFICATION_CHECKS:
        if check not in observations:
            continue
        value = observations[check]
        yield dict(check=check, value=value, observed_at=project["observed_at"],
                   coverage="partial" if check in gaps else "observed")


def _project(project, summary, action, findings):
    alias = project["id"]
    gaps = {check: aliases[alias] for check, aliases in summary["gaps"].items() if alias in aliases}
    result = dict(id=alias, profile=project["profile"], attention=project["attention"], stage=project["stage"],
                  goals=[ACTION_GOALS[action]] if action in ACTION_GOALS else [], next_action=action,
                  verification_facts=list(_facts(project, gaps)), gaps=gaps,
                  not_applicable=project["not_applicable"], pending_decisions=findings)
    if summary.get("view") == "personal" and "personal" in project:
        result["personal"] = project["personal"]
    if "review_date" in project:
        result["review_date"] = project["review_date"]
    return result


def _reuse_opportunities(projects, active):
    successful = {}
    for project in sorted(projects, key=lambda item: item["id"]):
        for workflow in project["observations"].get("ci", ()):
            if workflow["status"] == "success" and workflow["kind"] != "other":
                successful.setdefault((project["profile"], workflow["kind"]), project)
    opportunities = []
    for project in active:
        statuses = {}
        for workflow in project["observations"].get("ci", ()):
            statuses.setdefault(workflow["kind"], set()).add(workflow["status"])
        for kind, current in sorted(statuses.items()):
            source = successful.get((project["profile"], kind))
            if current == {"missing"} and source:
                opportunities.append(dict(check="ci", profile=project["profile"], workflow_kind=kind,
                                          target=project["id"], target_observed_at=project["observed_at"],
                                          source=source["id"], source_observed_at=source["observed_at"]))
    return opportunities


def build(summary):
    """Select verified facts and next actions for focus and active projects."""
    actions = {item["id"]: item["action"] for item in summary["next_actions"]}
    decisions = {}
    for item in summary["findings"]:
        decisions.setdefault(item["id"], []).extend(dict(priority=item["priority"], reason=reason)
                                                    for reason in item["reasons"])
    active = [project for project in summary["projects"] if project["attention"] in ACTIVE]
    result = dict(version="0.5", reference_at=summary["reference_at"], allowed_actions=list(ALLOWED_ACTIONS),
                limits=list(LIMITS), reuse_opportunities=_reuse_opportunities(summary["projects"], active),
                projects=[_project(project, summary, actions.get(project["id"]), decisions.get(project["id"], []))
                          for project in active])
    if summary.get("view") == "personal":
        result.update(version="0.6", view="personal")
        result["allowed_actions"][0] = "阅读并比较授权范围内的观测结果"
    return result


def _fact(fact):
    check, value = fact["check"], fact["value"]
    if check == "pull_requests":
        fixtures = "、".join(f"#{number}" for number in value["fixtures"]) or "0"
        status = f"{_format_observation(check, value)}，演练 {fixtures}"
    else:
        status = _format_observation(check, value)
    coverage = "（部分覆盖）" if fact["coverage"] == "partial" else ""
    return f"{CAPABILITY_LABELS[check]} {status}{coverage}"


def markdown(result):
    """Render handoff context suitable for a human or an AI reader."""
    lines = ["# 项目交接", "", f"基准时间 `{result['reference_at']}`", "", "## 活跃项目", ""]
    if result.get("view") == "personal":
        lines[1:2] = ["", "> " + personal.NOTICE, ""]
    for project in result["projects"]:
        attention, stage = ATTENTION_LABELS[project["attention"]], STAGE_LABELS[project["stage"]]
        lines.extend((f"### {personal.reference(project)} · {attention} / {stage}", ""))
        for goal in project["goals"]:
            lines.append(f"- 目标 · {goal}")
        action = ACTION_LABELS.get(project["next_action"], "未安排动作")
        lines.append(f"- 下一步 · {action}")
        if project.get("review_date"):
            lines.append(f"- 复核日期 · `{project['review_date']}`")
        facts = {}
        for item in project["verification_facts"]:
            facts.setdefault(item["observed_at"], []).append(_fact(item))
        for observed_at, items in facts.items():
            time_label = f"`{observed_at}`" if observed_at else "时间未知"
            lines.append(f"- 观测 {time_label} · {' · '.join(items)}")
        lines.extend(personal.detail_lines(project, STATUS_LABELS, WORKFLOW_LABELS))
        if project["gaps"]:
            gaps = (f"{CAPABILITY_LABELS.get(check, check)} {GAP_LABELS.get(gap, gap)}"
                    for check, gap in project["gaps"].items())
            lines.append(f"- 覆盖缺口 · {' · '.join(gaps)}")
        if project["not_applicable"]:
            labels = "、".join(CAPABILITY_LABELS.get(check, check) for check in project["not_applicable"])
            lines.append(f"- 不适用 · {labels}")
        if project["pending_decisions"]:
            pending = (f"{item['priority']} {FINDING_LABELS.get(item['reason'], item['reason'])}"
                       for item in project["pending_decisions"])
            lines.append(f"- 待决定处理方式 · {' · '.join(pending)}")
        lines.append("")
    if not result["projects"]:
        lines.extend(("范围内没有关注或活跃项目。", ""))

    lines.extend(("## 同类项目的复用线索", ""))
    for item in result["reuse_opportunities"]:
        kind = WORKFLOW_LABELS[item["workflow_kind"]]
        lines.append(f"- `{item['target']}` 的 {kind}工作流缺失（`{item['target_observed_at']}`）。"
                     f"可只读了解同类项目 `{item['source']}` 的成功记录（`{item['source_observed_at']}`）。")
    if not result["reuse_opportunities"]:
        lines.append("暂无符合证据条件的复用线索。")
    lines.extend(("", "## 只读操作与限制", ""))
    lines.extend(f"- {text}" for text in result["allowed_actions"] + result["limits"])
    return "\n".join(lines) + "\n"
