"""Pure-function Attention Firewall triage engine (zero IO)."""

from __future__ import annotations

import hashlib
from dataclasses import asdict
from datetime import datetime

from project_hub.models import (
    AttentionItem,
    Brief,
    Config,
    Decision,
    LocalFact,
    RepoFact,
    VisibilityWatch,
    WorkItemFact,
    format_utc,
    parse_utc,
)

CI_FAILURE_STATES = frozenset({"FAILURE", "ERROR", "TIMED_OUT"})
DEPENDABOT_AUTHORS = frozenset({"dependabot", "dependabot[bot]", "app/dependabot"})
TRIAGE_LEVELS = ("urgent", "quick")
URGENT_KINDS = (
    "visibility_drift",
    "past_exposure",
    "ci_failure",
    "pr_stack",
    "pr_urgent",
    "restricted_attention",
    "local_unpushed_or_dirty",
)
QUICK_KINDS = (
    "public_review",
    "pr_ready",
    "pr_draft_stale",
    "open_issue",
    "stale_branch",
    "inactive_repo",
    "local_unpushed_or_dirty",
)
DECISION_ACTIONS = ("ack", "confirm-public", "maintenance", "mute", "snooze")
BRIEF_LEVEL_FILTERS = ("all", "urgent", "quick")
TRIAGE_GAP_CODES = ("not_synced_yet",)


def triage_contract() -> dict[str, object]:
    """Runtime introspection contract for Attention Firewall triage rules."""
    return {
        "levels": list(TRIAGE_LEVELS),
        "brief_level_filters": list(BRIEF_LEVEL_FILTERS),
        "urgent_kinds": list(URGENT_KINDS),
        "quick_kinds": list(QUICK_KINDS),
        "unmuteable_kinds": ["visibility_drift", "public_review", "past_exposure"],
        "decision_actions": list(DECISION_ACTIONS),
        "gap_codes": list(TRIAGE_GAP_CODES),
    }


def _age_days(stamp: str | None, now: datetime) -> float | None:
    if not stamp:
        return None
    try:
        dt = parse_utc(stamp)
    except ValueError:
        return None
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def _fingerprint(*parts: object) -> str:
    raw = "|".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _lookup_decision(target_key: str, repo: str, decisions: dict[str, Decision]) -> Decision | None:
    lower_target = target_key.lower()
    lower_repo = repo.lower()
    short_repo = lower_repo.rsplit("/", 1)[-1]
    for key, decision in decisions.items():
        if key.lower() == lower_target:
            return decision
    for key, decision in decisions.items():
        if key.lower() in {lower_repo, short_repo}:
            return decision
    return None


def _is_suppressed(
    target_key: str,
    repo: str,
    kind: str,
    fingerprint: str,
    decisions: dict[str, Decision],
    now: datetime,
    *,
    allow_mute: bool = True,
) -> bool:
    if not allow_mute:
        return False
    decision = _lookup_decision(target_key, repo, decisions)
    if decision is None:
        return False
    action = decision.action
    if action == "mute":
        return True
    if action == "maintenance":
        return kind in {"inactive_repo", "stale_branch"}
    if action == "snooze":
        if not decision.snooze_until:
            return False
        try:
            until = parse_utc(decision.snooze_until)
        except ValueError:
            return False
        if now >= until:
            return False
        return not (decision.fingerprint and decision.fingerprint != fingerprint)
    if action == "ack":
        return bool(decision.fingerprint and decision.fingerprint == fingerprint)
    return False


def _short_repo(full_name: str) -> str:
    return full_name.rsplit("/", 1)[-1]


def _is_dependabot(item: WorkItemFact) -> bool:
    return bool(item.author and item.author.lower() in DEPENDABOT_AUTHORS)


def _pr_threshold(repo: RepoFact, config: Config) -> int:
    override = config.override_for(repo.full_name)
    if override and override.pr_stale_days is not None:
        return override.pr_stale_days
    return config.thresholds.pr_stale_days


def _t(lang: str, en: str, zh: str) -> str:
    return zh if lang == "zh" else en


