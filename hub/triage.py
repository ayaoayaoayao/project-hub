"""Pure-function Attention Firewall triage engine (zero IO)."""

from __future__ import annotations

import hashlib
from dataclasses import asdict
from datetime import datetime

from hub.models import (
    AttentionItem,
    Brief,
    Config,
    Decision,
    LocalFact,
    RepoFact,
    WorkItemFact,
    format_utc,
    parse_utc,
)

CI_FAILURE_STATES = frozenset({"FAILURE", "ERROR", "TIMED_OUT"})
DEPENDABOT_AUTHORS = frozenset({"dependabot", "dependabot[bot]", "app/dependabot"})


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
        lk = key.lower()
        if lk == lower_target:
            return decision
    for key, decision in decisions.items():
        lk = key.lower()
        if lk == lower_repo or lk == short_repo:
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
        if decision.fingerprint and decision.fingerprint != fingerprint:
            return False
        return True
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


def _evaluate_repo(
    repo: RepoFact,
    local: LocalFact | None,
    decisions: dict[str, Decision],
    config: Config,
    now: datetime,
) -> tuple[list[AttentionItem], list[AttentionItem], list[str]]:
    urgent: list[AttentionItem] = []
    quick: list[AttentionItem] = []
    gaps: list[str] = []

    if repo.sync_gap:
        gaps.append(f"{repo.full_name}: {repo.sync_gap}")
    if local and local.sync_gap:
        gaps.append(f"{repo.full_name} (local): {local.sync_gap}")

    # Safety override: expected-private repository became public. Never suppressible.
    if config.matches(config.expected_private, repo.full_name) and not repo.is_private:
        fp = _fingerprint("visibility_drift", repo.full_name, repo.is_private)
        urgent.append(
            AttentionItem(
                level="urgent",
                item_key=f"{repo.full_name}#visibility",
                repo=repo.full_name,
                kind="visibility_drift",
                summary=f"{_short_repo(repo.full_name)} 预期为私有，但当前显示为公开",
                recommendation="立即核对仓库可见性并恢复为私有（或更新 expected_private）",
                evidence=repo.url or repo.full_name,
                risk="高风险：可能暴露私有代码或配置",
                fingerprint=fp,
            )
        )

    if repo.mode in {"muted", "archived"}:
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
                        summary=f"{_short_repo(repo.full_name)}（受限仓）有 {repo.open_issues_count} 个开放项",
                        recommendation="本地或网页自行核对（已屏蔽标题与正文）",
                        evidence=repo.url or repo.full_name,
                        risk="中风险：受限仓仅检查元数据计数",
                        fingerprint=fp,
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
                        summary=f"{_short_repo(repo.full_name)} 默认分支 CI 失败（{repo.ci_state}）",
                        recommendation="检查失败日志并修复默认分支",
                        evidence=repo.url or repo.full_name,
                        risk="高风险：主分支构建或测试未通过",
                        fingerprint=fp,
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
                nums_label += f" 等 {len(pr_nums)} 个"
            all_green = all(p.ci_state == "SUCCESS" for p in open_prs)
            fp = _fingerprint("pr_stack", repo.full_name, tuple(pr_nums))
            if not _is_suppressed(item_key, repo.full_name, "pr_stack", fp, decisions, now):
                ci_note = "CI 全绿" if all_green else "含未通过/未知 CI"
                urgent.append(
                    AttentionItem(
                        level="urgent",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="pr_stack",
                        summary=f"{_short_repo(repo.full_name)} 积压 {len(open_prs)} 个未合并 PR（{nums_label}，{ci_note}）",
                        recommendation="一次收敛决策：合并目标 PR 或关闭过期分支，不再继续叠栈",
                        evidence=f"{repo.url}/pulls" if repo.url else repo.full_name,
                        risk="中风险：PR 堆积导致冲突与注意力分散",
                        fingerprint=fp,
                    )
                )
        else:
            for pr in open_prs:
                age = _age_days(pr.updated_at or pr.created_at, now)
                fp = _fingerprint("pr", pr.item_key, pr.ci_state, pr.mergeable, pr.is_draft, pr.updated_at)
                if pr.ci_state in {"FAILURE", "ERROR", "TIMED_OUT"} or pr.mergeable == "CONFLICTING":
                    if not _is_suppressed(pr.item_key, repo.full_name, "pr_urgent", fp, decisions, now):
                        reason = "存在合并冲突" if pr.mergeable == "CONFLICTING" else f"CI {pr.ci_state}"
                        urgent.append(
                            AttentionItem(
                                level="urgent",
                                item_key=pr.item_key,
                                repo=repo.full_name,
                                kind="pr_urgent",
                                summary=f"{_short_repo(repo.full_name)} PR #{pr.number} {reason}：{pr.title or ''}".strip(),
                                recommendation="修复冲突或 CI 后再合并，或直接关闭",
                                evidence=pr.url or repo.full_name,
                                risk="中风险：阻塞合并",
                                fingerprint=fp,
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
                                summary=f"{_short_repo(repo.full_name)} PR #{pr.number} 已停留 {int(age)} 天：{pr.title or ''}".strip(),
                                recommendation="决定合并、关闭或暂缓（snooze）",
                                evidence=pr.url or repo.full_name,
                                risk="低风险：积压消耗持续注意力",
                                fingerprint=fp,
                            )
                        )
                elif pr.is_draft:
                    if age is not None and age >= pr_stale_days * 2:
                        if not _is_suppressed(pr.item_key, repo.full_name, "pr_draft_stale", fp, decisions, now):
                            quick.append(
                                AttentionItem(
                                    level="quick",
                                    item_key=pr.item_key,
                                    repo=repo.full_name,
                                    kind="pr_draft_stale",
                                    summary=f"{_short_repo(repo.full_name)} 草稿 PR #{pr.number} 已 {int(age)} 天未动：{pr.title or ''}".strip(),
                                    recommendation="转为正式 PR 推进，或关闭释放注意力",
                                    evidence=pr.url or repo.full_name,
                                    risk="低风险：草稿未合并",
                                    fingerprint=fp,
                                )
                            )
                else:
                    if not _is_suppressed(pr.item_key, repo.full_name, "pr_ready", fp, decisions, now):
                        if _is_dependabot(pr) and pr.ci_state == "SUCCESS":
                            rec = "依赖升级且 CI 已通过，可批复直接合并"
                            risk = "低风险：仅依赖版本更新且 CI 绿灯"
                        else:
                            rec = "审阅后合并，或暂缓到复查日"
                            risk = "低风险：开放变更待批复"
                        quick.append(
                            AttentionItem(
                                level="quick",
                                item_key=pr.item_key,
                                repo=repo.full_name,
                                kind="pr_ready",
                                summary=f"{_short_repo(repo.full_name)} PR #{pr.number} 待批复：{pr.title or ''}".strip(),
                                recommendation=rec,
                                evidence=pr.url or repo.full_name,
                                risk=risk,
                                fingerprint=fp,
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
                        summary=f"{_short_repo(repo.full_name)} 有 {len(open_issues)} 个开放 Issue（已折叠降噪）",
                        recommendation="批量关闭历史测试项，或将整个仓库 mute",
                        evidence=f"{repo.url}/issues" if repo.url else repo.full_name,
                        risk="低风险：未决事项汇总",
                        fingerprint=fp,
                    )
                )
        else:
            for issue in open_issues:
                age = _age_days(issue.updated_at or issue.created_at, now)
                fp = _fingerprint("issue", issue.item_key, issue.updated_at)
                if not _is_suppressed(issue.item_key, repo.full_name, "open_issue", fp, decisions, now):
                    age_text = f"（{int(age)} 天未动）" if age is not None and age >= config.thresholds.issue_stale_days else ""
                    quick.append(
                        AttentionItem(
                            level="quick",
                            item_key=issue.item_key,
                            repo=repo.full_name,
                            kind="open_issue",
                            summary=f"{_short_repo(repo.full_name)} Issue #{issue.number}{age_text}：{issue.title or ''}".strip(),
                            recommendation="处理、关闭或 snooze",
                            evidence=issue.url or repo.full_name,
                            risk="低风险：开放 Issue 待分流",
                            fingerprint=fp,
                        )
                    )

        pr_head_refs = {pr.head_ref for pr in open_prs if pr.head_ref}
        stale_branches = []
        for branch in repo.extra_branches:
            if branch.name in pr_head_refs:
                continue
            age = _age_days(branch.committed_at, now)
            if age is not None and age >= config.thresholds.branch_stale_days:
                stale_branches.append((branch.name, int(age)))
        if stale_branches:
            item_key = f"{repo.full_name}#stale_branches"
            fp = _fingerprint("stale_branches", repo.full_name, tuple(name for name, _ in stale_branches))
            if not _is_suppressed(item_key, repo.full_name, "stale_branch", fp, decisions, now):
                if len(stale_branches) == 1:
                    b_name, b_age = stale_branches[0]
                    summary = f"{_short_repo(repo.full_name)} 残留分支 {b_name}（{b_age} 天未动）"
                else:
                    names = ", ".join(name for name, _ in stale_branches[:3])
                    summary = f"{_short_repo(repo.full_name)} 有 {len(stale_branches)} 个残留分支（{names} 等）"
                quick.append(
                    AttentionItem(
                        level="quick",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="stale_branch",
                        summary=summary,
                        recommendation="确认无需保留后删除，或静音此提醒",
                        evidence=f"{repo.url}/branches" if repo.url else repo.full_name,
                        risk="低风险：仅残留分支提醒",
                        fingerprint=fp,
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
                            summary=f"{_short_repo(repo.full_name)} 已 {int(pushed_age)} 天无推送",
                            recommendation="标记为维护期（decide --action maintenance）或归档",
                            evidence=repo.url or repo.full_name,
                            risk="低风险：无活跃待办",
                            fingerprint=fp,
                        )
                    )

    if local and local.sync_gap is None:
        has_local_issue = (
            local.dirty_count > 0
            or local.untracked_count > 0
            or (local.ahead or 0) > 0
            or local.submodule_dirty > 0
            or local.submodule_drift > 0
        )
        if has_local_issue:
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
            if not _is_suppressed(item_key, repo.full_name, "local_unpushed_or_dirty", fp, decisions, now):
                parts: list[str] = []
                if local.dirty_count:
                    parts.append(f"未提交修改 {local.dirty_count} 项")
                if local.untracked_count:
                    parts.append(f"未跟踪文件 {local.untracked_count} 个")
                if (local.ahead or 0) > 0:
                    parts.append(f"未推送提交 {local.ahead} 个")
                if local.submodule_dirty:
                    parts.append(f"子模块脏状态 {local.submodule_dirty} 项")
                if local.submodule_drift:
                    parts.append(f"子模块指针漂移/未初始化 {local.submodule_drift} 项")
                urgent.append(
                    AttentionItem(
                        level="urgent",
                        item_key=item_key,
                        repo=repo.full_name,
                        kind="local_unpushed_or_dirty",
                        summary=f"{_short_repo(repo.full_name)} 本地工作区：{'，'.join(parts)}",
                        recommendation="回到本地检查 git status 并及时提交/推送",
                        evidence=local.local_path,
                        risk="高风险：本地改动未备份可能丢失",
                        fingerprint=fp,
                    )
                )

    return urgent, quick, gaps


