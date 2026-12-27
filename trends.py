"""Render a briefing from validated, single-source overview summaries."""

from collections import Counter

import history
from reporting import CAPABILITY_LABELS, STATUS_LABELS, WORKFLOW_LABELS


PRIORITY = {"ci": 0, "pull_requests": 1, "issues": 2}


def _observed_work(summary):
    for project in summary["projects"]:
        alias = project["id"]
        observed = {check: value for check, value in project["observations"].items()
                    if alias not in summary["gaps"].get(check, {})}
        for check, numbers in (("pull_requests", observed.get("pull_requests", {}).get("candidates", ())),
                               ("issues", observed.get("issues", ()))):
            for number in numbers:
                yield check, alias, number, ""
        workflows = observed.get("ci", [])
        kinds = Counter(workflow["kind"] for workflow in workflows)
        for workflow in workflows:
            kind, status = workflow["kind"], workflow["status"]
            if kinds[kind] == 1 and status in history.CI_FAILURES:
                yield "ci", alias, kind, status


def _priority_lines(summaries):
    active = set(_observed_work(summaries[-1]))
    counts = Counter(active)
    for previous, current in zip(reversed(summaries[:-1]), reversed(summaries[1:])):
        if previous["reference_at"] >= current["reference_at"]:
            break
        active.intersection_update(_observed_work(previous))
        if not active:
            break
        counts.update(active)
    ordered = sorted(counts.items(), key=lambda pair: (PRIORITY[pair[0][0]], -pair[1], pair[0]))
    for (check, alias, item, status), count in ordered:
        if count < 2:
            continue
        if check == "ci":
            label = f"默认分支 CI · {WORKFLOW_LABELS[item]}{STATUS_LABELS[status]} · 检查工作流"
        else:
            work = "待复核 PR" if check == "pull_requests" else "开放 Issue"
            label = f"{work} #{item} · 复核"
        yield f"- `{alias}` · {label} · 最近连续 {count} 次巡检均见"


def _endpoint_lines(diff):
    for item in diff["changes"]:
        check = item["check"]
        if item["kind"] == "ci_regression":
            label = history.describe(item)
        elif check == "pull_requests" and item["after"] == "candidates":
            label = {None: "新见待复核 PR", "drafts": "草稿转待复核 PR", "fixtures": "演练转待复核 PR"}[item["before"]]
            label += f" #{item['number']}"
        elif check == "issues" and item["kind"] == "newly_observed":
            label = f"新见 Issue #{item['number']}"
        else:
            continue
        yield f"- `{item['id']}` · {label}"


def markdown(summaries):
    """Summaries are limited to the requested period and ordered oldest first."""
    lines = ["# 巡检趋势简报", ""]
    if not summaries:
        return "\n".join(lines + ["本时段归档巡检 0 次，无法评估趋势。", ""])

    first, last = summaries[0]["reference_at"], summaries[-1]["reference_at"]
    gaps = Counter()
    for summary in summaries:
        gaps.update({check: len(entries) for check, entries in summary["gaps"].items()})
    gap_scans = sum(bool(summary["gaps"]) for summary in summaries)
    lines.extend((f"归档巡检 {len(summaries)} 次 · UTC `{first}` 至 `{last}`",
                  f"覆盖缺口 {sum(gaps.values())} 项，涉及 {gap_scans} 次巡检（按每次巡检的项目及检查计）。"))
    if gaps:
        lines.append("- " + "、".join(f"{CAPABILITY_LABELS[check]} {gaps[check]}" for check in sorted(gaps)))
    lines.extend(("", "假定同一来源的稳定别名始终对应同一项目。CI 按可唯一匹配的工作流类别比较。",
                  "连续观测只覆盖归档时点。间隔状态与未见的事项仍需核实。",
                  "", "## 优先复核 · 最近连续观测", ""))
    lines.extend(list(_priority_lines(summaries)) or ["没有符合条件的连续观测。"])
    lines.extend(("", "## 首末次对比 · 新见工作与 CI 回退", ""))
    if first < last:
        diff = history.compare(summaries[0], summaries[-1])
        lines.extend(list(_endpoint_lines(diff)) or ["可比较范围内未见此类变化。"])
        lines.append(f"首末次对比有 {len(diff['non_comparable'])} 项不可比较，"
                     f"另有 {len(diff['added'])} 个项目纳入范围、{len(diff['removed'])} 个退出范围。")
    else:
        lines.append("至少需要两个不同巡检时点才能比较。")
    return "\n".join(lines) + "\n"
