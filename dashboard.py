"""Render a standalone HTML dashboard from the sanitized overview."""

from base64 import b64encode
from hashlib import sha256
from html import escape

from reporting import (
    ACTION_LABELS,
    ATTENTION_LABELS,
    CAPABILITY_LABELS,
    FINDING_LABELS,
    GAP_LABELS,
    STAGE_LABELS,
    STATUS_LABELS,
    _format_observation,
    _list_numbers,
)


PROFILE_LABELS = {
    "open-source": "开源项目",
    "private-app": "私有应用",
    "knowledge-base": "知识库",
    "private-backup": "私有备份",
    "paired-core": "配对核心",
    "paired-private": "配对私有项目",
    "sandbox": "沙盒",
    "fork": "派生仓库",
    "public-resource": "公开资源",
}
VISIBILITY_LABELS = {key: STATUS_LABELS[key] for key in ("public", "private", "unknown")}

STYLE = """
:root {
  color-scheme: light;
  font: 16px/1.55 system-ui, "Noto Sans CJK SC", "Microsoft YaHei", sans-serif;
  color: #172933;
  background: #f4f7f7;
  --paper: #fff;
  --quiet: #435b65;
  --line: #d6e2e4;
  --accent: #075d55;
  --tint: #e5f1ee;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; }
a { color: var(--accent); text-underline-offset: .2em; }
:focus-visible { outline: 3px solid #1167a0; outline-offset: 3px; }
.wrap { width: min(76rem, 100%); margin: auto; padding: 0 clamp(1rem, 3vw, 2.5rem); }
header { background: var(--paper); border-bottom: 1px solid var(--line); }
header .wrap { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .5rem 2rem; }
nav { display: flex; flex-wrap: wrap; gap: .75rem 1.25rem; }
nav a { padding: .3rem 0; }
h1 { font-size: clamp(1.8rem, 4vw, 2.5rem); margin: .65rem 0; letter-spacing: -.02em; }
h2 { margin: 0 0 .5rem; font-size: 1.45rem; }
h3 { font-size: 1.1rem; margin: 0; overflow-wrap: anywhere; }
p { margin: .45rem 0; }
main.wrap { padding-bottom: 3rem; }
section { margin-top: 2rem; }
code, time { font-size: .94em; overflow-wrap: anywhere; }
.quiet { color: var(--quiet); }
.stats, .project-grid, .filters { display: grid; gap: .8rem; }
.stats { grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr)); }
.project-grid { list-style: none; padding: 0; grid-template-columns: repeat(auto-fit, minmax(min(100%, 29rem), 1fr)); }
.panel { background: var(--paper); border: 1px solid var(--line); border-radius: .75rem; padding: 1rem; }
.metric { display: flex; flex-direction: column; }
.metric strong { font-size: 1.6rem; color: var(--accent); line-height: 1.35; }
.task-list { display: grid; gap: .65rem; list-style: none; padding: 0; }
.task-list p { margin: .25rem 0 0; overflow-wrap: anywhere; }
.task-list strong { font-size: .9rem; }
.badge { display: inline-block; padding: .08rem .45rem; border-radius: .4rem; margin-right: .35rem; color: #174e46; background: var(--tint); }
.badge.P0, .badge.P1 { color: #7d2818; background: #fce9e2; }
.filters { grid-template-columns: repeat(auto-fit, minmax(min(100%, 11rem), 1fr)); }
label { display: grid; gap: .2rem; font-size: .9rem; }
input, select { width: 100%; padding: .5rem .6rem; color: inherit; background: var(--paper); border: 1px solid #788e94; border-radius: .35rem; font: inherit; }
.project-grid > li { scroll-margin-top: 1rem; }
.project-grid > li:target { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent); }
.project-meta { color: var(--quiet); font-size: .9rem; }
.project-meta span { display: inline-block; margin-right: .7rem; }
dl { display: grid; grid-template-columns: minmax(4.5rem, max-content) minmax(0, 1fr); gap: .3rem .65rem; margin: .7rem 0 0; font-size: .92rem; }
dt { color: var(--quiet); }
dd { margin: 0; overflow-wrap: anywhere; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
caption { text-align: left; padding-bottom: .55rem; color: var(--quiet); }
th, td { padding: .6rem .7rem; border-bottom: 1px solid var(--line); text-align: left; }
thead th { background: var(--tint); }
tr:last-child > * { border-bottom: 0; }
.gaps { margin: .75rem 0 0; padding-left: 1.45rem; }
.gaps li { margin: .3rem 0; overflow-wrap: anywhere; }
#coverage h3 { margin-top: 1rem; }
@media (max-width: 36rem) {
  nav { padding-bottom: .65rem; }
  th, td { padding: .5rem .4rem; }
}
"""