def _evaluate_repo(
    repo: RepoFact,
    local: LocalFact | None,
    decisions: dict[str, Decision],
    config: Config,
    now: datetime,
    lang: str,
    watch: VisibilityWatch | None,
    protected_ids: frozenset[int],
) -> tuple[list[AttentionItem], list[AttentionItem], list[str]]:
    urgent: list[AttentionItem] = []
    quick: list[AttentionItem] = []
    gaps: list[str] = []
    short = _short_repo(repo.full_name)

    if repo.sync_gap:
        gaps.append(f"{repo.full_name}: {repo.sync_gap}")
    if local and local.sync_gap:
        gaps.append(f"{repo.full_name} (local): {local.sync_gap}")

    published_at = watch.published_at if watch else None
    if repo.is_private and watch and published_at:
        key = f"{repo.full_name}#publication"
        # Bind review to the event, not to the private observation counter that changes on each sync.
        fp = _fingerprint("past_exposure", repo.repo_id, watch.event_ids)
        review = decisions.get(key)
        if not (review and review.action == "ack" and review.fingerprint == fp):
            urgent.append(
                AttentionItem(
                    level="urgent",
                    item_key=key,
                    repo=repo.full_name,
                    kind="past_exposure",
                    summary=_t(lang, f"{short} was made public and is now private", f"{short} 曾转为公开，当前为私有"),
                    recommendation=_t(
                        lang,
                        "Check repo.access in your GitHub security log and review exposed secrets before acknowledging.",
                        "请核查 GitHub 个人安全日志中的 repo.access 和可能暴露的密钥，再确认已审阅。",
                    ),
                    evidence=f"PublicEvent {published_at} · https://github.com/settings/security-log",
                    risk=_t(
                        lang,
                        "Code may have been copied while public.",
                        "公开期间代码可能已被复制。",
                    ),
                    fingerprint=fp,
                )
            )

    # Safety override: expected-private repository became public. Never suppressible.
    pinned = repo.repo_id in protected_ids or config.matches(config.expected_private, repo.full_name)
    if not repo.is_private and (pinned or (watch and watch.seen_private)):
        fp = watch.fingerprint if watch else _fingerprint("visibility_drift", repo.full_name, repo.repo_id)
        urgent.append(
            AttentionItem(
                level="urgent",
                item_key=f"{repo.full_name}#visibility",
                repo=repo.full_name,
                kind="visibility_drift",
                summary=_t(
                    lang,
                    f"{short} is expected private but currently PUBLIC",
                    f"{short} 预期为私有，但当前显示为公开",
                ),
                recommendation=_t(
                    lang,
                    "Verify visibility immediately. Restore private access or review the explicit privacy policy.",
                    "立即核对可见性，恢复私有或检查显式隐私配置。",
                ) if pinned else _t(
                    lang,
                    "Restore private access immediately. Use confirm-public only for intentional publication.",
                    "立即核对并恢复私有。仅在确认是主动公开时使用 confirm-public。",
                ),
                evidence=(repo.url or repo.full_name) + (f" · PublicEvent {published_at}" if published_at else ""),
                risk=_t(
                    lang,
                    "High risk: private code or config may be exposed",
                    "高风险：可能暴露私有代码或配置",
                ),
                fingerprint=fp,
                next_actions=(),
            )
        )
    elif not repo.is_private and watch:
        quick.append(
            AttentionItem(
                level="quick",
                item_key=f"{repo.full_name}#visibility",
                repo=repo.full_name,
                kind="public_review",
                summary=_t(
                    lang,
                    f"{short} is public and awaiting your review",
                    f"{short} 当前公开，尚待你确认",
                ),
                recommendation=_t(
                    lang,
                    "Check on GitHub. Use confirm-public only if the repository should be public.",
                    "请在 GitHub 核实。仅在确定该仓库应当公开时使用 confirm-public。",
                ),
                evidence=repo.url or repo.full_name,
                risk=_t(
                    lang,
                    "Anyone can read the code. Previous visibility is unknown.",
                    "任何人都可读取代码，尚无证据判断此前是否私有。",
                ),
                fingerprint=watch.fingerprint,
                next_actions=(),
            )
        )

    if repo.mode in {"muted", "archived"}:
        return urgent, quick, gaps

    if config.is_temporarily_muted(repo.full_name, now):
        return urgent, quick, gaps

    if repo.mode == "restricted":
        if repo.open_issues_count > 0:
            item_key = f"{repo.full_name}#restricted_open"
            fp = _fingerprint("restricted_open", repo.full_name, repo.open_issues_count)
            if not _is_suppressed(item_key, repo.full_name, "restricted_attention", fp, decisions, now):
                urgent.append(
                    AttentionItem(
                        level="urgent",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="restricted_attention",
                        summary=_t(
                            lang,
                            f"{short} (restricted) has {repo.open_issues_count} open item(s)",
                            f"{short}（受限仓）有 {repo.open_issues_count} 个开放项",
                        ),
                        recommendation=_t(
                            lang,
                            "Inspect directly on GitHub or locally (titles and content are intentionally excluded)",
                            "本地或网页自行核对（已屏蔽标题与正文）",
                        ),
                        evidence=repo.url or repo.full_name,
                        risk=_t(
                            lang,
                            "Medium risk: restricted repos only inspect metadata counts",
                            "中风险：受限仓仅检查元数据计数",
                        ),
                        fingerprint=fp,
                        next_actions=(
                            f"project-hub snooze {item_key} --days 7",
                            f"project-hub mute {repo.full_name} --reason restricted-expected",
                        ),
                    )
                )
    else:
        if repo.ci_state in CI_FAILURE_STATES:
            item_key = f"{repo.full_name}#ci"
            fp = _fingerprint("ci_failure", repo.full_name, repo.head_sha, repo.ci_state)
            if not _is_suppressed(item_key, repo.full_name, "ci_failure", fp, decisions, now):
                urgent.append(
                    AttentionItem(
                        level="urgent",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="ci_failure",
                        summary=_t(
                            lang,
                            f"{short} default branch CI failed ({repo.ci_state})",
                            f"{short} 默认分支 CI 失败（{repo.ci_state}）",
                        ),
                        recommendation=_t(
                            lang,
                            "Inspect failing check logs and fix the default branch",
                            "检查失败日志并修复默认分支",
                        ),
                        evidence=repo.url or repo.full_name,
                        risk=_t(
                            lang,
                            "High risk: default branch build or tests are failing",
                            "高风险：主分支构建或测试未通过",
                        ),
                        fingerprint=fp,
                        next_actions=(f"project-hub snooze {item_key} --days 7",),
                    )
                )

        open_prs = [w for w in repo.work_items if w.kind == "pr" and w.state == "open"]
        open_issues = [w for w in repo.work_items if w.kind == "issue" and w.state == "open"]
        pr_stale_days = _pr_threshold(repo, config)

        if len(open_prs) >= config.thresholds.pr_stack_limit:
            item_key = f"{repo.full_name}#pr_stack"
            pr_nums = sorted(p.number for p in open_prs if p.number is not None)
            nums_label = ", ".join(f"#{n}" for n in pr_nums[:6])
            if len(pr_nums) > 6:
                nums_label += _t(lang, f" (+{len(pr_nums) - 6} more)", f" 等 {len(pr_nums)} 个")
            all_green = all(p.ci_state == "SUCCESS" for p in open_prs)
            states = sorted(
                (p.item_key, p.ci_state or "", p.mergeable or "", p.is_draft, p.updated_at or "") for p in open_prs
            )
            fp = _fingerprint("pr_stack", repo.full_name, states)
            if not _is_suppressed(item_key, repo.full_name, "pr_stack", fp, decisions, now):
                ci_note = (
                    _t(lang, "all CI passing", "CI 全绿")
                    if all_green
                    else _t(lang, "failing/unknown CI", "含未通过/未知 CI")
                )
                urgent.append(
                    AttentionItem(
                        level="urgent",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="pr_stack",
                        summary=_t(
                            lang,
                            f"{short} has {len(open_prs)} stacked open PRs ({nums_label}; {ci_note})",
                            f"{short} 积压 {len(open_prs)} 个未合并 PR（{nums_label}，{ci_note}）",
                        ),
                        recommendation=_t(
                            lang,
                            "Converge in one call: merge the target PR and close superseded branches",
                            "一次收敛决策：合并目标 PR 或关闭过期分支，不再继续叠栈",
                        ),
                        evidence=f"{repo.url}/pulls" if repo.url else repo.full_name,
                        risk=_t(
                            lang,
                            "Medium risk: stacked PRs accumulate conflicts and split focus",
                            "中风险：PR 堆积导致冲突与注意力分散",
                        ),
                        fingerprint=fp,
                        next_actions=(f"project-hub snooze {item_key} --days 7",),
                    )
                )
        else:
            for pr in open_prs:
                age = _age_days(pr.updated_at or pr.created_at, now)
                fp = _fingerprint("pr", pr.item_key, pr.ci_state, pr.mergeable, pr.is_draft, pr.updated_at)
                title = pr.title or ""
                if pr.ci_state in CI_FAILURE_STATES or pr.mergeable == "CONFLICTING":
                    if not _is_suppressed(pr.item_key, repo.full_name, "pr_urgent", fp, decisions, now):
                        reason = (
                            _t(lang, "has merge conflicts", "存在合并冲突")
                            if pr.mergeable == "CONFLICTING"
                            else f"CI {pr.ci_state}"
                        )
                        urgent.append(
                            AttentionItem(
                                level="urgent",
                                item_key=pr.item_key,
                                repo=repo.full_name,
                                kind="pr_urgent",
                                summary=_t(
                                    lang,
                                    f"{short} PR #{pr.number} {reason}: {title}",
                                    f"{short} PR #{pr.number} {reason}：{title}",
                                ).strip(),
                                recommendation=_t(
                                    lang,
                                    "Fix conflicts or CI before merging, or close the PR",
                                    "修复冲突或 CI 后再合并，或直接关闭",
                                ),
                                evidence=pr.url or repo.full_name,
                                risk=_t(lang, "Medium risk: blocked from merging", "中风险：阻塞合并"),
                                fingerprint=fp,
                                next_actions=(f"project-hub snooze {pr.item_key} --days 7",),
                            )
                        )
                elif not pr.is_draft and age is not None and age >= pr_stale_days:
                    if not _is_suppressed(pr.item_key, repo.full_name, "pr_urgent", fp, decisions, now):
                        urgent.append(
                            AttentionItem(
                                level="urgent",
                                item_key=pr.item_key,
                                repo=repo.full_name,
                                kind="pr_urgent",
                                summary=_t(
                                    lang,
                                    f"{short} PR #{pr.number} open for {int(age)}d: {title}",
                                    f"{short} PR #{pr.number} 已停留 {int(age)} 天：{title}",
                                ).strip(),
                                recommendation=_t(
                                    lang,
                                    "Merge, close, or snooze until a review date",
                                    "决定合并、关闭或暂缓（snooze）",
                                ),
                                evidence=pr.url or repo.full_name,
                                risk=_t(lang, "Low risk: lingering PR drains attention", "低风险：积压消耗持续注意力"),
                                fingerprint=fp,
                                next_actions=(f"project-hub snooze {pr.item_key} --days 7",),
                            )
                        )
                elif pr.is_draft:
                    if (
                        age is not None
                        and age >= pr_stale_days * 2
                        and not _is_suppressed(pr.item_key, repo.full_name, "pr_draft_stale", fp, decisions, now)
                    ):
                        quick.append(
                            AttentionItem(
                                level="quick",
                                item_key=pr.item_key,
                                repo=repo.full_name,
                                kind="pr_draft_stale",
                                summary=_t(
                                    lang,
                                    f"{short} draft PR #{pr.number} idle for {int(age)}d: {title}",
                                    f"{short} 草稿 PR #{pr.number} 已 {int(age)} 天未动：{title}",
                                ).strip(),
                                recommendation=_t(
                                    lang,
                                    "Mark ready to ship or close to clear backlog",
                                    "转为正式 PR 推进，或关闭释放注意力",
                                ),
                                evidence=pr.url or repo.full_name,
                                risk=_t(lang, "Low risk: unmerged draft", "低风险：草稿未合并"),
                                fingerprint=fp,
                                next_actions=(
                                    f"project-hub snooze {pr.item_key} --days 7",
                                    f"project-hub mute {pr.item_key} --reason keep-draft",
                                ),
                            )
                        )
                else:
                    if not _is_suppressed(pr.item_key, repo.full_name, "pr_ready", fp, decisions, now):
                        if _is_dependabot(pr) and pr.ci_state == "SUCCESS":
                            rec = _t(
                                lang,
                                "Dependency update with green CI — safe candidate to approve and merge",
                                "依赖升级且 CI 已通过，可批复直接合并",
                            )
                            risk = _t(
                                lang,
                                "Low risk: dependency bump with passing checks",
                                "低风险：仅依赖版本更新且 CI 绿灯",
                            )
                        else:
                            rec = _t(
                                lang,
                                "Review and merge, or snooze until ready",
                                "审阅后合并，或暂缓到复查日",
                            )
                            risk = _t(lang, "Low risk: open change awaiting call", "低风险：开放变更待批复")
                        quick.append(
                            AttentionItem(
                                level="quick",
                                item_key=pr.item_key,
                                repo=repo.full_name,
                                kind="pr_ready",
                                summary=_t(
                                    lang,
                                    f"{short} PR #{pr.number} ready for call: {title}",
                                    f"{short} PR #{pr.number} 待批复：{title}",
                                ).strip(),
                                recommendation=rec,
                                evidence=pr.url or repo.full_name,
                                risk=risk,
                                fingerprint=fp,
                                next_actions=(f"project-hub snooze {pr.item_key} --days 7",),
                            )
                        )

        if len(open_issues) > 2:
            issue_nums = sorted(i.number for i in open_issues if i.number is not None)
            item_key = f"{repo.full_name}#issues"
            fp = _fingerprint("issues", repo.full_name, tuple(issue_nums))
            if not _is_suppressed(item_key, repo.full_name, "open_issue", fp, decisions, now):
                quick.append(
                    AttentionItem(
                        level="quick",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="open_issue",
                        summary=_t(
                            lang,
                            f"{short} has {len(open_issues)} open issues (collapsed)",
                            f"{short} 有 {len(open_issues)} 个开放 Issue（已折叠降噪）",
                        ),
                        recommendation=_t(
                            lang,
                            "Triage in batch or mute this repository if archived/sandbox",
                            "批量关闭历史测试项，或将整个仓库 mute",
                        ),
                        evidence=f"{repo.url}/issues" if repo.url else repo.full_name,
                        risk=_t(lang, "Low risk: grouped open issues", "低风险：未决事项汇总"),
                        fingerprint=fp,
                        next_actions=(
                            f"project-hub snooze {item_key} --days 7",
                            f"project-hub mute {repo.full_name} --reason backlog",
                        ),
                    )
                )
        else:
            for issue in open_issues:
                age = _age_days(issue.updated_at or issue.created_at, now)
                fp = _fingerprint("issue", issue.item_key, issue.updated_at)
                if not _is_suppressed(issue.item_key, repo.full_name, "open_issue", fp, decisions, now):
                    stale = age is not None and age >= config.thresholds.issue_stale_days
                    age_en = f" (idle {int(age)}d)" if stale else ""
                    age_zh = f"（{int(age)} 天未动）" if stale else ""
                    title = issue.title or ""
                    quick.append(
                        AttentionItem(
                            level="quick",
                            item_key=issue.item_key,
                            repo=repo.full_name,
                            kind="open_issue",
                            summary=_t(
                                lang,
                                f"{short} Issue #{issue.number}{age_en}: {title}",
                                f"{short} Issue #{issue.number}{age_zh}：{title}",
                            ).strip(),
                            recommendation=_t(lang, "Act, close, or snooze", "处理、关闭或 snooze"),
                            evidence=issue.url or repo.full_name,
                            risk=_t(lang, "Low risk: open issue awaiting triage", "低风险：开放 Issue 待分流"),
                            fingerprint=fp,
                            next_actions=(f"project-hub snooze {issue.item_key} --days 7",),
                        )
                    )

        pr_head_refs = {pr.head_ref for pr in open_prs if pr.head_ref}
        stale_branches = []
        # A missing PR page could contain the branch. Never suggest deletion on partial evidence.
        for branch in (() if repo.sync_gap else repo.extra_branches):
            if branch.name in pr_head_refs:
                continue
            age = _age_days(branch.committed_at, now)
            if age is not None and age >= config.thresholds.branch_stale_days:
                stale_branches.append((branch.name, int(age), branch.merged_pr_number, branch.merged_pr_url))
        if stale_branches:
            item_key = f"{repo.full_name}#stale_branches"
            fp = _fingerprint("stale_branches", repo.full_name, tuple((n, pr) for n, _, pr, _ in stale_branches))
            if not _is_suppressed(item_key, repo.full_name, "stale_branch", fp, decisions, now):
                branches_url = f"{repo.url}/branches" if repo.url else repo.full_name
                merged_items = [item for item in stale_branches if item[2] is not None and item[3]]
                merged_count = len(merged_items)
                total = len(stale_branches)
                if total == 1:
                    b_name, b_age, pr_num, pr_url = stale_branches[0]
                    if pr_num is not None and pr_url:
                        summary = _t(
                            lang,
                            f"{short} stale branch {b_name} ({b_age}d idle, merged in PR #{pr_num})",
                            f"{short} 残留分支 {b_name}（{b_age} 天未动，已合入 PR #{pr_num}）",
                        )
                        recommendation = _t(
                            lang,
                            "Safe to delete merged branch on GitHub, or mute this reminder",
                            "已合入 PR，可直接安全删除，或静音此提醒",
                        )
                        evidence = f"{branches_url} · {pr_url}" if repo.url else pr_url
                        risk = _t(
                            lang,
                            "Minimal risk: associated PR is already merged",
                            "极低风险：关联 PR 已合入",
                        )
                    else:
                        summary = _t(
                            lang,
                            f"{short} stale branch {b_name} ({b_age}d idle)",
                            f"{short} 残留分支 {b_name}（{b_age} 天未动）",
                        )
                        recommendation = _t(
                            lang,
                            "Delete if no longer needed, or mute this reminder",
                            "确认无需保留后删除，或静音此提醒",
                        )
                        evidence = branches_url
                        risk = _t(lang, "Low risk: leftover branch hygiene", "低风险：仅残留分支提醒")
                else:
                    names = ", ".join(item[0] for item in stale_branches[:3])
                    evidence = branches_url
                    if merged_count == total:
                        summary = _t(
                            lang,
                            f"{short} has {total} merged stale branches ({names}...)",
                            f"{short} 有 {total} 个已合入的残留分支（{names} 等）",
                        )
                        recommendation = _t(
                            lang,
                            "All stale branches have merged PRs and are safe to delete, or mute",
                            "以上残留分支均已合入，可直接安全删除，或静音此提醒",
                        )
                        risk = _t(
                            lang,
                            "Minimal risk: all associated PRs are already merged",
                            "极低风险：关联 PR 均已合入",
                        )
                    elif merged_count > 0:
                        unmerged = total - merged_count
                        summary = _t(
                            lang,
                            f"{short} has {total} stale branches ({merged_count} merged, {unmerged} unmerged: {names}...)",
                            f"{short} 有 {total} 个残留分支（{merged_count} 个已合入，{unmerged} 个未合入：{names} 等）",
                        )
                        recommendation = _t(
                            lang,
                            "Delete merged branches first; inspect unmerged ones before deleting",
                            "先删已合入分支，其余分支确认无需保留后再删",
                        )
                        risk = _t(
                            lang,
                            "Low risk: unmerged branches may hold unmerged commits",
                            "低风险：未合入分支可能含未合并提交",
                        )
                    else:
                        summary = _t(
                            lang,
                            f"{short} has {total} stale branches ({names}...)",
                            f"{short} 有 {total} 个残留分支（{names} 等）",
                        )
                        recommendation = _t(
                            lang,
                            "Delete if no longer needed, or mute this reminder",
                            "确认无需保留后删除，或静音此提醒",
                        )
                        risk = _t(lang, "Low risk: leftover branch hygiene", "低风险：仅残留分支提醒")
                quick.append(
                    AttentionItem(
                        level="quick",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="stale_branch",
                        summary=summary,
                        recommendation=recommendation,
                        evidence=evidence,
                        risk=risk,
                        fingerprint=fp,
                        next_actions=(f"project-hub mute {item_key} --reason keep-branch",),
                    )
                )

        if not open_prs and not open_issues and not stale_branches:
            pushed_age = _age_days(repo.pushed_at, now)
            if pushed_age is not None and pushed_age >= config.thresholds.repo_inactive_days:
                item_key = f"{repo.full_name}#inactive"
                fp = _fingerprint("inactive_repo", repo.full_name, repo.pushed_at)
                if not _is_suppressed(item_key, repo.full_name, "inactive_repo", fp, decisions, now):
                    quick.append(
                        AttentionItem(
                            level="quick",
                            item_key=item_key,
                            repo=repo.full_name,
                            kind="inactive_repo",
                            summary=_t(
                                lang,
                                f"{short} has had no pushes for {int(pushed_age)}d",
                                f"{short} 已 {int(pushed_age)} 天无推送",
                            ),
                            recommendation=_t(
                                lang,
                                "Mark as maintenance (decide --action maintenance) or archive on GitHub",
                                "标记为维护期（decide --action maintenance）或归档",
                            ),
                            evidence=f"{repo.url}/settings" if repo.url else repo.full_name,
                            risk=_t(lang, "Low risk: inactive repository", "低风险：无活跃待办"),
                            fingerprint=fp,
                            next_actions=(
                                f"project-hub decide {repo.full_name} --action maintenance --reason stable",
                                f"project-hub mute {repo.full_name} --reason inactive",
                            ),
                        )
                    )

    if local and local.sync_gap in {None, "ahead_unavailable"}:
        has_dirty = (
            local.dirty_count > 0
            or local.untracked_count > 0
            or local.submodule_dirty > 0
            or local.submodule_drift > 0
        )
        has_ahead = (local.ahead or 0) > 0
        if has_dirty or has_ahead:
            item_key = f"{repo.full_name}#local"
            fp = _fingerprint(
                "local",
                repo.full_name,
                local.head_sha,
                local.dirty_count,
                local.untracked_count,
                local.ahead,
                local.submodule_dirty,
                local.submodule_drift,
            )
            commit_age = _age_days(local.last_commit_at, now)
            is_urgent_local = (
                has_dirty or commit_age is None or commit_age >= config.thresholds.local_unpushed_days
            )
            level = "urgent" if is_urgent_local else "quick"
            if not _is_suppressed(item_key, repo.full_name, "local_unpushed_or_dirty", fp, decisions, now):
                parts_en: list[str] = []
                parts_zh: list[str] = []
                if local.dirty_count:
                    parts_en.append(f"{local.dirty_count} modified")
                    parts_zh.append(f"未提交修改 {local.dirty_count} 项")
                if local.untracked_count:
                    parts_en.append(f"{local.untracked_count} untracked")
                    parts_zh.append(f"未跟踪文件 {local.untracked_count} 个")
                if has_ahead and local.behind is None:
                    parts_en.append(f"{local.ahead} commit(s) absent from cached origin refs")
                    parts_zh.append(f"本地 origin 记录中未找到 {local.ahead} 个提交")
                elif has_ahead:
                    parts_en.append(f"{local.ahead} unpushed commit(s)")
                    parts_zh.append(f"未推送提交 {local.ahead} 个")
                if local.submodule_dirty:
                    parts_en.append(f"{local.submodule_dirty} dirty submodule(s)")
                    parts_zh.append(f"子模块脏状态 {local.submodule_dirty} 项")
                if local.submodule_drift:
                    parts_en.append(f"{local.submodule_drift} drifted submodule(s)")
                    parts_zh.append(f"子模块指针漂移/未初始化 {local.submodule_drift} 项")
                item = AttentionItem(
                    level=level,
                    item_key=item_key,
                    repo=repo.full_name,
                    kind="local_unpushed_or_dirty",
                    summary=_t(
                        lang,
                        f"{short} local checkout: {', '.join(parts_en)}",
                        f"{short} 本地工作区：{'，'.join(parts_zh)}",
                    ),
                    recommendation=_t(
                        lang,
                        "Review local git status and commit or push changes",
                        "回到本地检查 git status 并及时提交/推送",
                    ),
                    evidence=local.local_path,
                    risk=_t(
                        lang,
                        "High risk: unbacked local work could be lost"
                        if is_urgent_local
                        else "Low risk: recent local commit not yet pushed",
                        "高风险：本地改动未备份可能丢失"
                        if is_urgent_local
                        else "低风险：近期本地提交尚未推送",
                    ),
                    fingerprint=fp,
                    next_actions=(f"project-hub snooze {item_key} --days 7",),
                )
                (urgent if is_urgent_local else quick).append(item)

    return urgent, quick, gaps


