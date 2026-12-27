# Project Hub v2 · 注意力防火墙

Project Hub 是面向个人 GitHub 与本地仓库的**只读注意力防火墙（Attention Firewall）**：默认静音，只把真正需要你拍板的异常与收尾项推到眼前。

- **零第三方运行时依赖**：仅使用 Python 3.10+ 标准库与已登录的 `gh` CLI。
- **两步远端采集**：1 次 REST 发现 + 批量 GraphQL 查询（每批 20 仓），仅在 `statusCheckRollup` 返回 `FORBIDDEN` 时对该仓回退 Actions REST 查询。
- **结构级隐私隔离**：`restricted_repos` 永远不会进入 GraphQL 详情查询，仅保留元信息（可见性、推送时间、开放计数）。
- **并发本地检查**：只读并发扫描本地 Git 工作区与子模块状态（未提交、未跟踪、未推送、子模块脏状态或指针漂移）。
- **决策记忆与降噪**：SQLite 五张关系表 + 追加写 `decisions.tsv`，支持 `snooze` / `mute` / `ack` / `maintenance`；预期私有仓意外公开**不可静音**。

## 架构（高内聚、低耦合）

```mermaid
flowchart TD
    CLI["hub/cli.py (薄编排壳)"]
    CLI --> RG["hub/remote_github.py"]
    CLI --> LG["hub/local_git.py"]
    CLI --> ST["hub/store.py"]
    CLI --> TR["hub/triage.py (纯函数)"]
    RG --> M["hub/models.py"]
    LG --> M
    ST --> M
    TR --> M
```

四个核心模块彼此**零互相 `import`**，仅依赖 `hub/models.py` 中的不可变数据模型。

## 快速开始

不需要配置文件也可直接运行（默认数据目录为 `~/.local/share/project-hub`）：

```sh
python3 -B -m hub brief --sync
```

如需指定本地代码根目录、受限仓或阈值，在**仓库外**准备配置文件（参照 [examples/config.json](examples/config.json)）：

```sh
python3 -B -m hub brief --sync --config ~/.config/project-hub/config.json
```

常用命令（全部支持 `--json` 供脚本或 AI 智能体消费）：

```sh
python3 -B -m hub sync [--no-local]
python3 -B -m hub brief [--sync] [--no-local] [--json]
python3 -B -m hub snooze <target> --days 7 --reason "waiting"
python3 -B -m hub mute <target> --reason "archive candidate"
python3 -B -m hub unmute <target>
python3 -B -m hub decide <target> --action maintenance --reason "stable"
python3 -B -m hub stats --days 30 [--json]
python3 -B -m hub backup /path/outside/repo/project-hub-backup.db
```

退出码：`0` 正常，`1` 参数/配置/存储错误，`2` 存在未覆盖的采集缺口。

## 跨端 Skill

[skills/project-hub-brief/SKILL.md](skills/project-hub-brief/SKILL.md) 提供可直接复用的只读简报规约（支持 Antigravity、Claude Code、Codex）：无事停线静音，有事给出可单条拍板的建议、证据链接与风险提示；所有写操作必须经用户明确确认。

## 本地检查

```sh
python3 -B -m unittest -v
ruff check --select F,E9 .
```

## 文档

- [架构决策记录 ADR 0005](docs/decisions/0005-attention-firewall.md)
- [当前状态](docs/STATUS.md)
- [安全边界](SECURITY.md)
- [更新记录](CHANGELOG.md)