SCRIPT = """
const filters = document.getElementById('filters');
const [search, attention, visibility, profile] = filters.querySelectorAll('input, select');
const projects = Array.from(document.querySelectorAll('#project-list > li'));
const count = document.getElementById('project-count');
const empty = document.getElementById('project-empty');
function applyFilters() {
  const query = search.value.trim().toLowerCase();
  let visible = 0;
  for (const project of projects) {
    const data = project.dataset;
    project.hidden = !data.alias.toLowerCase().includes(query) ||
      (attention.value !== '' && data.attention !== attention.value) ||
      (visibility.value !== '' && data.visibility !== visibility.value) ||
      (profile.value !== '' && data.profile !== profile.value);
    if (!project.hidden) visible++;
  }
  count.textContent = `显示 ${visible} / ${projects.length} 个项目`;
  empty.hidden = visible > 0;
}
filters.addEventListener('input', applyFilters);
document.addEventListener('click', (event) => {
  const link = event.target.closest('a[href^="#project-"]');
  const target = link && document.getElementById(link.hash.slice(1));
  if (target && target.hidden) {
    for (const control of [search, attention, visibility, profile]) control.value = '';
    applyFilters();
  }
});
applyFilters();
filters.hidden = false;
"""


def _asset_hash(asset):
    return b64encode(sha256(asset.encode("utf-8")).digest()).decode("ascii")


def _project_link(alias):
    alias = escape(alias)
    return f'<a href="#project-{alias}"><code>{alias}</code></a>'


def _metric(label, value, detail):
    return (f'<div class="metric panel"><span>{escape(label)}</span><strong>{escape(str(value))}</strong>'
            f'<span class="quiet">{escape(detail)}</span></div>')


def _metrics(summary):
    pr = summary["coverage"]["pull_requests"]
    if pr["covered"]:
        candidates = len(summary["candidates"])
        detail = f"已覆盖 {pr['covered']} / {pr['expected']} 个目标 · 草稿 {len(summary['drafts'])} 个"
    else:
        candidates = "未知" if pr["expected"] else "—"
        detail = "开放 PR 与草稿数量未知" if pr["expected"] else "没有适用的 PR 检查目标"
    return "".join((
        _metric("项目", len(summary["projects"]), "纳入总览范围"),
        _metric("下一步动作", len(summary["next_actions"]), "包含策略指定或根据证据建议的动作"),
        _metric("待复核 PR", candidates, detail),
        _metric("未知检查", sum(map(len, summary["gaps"].values())), "按项目与检查组合计数"),
    ))


def _todo(summary):
    grouped = {}
    for finding in summary["findings"]:
        reasons = "、".join(FINDING_LABELS.get(reason, reason) for reason in finding["reasons"])
        priority = escape(finding["priority"])
        badge = f'<strong class="badge {priority}">{priority}</strong>'
        grouped.setdefault(finding["id"], []).append(f"<p>{badge}{escape(reasons)}</p>")
    for item in summary["next_actions"]:
        action = escape(ACTION_LABELS[item["action"]])
        grouped.setdefault(item["id"], []).append(f'<p class="quiet">下一步 · {action}</p>')
    if not grouped:
        return '<p class="quiet">现有证据未触发优先事项，暂无下一步动作。</p>'
    rows = (f'<li class="panel">{_project_link(alias)}{"".join(items)}</li>' for alias, items in grouped.items())
    return f'<ul class="task-list">{"".join(rows)}</ul>'


def _select(label, key, options):
    values = "".join(f'<option value="{escape(value)}">{escape(text)}</option>' for value, text in options.items())
    return f'<label>{label}<select name="{key}"><option value="">全部</option>{values}</select></label>'


def _filters():
    return "".join((
        '<div id="filters" class="filters panel" hidden>',
        '<label>搜索项目别名<input type="search" name="alias" autocomplete="off"></label>',
        _select("关注度", "attention", ATTENTION_LABELS),
        _select("实际可见性", "visibility", VISIBILITY_LABELS),
        _select("项目类型", "profile", PROFILE_LABELS),
        "</div>",
    ))


def _evidence_rows(project, coverage, gaps):
    alias = project["id"]
    observations = project["observations"]
    for capability in coverage:
        label = CAPABILITY_LABELS[capability]
        reason = gaps.get(capability, {}).get(alias)
        if capability in observations:
            value = observations[capability]
            status = "已核对" if capability == "metadata" else _format_observation(capability, value)
            if capability == "pull_requests" and value["fixtures"]:
                status += f"，演练 {_list_numbers(value['fixtures'])}"
            if reason:
                status += f"（{GAP_LABELS.get(reason, reason)}）"
        elif reason:
            status = f"未知（{GAP_LABELS.get(reason, reason)}）"
        elif capability in project["not_applicable"]:
            status = "不适用"
        else:
            continue
        yield f"<dt>{escape(label)}</dt><dd>{escape(status)}</dd>"


