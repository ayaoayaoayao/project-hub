# 更新记录

## 2.0.0-rc.1（注意力防火墙重构）

- 移除旧版 v1 多代契约（0.1–0.5）、手写 HTML/Markdown 报表器、冗余校验层与 `jsonschema` 运行时依赖，仅保留 Python 3.10+ 标准库。
- 按高内聚、低耦合拆分 `hub/` 五个核心模块（`models`、`remote_github`、`local_git`、`store`、`triage`）及薄壳 `cli`；四个业务模块之间零互相 `import`。
- 采集层采用 1 次 REST 发现 + 批量 GraphQL 查询（每批 20 仓），并在 `statusCheckRollup` 返回 `FORBIDDEN` 时定向回退 Actions REST 查询。受限仓在结构上排除出 GraphQL 详情查询。
- 本地 Git 检查改为并发只读扫描，兼容并检测 Git 子模块脏状态与指针漂移。
- 存储层升级为五张正规 SQLite 关系表（`runs`、`repos`、`work_items`、`local_state`、`decisions`），支持追加写 `decisions.tsv`、历史统计查询和独占创建在线备份。
- 新增纯函数降噪引擎 `hub/triage.py` 与跨端只读简报技能 `skills/project-hub-brief/SKILL.md`。

## 1.0.0-rc.1

- 历史版本：只读总览、离线看板、历史对比与交接（已由 v2 替代）。

## 0.2.0

- 历史版本：只读 PR 分流与离线重放。