def evaluate(
    repos: list[RepoFact],
    locals_map: dict[str, LocalFact],
    decisions: dict[str, Decision],
    config: Config,
    now: datetime,
    *,
    public_watches: dict[int, VisibilityWatch] | None = None,
    protected_ids: frozenset[int] = frozenset(),
    extra_gaps: list[str] | None = None,
    has_synced: bool = True,
    lang: str | None = None,
    level: str = "all",
) -> Brief:
    if level not in BRIEF_LEVEL_FILTERS:
        raise ValueError(f"level must be one of: {', '.join(BRIEF_LEVEL_FILTERS)}")
    effective_lang = lang or config.lang
    urgent: list[AttentionItem] = []
    quick: list[AttentionItem] = []
    silent_repos: list[str] = []
    restricted_quiet_count = 0
    gaps: list[str] = list(extra_gaps or ())

    if not has_synced and not repos:
        gaps.append("not_synced_yet")

    for repo in sorted(repos, key=lambda r: r.full_name.lower()):
        local = locals_map.get(repo.full_name)
        r_urgent, r_quick, r_gaps = _evaluate_repo(
            repo, local, decisions, config, now, effective_lang, (public_watches or {}).get(repo.repo_id), protected_ids
        )
        urgent.extend(r_urgent)
        quick.extend(r_quick)
        gaps.extend(r_gaps)
        if not r_urgent and not r_quick and not r_gaps:
            silent_repos.append(repo.full_name)
            if repo.mode == "restricted":
                restricted_quiet_count += 1

    deferred_quick_count = 0
    deferred_urgent_count = 0
    if level == "urgent":
        deferred_quick_count = len(quick)
        quick = []
    elif level == "quick":
        deferred_urgent_count = len(urgent)
        urgent = []

    return Brief(
        generated_at=format_utc(now),
        total_repos=len(repos),
        urgent=tuple(urgent),
        quick=tuple(quick),
        silent_repos=tuple(silent_repos),
        restricted_quiet_count=restricted_quiet_count,
        gaps=tuple(gaps),
        deferred_quick_count=deferred_quick_count,
        deferred_urgent_count=deferred_urgent_count,
    )


