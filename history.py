"""Compare two sanitized overview summaries at their own reference times."""

import json
from collections import defaultdict

from policy import CAPABILITIES
from reporting import (CAPABILITY_LABELS, FINDING_LABELS, GAP_LABELS, STAGE_LABELS,
                       STATUS_LABELS, WORKFLOW_LABELS)
from review import utc


POLICY_FIELDS = ("profile", "attention", "stage", "expected_visibility", "review_date", "action")
LOCAL_CHECKS = {"local_git", "upstream_sync"}
PARTIAL = LOCAL_CHECKS | {"ci", "security_status"}
CI_FAILURES = {"failure", "timed_out"}
UNKNOWN = {"unknown", "denied", "unsupported", "unavailable"}


def _check_state(summary, project, check):
    gap = summary["gaps"].get(check, {}).get(project["id"])
    if check in project["observations"] and (gap is None or gap == "incomplete" and check in PARTIAL):
        return "observed"
    if gap:
        return gap
    if check in project["not_applicable"]:
        return "not_applicable"
    return "disabled"


def _change(result, alias, check, before, after, kind="changed", **detail):
    if before != after:
        result["changes"].append(dict(id=alias, check=check, kind=kind, before=before, after=after, **detail))


def _gap(result, alias, check, before, after, **detail):
    result["non_comparable"].append(dict(id=alias, check=check, before=before, after=after, **detail))


def _number_changes(result, alias, check, before, after):
    if check == "pull_requests":
        left, right = ({number: key for key, values in value.items() for number in values}
                       for value in (before, after))
    else:
        left, right = (dict.fromkeys(value, "open") for value in (before, after))
    for number in sorted(left.keys() | right.keys()):
        old, new = left.get(number), right.get(number)
        if old is None:
            kind = "newly_observed"
        elif new is None:
            kind = "no_longer_observed"
        else:
            kind = "reclassified"
        _change(result, alias, check, old, new, kind, number=number)


def _workflow_statuses(workflows):
    statuses = defaultdict(list)
    for workflow in workflows:
        statuses[workflow["kind"]].append(workflow["status"])
    return {kind: sorted(values) for kind, values in statuses.items()}


def _ci_changes(result, alias, before, after):
    left, right = _workflow_statuses(before), _workflow_statuses(after)
    for workflow_kind in sorted(left.keys() | right.keys()):
        old, new = left.get(workflow_kind, []), right.get(workflow_kind, [])
        detail = {"workflow_kind": workflow_kind}
        if "unknown" in old or "unknown" in new:
            _gap(result, alias, "ci", old, new, reason="unknown", **detail)
        elif len(old) != 1 or len(new) != 1:
            if old != new:
                _gap(result, alias, "ci", old, new, reason="workflow_scope_or_identity", **detail)
        else:
            kind = "ci_regression" if old[0] == "success" and new[0] in CI_FAILURES else "changed"
            _change(result, alias, "ci", old[0], new[0], kind, **detail)


def _control_changes(result, alias, check, before, after):
    for field in sorted(before.keys() | after.keys()):
        old, new = before.get(field), after.get(field)
        if old is None or new is None or (isinstance(old, str) and old in UNKNOWN) or (
            isinstance(new, str) and new in UNKNOWN
        ):
            _gap(result, alias, check, old, new, field=field)
        else:
            _change(result, alias, check, old, new, field=field)


def _observed_changes(result, alias, check, before, after):
    if check in {"pull_requests", "issues"}:
        _number_changes(result, alias, check, before, after)
    elif check == "ci":
        _ci_changes(result, alias, before, after)
    elif check in LOCAL_CHECKS or check == "security_status":
        _control_changes(result, alias, check, before, after)
    else:
        _change(result, alias, check, before, after)


def _findings(summary):
    return {(item["priority"], item["id"], reason)
            for item in summary["findings"] for reason in item["reasons"]}


def _shared_numbers(reason, before, after):
    if reason == "open_pull_requests":
        return sorted(set(before["pull_requests"]["candidates"]).intersection(after["pull_requests"]["candidates"]))
    if reason == "open_issues":
        return sorted(set(before["issues"]).intersection(after["issues"]))
    return None