def evaluate(
    repos: list[RepoFact],
    locals_map: dict[str, LocalFact],
    decisions: dict[str, Decision],
    config: Config,
    now: datetime,
    *,
    extra_gaps: list[str] | None = None,
) -> Brief:
    urgent: list[AttentionItem] = []
    quick: list[AttentionItem] = []
    silent_repos: list[str] = []
    restricted_quiet_count = 0
    gaps: list[str] = list(extra_gaps or ())

    for repo in sorted(repos, key=lambda r: r.full_name.lower()):
        local = locals_map.get(repo.full_name)
        r_urgent, r_quick, r_gaps = _evaluate_repo(repo, local, decisions, config, now)
        urgent.extend(r_urgent)
        quick.extend(r_quick)
        gaps.extend(r_gaps)
        if not r_urgent and not r_quick and not r_gaps:
            silent_repos.append(repo.full_name)
            if repo.mode == "restricted":
                restricted_quiet_count += 1

    return Brief(
        generated_at=format_utc(now),
        total_repos=len(repos),
        urgent=tuple(urgent),
        quick=tuple(quick),
        silent_repos=tuple(silent_repos),
        restricted_quiet_count=restricted_quiet_count,
        gaps=tuple(gaps),
    )


def format_brief_text(brief: Brief) -> str:
    if brief.is_quiet:
        return f"全部 {brief.total_repos} 个项目安静正常，无需你处理。"

    action_count = len(brief.urgent) + len(brief.quick)
    lines = [
        f"Project Hub · 只需关注 {action_count} 件事（其余 {len(brief.silent_repos)} 个项目安静正常）",
    ]
    if brief.urgent:
        lines.append("")
        lines.append(f"必须处理（{len(brief.urgent)}）")
        for item in brief.urgent:
            lines.append(f"- {item.summary}")
            lines.append(f"  建议：{item.recommendation}｜证据：{item.evidence}｜风险：{item.risk}")
    if brief.quick:
        lines.append("")
        lines.append(f"可顺手批复（{len(brief.quick)}）")
        for item in brief.quick:
            lines.append(f"- {item.summary}")
            lines.append(f"  建议：{item.recommendation}｜证据：{item.evidence}｜风险：{item.risk}")
    if brief.gaps:
        lines.append("")
        lines.append(f"覆盖缺口（{len(brief.gaps)}）")
        for gap in brief.gaps:
            lines.append(f"- {gap}")
    if brief.silent_repos:
        normal_quiet = len(brief.silent_repos) - brief.restricted_quiet_count
        detail_parts = []
        if normal_quiet > 0:
            detail_parts.append(f"{normal_quiet} 个常规仓无待办")
        if brief.restricted_quiet_count > 0:
            detail_parts.append(f"{brief.restricted_quiet_count} 个受限私人仓仅查元信息且均正常")
        detail = " + ".join(detail_parts) if detail_parts else f"{len(brief.silent_repos)} 个"
        lines.append("")
        lines.append(f"静默（{len(brief.silent_repos)}）：{detail}")
    return "\n".join(lines)


def brief_to_dict(brief: Brief) -> dict[str, object]:
    payload = asdict(brief)
    payload["is_quiet"] = brief.is_quiet
    return payload