def _deferred_note(brief: Brief, lang: str) -> str | None:
    parts: list[str] = []
    if brief.deferred_quick_count > 0:
        parts.append(
            _t(
                lang,
                f"{brief.deferred_quick_count} quick item(s) deferred",
                f"已延后 {brief.deferred_quick_count} 项快捷待办",
            )
        )
    if brief.deferred_urgent_count > 0:
        parts.append(
            _t(
                lang,
                f"{brief.deferred_urgent_count} urgent item(s) hidden by --level quick",
                f"已按 --level quick 隐藏 {brief.deferred_urgent_count} 项紧急待办",
            )
        )
    return _t(lang, "; ", "；").join(parts) if parts else None


def format_brief_text(brief: Brief, *, lang: str = "en") -> str:
    deferred = _deferred_note(brief, lang)
    if brief.is_quiet:
        if deferred:
            return _t(
                lang,
                f"Filtered view is quiet across {brief.total_repos} repositories ({deferred}).",
                f"当前筛选下全部 {brief.total_repos} 个项目无待处理项（{deferred}）。",
            )
        return _t(
            lang,
            f"All {brief.total_repos} repositories are quiet. Nothing needs your attention.",
            f"全部 {brief.total_repos} 个项目安静正常，无需你处理。",
        )

    action_count = len(brief.urgent) + len(brief.quick)
    if action_count == 0 and brief.gaps:
        lines = [
            _t(
                lang,
                f"Project Hub · No action items, but {len(brief.gaps)} coverage gap(s) need attention",
                f"Project Hub · 暂无业务待办，但有 {len(brief.gaps)} 项覆盖缺口需留意",
            )
        ]
    else:
        lines = [
            _t(
                lang,
                f"Project Hub · {action_count} item(s) need your attention ({len(brief.silent_repos)} quiet)",
                f"Project Hub · 只需关注 {action_count} 件事（其余 {len(brief.silent_repos)} 个项目安静正常）",
            )
        ]

    if brief.urgent:
        lines.append("")
        lines.append(_t(lang, f"Urgent ({len(brief.urgent)})", f"必须处理（{len(brief.urgent)}）"))
        for item in brief.urgent:
            lines.append(f"- {item.summary}")
            lines.append(
                _t(
                    lang,
                    f"  Pick: {item.recommendation} | Evidence: {item.evidence} | Risk: {item.risk}",
                    f"  建议：{item.recommendation}｜证据：{item.evidence}｜风险：{item.risk}",
                )
            )
    if brief.quick:
        lines.append("")
        lines.append(_t(lang, f"Quick calls ({len(brief.quick)})", f"可顺手批复（{len(brief.quick)}）"))
        for item in brief.quick:
            lines.append(f"- {item.summary}")
            lines.append(
                _t(
                    lang,
                    f"  Pick: {item.recommendation} | Evidence: {item.evidence} | Risk: {item.risk}",
                    f"  建议：{item.recommendation}｜证据：{item.evidence}｜风险：{item.risk}",
                )
            )
    if brief.gaps:
        lines.append("")
        lines.append(_t(lang, f"Coverage gaps ({len(brief.gaps)})", f"覆盖缺口（{len(brief.gaps)}）"))
        for gap in brief.gaps:
            if gap == "not_synced_yet":
                lines.append(
                    _t(
                        lang,
                        "- No sync recorded yet. Run `project-hub brief --sync` first.",
                        "- 尚未执行过同步，请先运行 `project-hub brief --sync`。",
                    )
                )
            else:
                lines.append(f"- {gap}")
    if brief.silent_repos:
        normal_quiet = len(brief.silent_repos) - brief.restricted_quiet_count
        if lang == "zh":
            parts = []
            if normal_quiet > 0:
                parts.append(f"{normal_quiet} 个常规仓无待办")
            if brief.restricted_quiet_count > 0:
                parts.append(f"{brief.restricted_quiet_count} 个受限私人仓仅查元信息且均正常")
            detail = " + ".join(parts) if parts else f"{len(brief.silent_repos)} 个"
            lines.extend(["", f"静默（{len(brief.silent_repos)}）：{detail}"])
        else:
            parts = []
            if normal_quiet > 0:
                parts.append(f"{normal_quiet} normal repo(s) clear")
            if brief.restricted_quiet_count > 0:
                parts.append(f"{brief.restricted_quiet_count} restricted private repo(s) metadata-only & clean")
            detail = " + ".join(parts) if parts else str(len(brief.silent_repos))
            lines.extend(["", f"Quiet ({len(brief.silent_repos)}): {detail}"])
    if deferred:
        lines.append(f"\n{_t(lang, f'Note: {deferred}.', f'说明：{deferred}。')}")
    return "\n".join(lines)


def _gap_next_actions(gaps: tuple[str, ...]) -> list[str]:
    actions: list[str] = []
    for gap in gaps:
        if gap == "not_synced_yet":
            cmd = "project-hub brief --sync --json"
        elif any(token in gap for token in ("gh_not_", "local_unavailable", "origin_mismatch")):
            cmd = "project-hub doctor --json"
        else:
            cmd = "project-hub brief --sync --json -v"
        if cmd not in actions:
            actions.append(cmd)
    return actions


def brief_to_dict(brief: Brief) -> dict[str, object]:
    payload = asdict(brief)
    payload["is_quiet"] = brief.is_quiet
    payload["next_actions"] = _gap_next_actions(brief.gaps)
    return payload
