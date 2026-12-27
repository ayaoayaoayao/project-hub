"""Group validated history for both overview formats. Never fetch additional data."""
from collections import defaultdict

import history
from reporting import FINDING_LABELS, WORKFLOW_LABELS, _list_numbers


URGENT_TITLE = "本次优先核对"


def sections(summary):
    diff = summary["comparison"]
    urgent, review, changes, gaps, scope = [], [], [], [], []
    tasks = defaultdict(list)
    regressions = defaultdict(list)
    for item in diff["changes"]:
        alias, check = item["id"], item["check"]
        if item["kind"] == "ci_regression":
            regressions[alias, item["after"]].append(WORKFLOW_LABELS[item["workflow_kind"]])
        elif check == "pull_requests" and item["after"] == "candidates":
            label = {"drafts": "草稿转待复核 PR", "fixtures": "演练转待复核 PR"}.get(item["before"], "新见待复核 PR")
            tasks[alias, label].append(item["number"])
        elif check == "issues" and item["after"] == "open":
            tasks[alias, "新见 Issue"].append(item["number"])
        else:
            changes.append((alias, history.describe(item)))

    for finding in summary["findings"]:
        alias, priority = finding["id"], finding["priority"]
        for reason in finding["reasons"]:
            if priority in {"P0", "P1"}:
                message = FINDING_LABELS[reason]
                if reason in {"ci_failed", "ci_timed_out"}:
                    status = "failure" if reason == "ci_failed" else "timed_out"
                    kinds = regressions.get((alias, status))
                    message = "默认分支 CI · " + message
                    if kinds:
                        message += "（" + "、".join(kinds) + "上次成功）"
                urgent.append((alias, f"{priority} · {message}"))
            elif reason == "review_due":
                review.append((alias, "已到复核日"))
    review.extend((alias, f"{label} {_list_numbers(numbers)}") for (alias, label), numbers in tasks.items())
    for item in diff["non_comparable"]:
        gaps.append((item["id"], history.describe(item, gap=True)))
    removed_with_gaps = {alias for entries in diff["previous_gaps"].values() for alias in entries}
    gaps.extend((alias, "上次有覆盖缺口，本次已退出范围") for alias in diff["removed"] if alias in removed_with_gaps)
    scope.extend((alias, "本次纳入") for alias in diff["added"])
    scope.extend((alias, "退出巡检范围") for alias in diff["removed"])
    groups = [(URGENT_TITLE, urgent), ("待你复核", review), ("不可比较", gaps),
              ("范围变化", scope), ("其他变化", changes)]
    return [(title, rows) for title, rows in groups if rows]