def _project_card(project, coverage, gaps):
    alias = escape(project["id"])
    attention = project["attention"]
    profile = project["profile"]
    visibility = project["observations"].get("visibility", "unknown")
    expected = VISIBILITY_LABELS[project["expected_visibility"]]
    actual = VISIBILITY_LABELS[visibility]
    meta = [PROFILE_LABELS[profile], ATTENTION_LABELS[attention], STAGE_LABELS[project["stage"]],
            f"实际{actual} / 预期{expected}" if visibility != "unknown" else f"实际可见性未知 / 预期{expected}"]
    if project.get("review_date"):
        meta.append(f"复核日 {project['review_date']}")
    details = "".join(_evidence_rows(project, coverage, gaps))
    observed = project["observed_at"]
    stamp = f'<time datetime="{escape(observed)}">{escape(observed)}</time>' if observed else "无采集记录"
    return (f'<li id="project-{alias}" class="panel" data-alias="{alias}" data-attention="{escape(attention)}" '
            f'data-visibility="{escape(visibility)}" data-profile="{escape(profile)}">'
            f'<h3>{alias}</h3><p class="project-meta">'
            + "".join(f"<span>{escape(item)}</span>" for item in meta)
            + f'</p><p class="project-meta">采集 · {stamp}</p>'
            + (f"<dl>{details}</dl>" if details else "") + "</li>")


def _coverage(summary):
    rows, gaps = [], []
    for capability, counts in summary["coverage"].items():
        label = escape(CAPABILITY_LABELS[capability])
        by_reason = {}
        for alias, reason in sorted(summary["gaps"].get(capability, {}).items()):
            by_reason.setdefault(reason, []).append(_project_link(alias))
        for reason, links in sorted(by_reason.items()):
            gaps.append(f'<li>{label} · {escape(GAP_LABELS.get(reason, reason))} · {"、".join(links)}</li>')
        expected, covered = counts["expected"], counts["covered"]
        values = (f"{covered} / {expected}", expected - covered, counts["disabled"], counts["not_applicable"])
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in values)
        rows.append(f'<tr><th scope="row">{label}</th>{cells}</tr>')
    gaps_html = f'<ul class="gaps">{"".join(gaps)}</ul>' if gaps else '<p class="quiet">适用且已启用的检查没有覆盖缺口。</p>'
    return f'''<div class="panel table-wrap" tabindex="0" role="region" aria-label="检查覆盖表">
      <table><caption>覆盖按适用且已启用的检查统计</caption>
        <thead><tr><th scope="col">检查</th><th scope="col">已覆盖 / 应覆盖</th><th scope="col">未知</th>
          <th scope="col">未启用</th><th scope="col">不适用</th></tr></thead>
        <tbody>{"".join(rows)}</tbody></table>
    </div>
    <h3>覆盖缺口</h3>{gaps_html}'''


def render(summary):
    """Return an offline dashboard with HTML-escaped evidence and fixed, hashed assets."""
    style_src, script_src = (f"'sha256-{_asset_hash(asset)}'" for asset in (STYLE, SCRIPT))
    policy = (f"default-src 'none'; style-src {style_src}; script-src {script_src}; "
              "base-uri 'none'; form-action 'none'")
    reference = escape(summary["reference_at"])
    cards = "".join(_project_card(project, summary["coverage"], summary["gaps"]) for project in summary["projects"])
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<title>项目总览</title>
<style>{STYLE}</style>
</head>
<body>
<header><div class="wrap"><h1>项目总览</h1><nav aria-label="总览导航">
  <a href="#todo">优先事项</a><a href="#projects">所有项目</a><a href="#coverage">覆盖与缺口</a>
</nav></div></header>
<main class="wrap">
  <section aria-labelledby="summary-title">
    <h2 id="summary-title">摘要</h2>
    <p class="quiet">基准时间 <time datetime="{reference}">{reference}</time></p>
    <div class="stats">{_metrics(summary)}</div>
  </section>
  <section id="todo" aria-labelledby="todo-title">
    <h2 id="todo-title">优先事项与下一步</h2>{_todo(summary)}
  </section>
  <section id="projects" aria-labelledby="projects-title">
    <h2 id="projects-title">所有项目</h2>{_filters()}
    <p id="project-count" class="quiet" role="status">共 {len(summary['projects'])} 个项目</p>
    <p id="project-empty" class="quiet"{' hidden' if cards else ''}>没有匹配的项目。</p>
    <ul id="project-list" class="project-grid">{cards}</ul>
  </section>
  <section id="coverage" aria-labelledby="coverage-title">
    <h2 id="coverage-title">覆盖与缺口</h2>{_coverage(summary)}
  </section>
</main>
<script>{SCRIPT}</script>
</body>
</html>
'''
