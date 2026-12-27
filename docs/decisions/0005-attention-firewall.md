# ADR 0005 · Project Hub v2 注意力防火墙

## 决策

Project Hub 的核心目标从“全量体检报表”收敛为**保护个人注意力的降噪系统（Attention Firewall）**：

1. **做减法、零运行时依赖**：仅使用 Python 3.10+ 标准库，通过 `pyproject.toml` 提供 `project-hub` 可安装 CLI，删除旧版多代契约、手写 HTML 渲染器、Actions ZIP 搬运链与重复校验层。
2. **高内聚、低耦合**：`project_hub/remote_github.py`、`local_git.py`、`store.py`、`triage.py` 四个核心模块互不 `import`，统一只依赖不可变数据模型 `models.py`（由 CI 中的 AST 测试强约束）；只有薄壳 `cli.py` 负责编排。
3. **两步采集与结构隔离**：1 次 REST 发现加批量 GraphQL 查询（每批 20 仓），仅在 `statusCheckRollup` 返回 `FORBIDDEN` 时对该仓回退 Actions REST 查询。受限仓在代码结构上被排除出 GraphQL 详情查询，仅保留元数据。
4. **并发本地检查与子模块兼容**：只读并发扫描本地 Git 工作区与子模块状态（不再因含子模块而直接拒绝检查）。
5. **默认静音与决策记忆**：SQLite 五张关系表存储当前状态、历史运行与人工决策（`snooze` / `mute` / `ack` / `maintenance`），并在完整发现后自动清理已归档或已删除的幽灵仓库记录，同时追加只读审计账本 `decisions.tsv`。预期私有仓意外变为公开不可静音。

## 取舍

- 放弃旧版 0.1–0.5 JSON 契约与离线 HTML 看板；需要可视化或自由统计时，基于 `stats --json`、`brief --json` 或只读 SQLite 按需生成。
- 不内置后台守护进程或自动写操作；定时触发可通过任意外部调度器或 `skills/project-hub-brief/SKILL.md` 完成。