def compare(previous, current):
    """Compare observations across validated, strictly chronological summaries."""
    from_at, to_at = previous["reference_at"], current["reference_at"]
    if utc(from_at) >= utc(to_at):
        raise ValueError("history reference times must be strictly increasing")
    left, right = ({project["id"]: project for project in report["projects"]}
                   for report in (previous, current))
    result = dict(version="0.5", from_at=from_at, to_at=to_at, added=sorted(right.keys() - left.keys()),
                  removed=sorted(left.keys() - right.keys()), changes=[], non_comparable=[],
                  previous_gaps=previous["gaps"], persistent_findings=[])
    for alias in sorted(left.keys() & right.keys()):
        before, after = left[alias], right[alias]
        for field in POLICY_FIELDS:
            _change(result, alias, "policy", before.get(field), after.get(field), field=field)
        for check in CAPABILITIES:
            old_state = _check_state(previous, before, check)
            new_state = _check_state(current, after, check)
            if old_state == new_state == "observed":
                if check != "activity":
                    _observed_changes(result, alias, check, before["observations"][check], after["observations"][check])
            elif old_state != new_state or old_state not in {"disabled", "not_applicable"}:
                _gap(result, alias, check, old_state, new_state)
    for priority, alias, reason in sorted(_findings(previous) & _findings(current)):
        numbers = _shared_numbers(reason, left[alias]["observations"], right[alias]["observations"])
        if numbers == []:
            continue
        item = dict(priority=priority, id=alias, reason=reason)
        if numbers is not None:
            item["numbers"] = numbers
        result["persistent_findings"].append(item)
    return result


CHECK_LABELS = {**CAPABILITY_LABELS, "policy": "巡检策略"}
VALUE_LABELS = {**STATUS_LABELS, **STAGE_LABELS, "observed": "已观测", "not_applicable": "不适用",
                "candidates": "待复核", "drafts": "草稿", "fixtures": "演练", "open": "开放"}
CHANGE_LABELS = {"newly_observed": "新见", "no_longer_observed": "本次开放清单未见",
                 "reclassified": "分类变化", "ci_regression": "CI 回退"}
FIELD_LABELS = {"stage": "阶段", "push_protection": "推送保护", "secret_scanning": "密钥扫描",
                "review_date": "复核日", "action": "计划动作", "attention": "关注度",
                "profile": "档案", "expected_visibility": "预期可见性"}


def _display(value):
    if value is None:
        return "无记录"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, str):
        return VALUE_LABELS.get(value, value)
    if isinstance(value, list):
        return "、".join(map(_display, value)) or "无记录"
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def describe(item, gap=False):
    check = CHECK_LABELS[item["check"]]
    detail = item.get("field", WORKFLOW_LABELS.get(item.get("workflow_kind"), ""))
    detail = FIELD_LABELS.get(detail, detail)
    if "number" in item:
        detail = f"#{item['number']}"
    subject = f"{check} {detail}" if detail else check
    kind = CHANGE_LABELS.get(item.get("kind"))
    if kind:
        subject += f" · {kind}"
    if item.get("reason") == "workflow_scope_or_identity":
        subject += " · 工作流范围或身份无法匹配"
    def display(value):
        if gap and isinstance(value, str) and not detail:
            return GAP_LABELS.get(value, _display(value))
        return "未知" if gap and value is None else _display(value)

    return f"{subject} · {display(item['before'])} → {display(item['after'])}"


def markdown(diff):
    """Render a compact history for review."""
    lines = ["# 巡检历史", "", f"`{diff['from_at']}` → `{diff['to_at']}`", "",
             "按稳定别名比较。未再观测到的编号仍需人工核对，退出范围不代表删除。", "", "## 巡检范围", ""]
    for field, label in (("added", "新增范围"), ("removed", "退出范围")):
        aliases = "、".join(f"`{alias}`" for alias in diff[field])
        lines.append(f"- {label} · {aliases or '无'}")
    for field, heading in (("changes", "观测变化"), ("non_comparable", "不可比较")):
        lines.extend(("", f"## {heading}", ""))
        lines.extend([f"- `{item['id']}` · {describe(item, field == 'non_comparable')}"
                      for item in diff[field]] or ["无。"])
    lines.extend(("", "## 两次均见的事项（PR 和 Issue 须有相同编号）", ""))
    for item in diff["persistent_findings"]:
        numbers = "、".join(f"#{n}" for n in item.get("numbers", []))
        label = FINDING_LABELS[item["reason"]]
        lines.append(f"- **{item['priority']}** `{item['id']}` · {label}" + (f" {numbers}" if numbers else ""))
    if not diff["persistent_findings"]:
        lines.append("无。")
    return "\n".join(lines) + "\n"
