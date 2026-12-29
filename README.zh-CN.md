# Project Brief · 项目决策简报

**面向个人 GitHub 与本地 Git 仓库的只读「注意力防火墙（Attention Firewall）」。**

[English](README.md) | 简体中文

当你同时维护十几个仓库并使用多个 AI 编程工具时，真正的稀缺资源不是写代码的速度，而是**人的注意力**。Project Brief 放弃冗长的全量体检报表：平时保持静音，只在真正出现需要你拍板的风险或收尾项时给出单条可决策简报。

## 核心特性

- **零第三方运行时依赖**：仅需 Python 3.10+ 标准库与已登录的 [`gh`](https://cli.github.com/) CLI。
- **只读远端采集**：REST 仓库发现、批量 GraphQL 查询（每批 20 仓）和最多 3 页个人公开事件补查；仅当 `statusCheckRollup` 返回 `FORBIDDEN` 时对该仓定向回退 Actions REST 查询。
- **结构级隐私隔离**：`restricted_repos` 在代码结构上被排除出 GraphQL 详情查询，仅保留可见性、推送时间与开放计数，不读取标题与正文。预期私有仓意外变为公开会触发**不可静音**的 `visibility_drift` 告警。
- **并发本地 Git 检查（兼容子模块）**：只读并发检测未提交修改、未跟踪文件、未推送提交以及 Git 子模块脏状态/指针漂移，禁用 hooks、fsmonitor 与网络协议。
- **决策记忆**：五张正规 SQLite 关系表 + 追加写 `decisions.tsv`，支持 `snooze`、`mute`、`ack` 与 `maintenance`；到期或状态变化时自动重新唤醒。
- **严格高内聚、低耦合**：四个核心业务模块（`remote_github`、`local_git`、`store`、`triage`）彼此零互相 `import`，统一只依赖 `models.py`，并由 CI 中的 AST 测试永久守卫。

## 快速开始

环境要求：Python 3.10+、`git` 与已登录的 `gh`（`gh auth status`）。

```sh
# 推荐用 pipx 或 uv 安装
pipx install .
# 或：uv tool install .
# 或：pip install -e .

# 1. 环境体检
project-hub doctor

# 2. 零配置直接运行（中文输出）
project-hub brief --sync --lang zh

# 3. 生成仓库外初始配置（默认 ~/.config/project-hub/config.json，启动时自动发现）
project-hub init
```

也可直接从源码运行：`python3 -B -m project_hub brief --sync --lang zh`。

配置模板见 [examples/config.json](examples/config.json)，支持通过 `$PROJECT_HUB_CONFIG` / `$PROJECT_HUB_HOME` 或 `--config` / `--home` 指定仓库外路径。

没有可用上游分支时，本地检查会找出当前提交历史中未出现在本机 `origin` 记录里的提交。巡检不执行 fetch，远端记录过旧可能导致误差。仅检查已匹配 GitHub 普通仓库的本地目录，纯本地项目不在范围内。

本地巡检只看当前工作区和当前提交。切换分支后，简报安静也不能证明其他分支已推送。自动匹配的目录上次有未处理工作、这次却无法访问时，只要原根目录仍在配置中，就会提示 `local_unavailable`。恢复目录后重新同步即可。若已迁移项目，可用 `repo_overrides.local_path` 指定新位置。

## 新私有仓库的公开告警

每次同步都会按 GitHub 仓库 ID 在本地记住见过的私有仓库。以后即使改名或暂时失去访问权限，只要再次看到同一仓库处于公开状态，简报就会持续发出紧急告警 `visibility_drift`。

首次同步时，请逐个核实现有公开仓库。此后每个新发现的公开仓库都会出现在待确认列表（`public_review`），即使它在两次巡检之间创建并公开。若已有紧急告警，只显示紧急告警。两种提醒都不能静音。确认后，同一仓库改名无需重复确认，同名新仓库则需要重新确认。

个人账号请保持 `owner` 为空，沿用同一个 Project Brief 数据目录，并确保只读凭据能访问新仓库。未纳入巡检的仓库（默认包括归档仓库）和两次巡检之间短暂的可见性变化可能漏报。

若确实是主动公开，先在 GitHub 核实，再运行 `project-hub brief --sync --json`，用本次告警的目标和指纹确认：

```sh
project-hub decide 'example/app#visibility' --action confirm-public --fingerprint '<fingerprint>' --reason '确认主动开源'
```

确认只记在本地，不修改 GitHub。下次同步看到它转回私有后会重新保护。`expected_private` 和 `restricted_repos` 的显式保护不能通过此操作解除。

配置过的保护规则会绑定到仓库 ID。只要原规则仍在配置中，仓库改名后仍受保护。受保护仓库不可见时会报告 `protected_repo_missing`。请核实账号权限、改名或转移情况，再按需更新配置。升级前请备份，首次运行会为旧数据库增加一列，让缓存简报保留同步时的覆盖缺口。

### 如何核实两次巡检之间的公开记录

同一次 `sync` 或 `brief --sync` 会自动补查仓库所有者的公开事件流，按本次巡检的仓库 ID 匹配，仅记录公开事件 ID 及时间信息。确认只覆盖当时已看到的事件，迟到的新事件仍会提醒。无需另建定时任务。缓存简报不联网。

- **仍然公开**时，事件证据并入 `visibility_drift`，不重复提醒。
- **已恢复私有**时，`past_exposure` 会提示曾经公开及最近一次公开的 UTC 时间。核查个人安全日志和当时可见的内容，必要时轮换密钥。确认已审阅后，使用简报中的目标和指纹记录 `ack`。普通静音无效，后续新事件会再次提醒。
- **接口失败或读满 300 条**时，报告覆盖缺口并返回退出码 2，继续检查仓库当前状态。账号活动流可能缺少其他人操作或已转回私有的记录。

```sh
project-hub decide 'example/app#publication' --action ack --fingerprint '<fingerprint>' --reason '已核实安全日志和暴露范围'
```

下表用于区分证据。程序只提取 `PublicEvent`，个人安全日志按需人工查看。

| GitHub 记录 | 可以判断什么 | 不能判断什么 |
|---|---|---|
| `PublicEvent` | 仓库曾从私有变为公开，可按 `repo.id`、`actor.login` 和 `created_at` 核实仓库、操作者与时间 | 是否仍公开、是否有人下载过代码 |
| `CreateEvent` | `payload.ref_type` 为 `repository` 时代表创建仓库，另两种取值为分支和标签 | 不能据此认定私有转公开 |
| `PushEvent`、`ForkEvent` | 分别记录推送与派生仓库 | 不能据此认定可见性曾发生变化 |
| 个人安全日志 `repo.access` | 仓库可见性曾发生变化，需核对操作详情和先后顺序 | 仅凭事件名不能判断变化方向 |

[GitHub 事件类型](https://docs.github.com/en/rest/using-the-rest-api/github-event-types)中的 `public` 字段表示事件本身是否公开。[用户公开事件流](https://docs.github.com/en/rest/activity/events#list-public-events-for-a-user)只保留最近 30 天内最多 300 条事件，可能延迟 30 秒至 6 小时。查不到记录不能排除短暂公开。

如需追溯，在 GitHub 的 Settings → Security log 中用 `repo:OWNER/REPO` 筛选，检查最近 90 天的 [repo.access](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/security-log-events#repo) 记录。参见[个人安全日志说明](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/reviewing-your-security-log)。

## 常用命令

`--config`、`--home`、`--lang {en,zh}`、`--json`（出错时同样返回结构化可恢复 JSON）、`-v`/`--verbose`（向 `stderr` 输出脱敏 JSONL 诊断事件，不写盘）均支持放在子命令之前或之后：

```sh
project-hub init [--output PATH] [--dry-run]             # 生成仓库外初始配置（0600）
project-hub doctor                                       # 检查 Python / gh / git / 配置 / 数据库
project-hub schema [--command NAME]                      # 运行时自省：输出完整 CLI/配置/表结构契约 JSON
project-hub sync [--no-local]                            # 同步远端与本地状态到 SQLite
project-hub brief [--sync] [--no-local] [--level all|urgent|quick] # 输出默认静音的注意力简报（JSON 含 next_actions）
project-hub snooze <target> --days 7 [--dry-run]         # 暂缓提醒（到期或状态变化自动唤醒）
project-hub mute <target> [--dry-run]                    # 静音非安全类提醒
project-hub unmute <target> [--dry-run]                  # 取消静音或暂缓
project-hub decide <target> --action <...> [--dry-run]   # 记录 ack / maintenance / mute / snooze / confirm-public
project-hub decisions                                    # 查看当前生效中的所有决策
project-hub stats --days 30                              # 查询历史活跃度、收尾数、CI 失败与本地未推
project-hub backup /path/outside/repo/bak.db [--dry-run] # 创建一致性 SQLite 备份（独占写入 0600）
```

退出码：`0` 正常，`1` 参数/配置/目标/存储错误（传 `--json` 时返回结构化错误码与 `next_command`），`2` 存在采集缺口（未认证、分页截断、详情不可用或尚未同步）。随时可用 `project-hub schema` 查看实时契约，或阅读 [数据字典](docs/DATA_DICTIONARY.md)。

## 跨端 Agent Skill · 厨师长三件套

让 Antigravity、Claude Code 或 Codex 直接读取仓库中已提交的 Skill。三者对 GitHub 均只读，由你决定后续操作。

| Skill | 适用场景 |
| --- | --- |
| [brief 巡检](skills/project-hub-brief/SKILL.md) | 跨仓检查，无事一句话，有事列出建议、证据、风险和覆盖缺口。 |
| [recall 续接](skills/project-hub-recall/SKILL.md) | 重拾一个项目，默认回看近 14 天，梳理线索和踩过的坑，只给一个可验证的下一步。 |
| [correct 复盘固化](skills/project-hub-correct/SKILL.md) | 默认回看指定仓库近 30 天的记录，同类问题独立出现至少两次才提出预防方案，等待批准。 |

`recall` 和 `correct` 仅作为 Agent 工作流提供，无需新增 CLI 命令。两者复用现有缓存，不触发同步，查阅项目历史前先核对受限仓库配置。

需要修复时，按[变更交接说明](skills/change-handoff.md)限定授权范围。你可以先让独立开发会话只生成本地差异，审阅后再授权提 PR。改动生效后，回到原环境复查问题。Project Brief 不会自动启动开发会话或授予写权限。

在 Mac 或 Linux 上可用[单次巡检脚本](skills/project-hub-brief/SKILL.md#optional-scheduled-check-in)过滤重复提醒，回复时按编号重新核对。脚本需要 CLI 输出 `source=live`，定时触发和通知通道由运行环境配置。

## Mac 单一定时任务

如果已有本机智能体在调度巡检，请沿用它，避免重复安装。也可从固定位置的可信版本目录安装一个用户级 [LaunchAgent](skills/project-hub-brief/mac_timer.py)，无需 sudo。需要 Python 3.10+、Git 和已在该 Mac 登录的 gh。先备份旧数据库，在仓库外的配置中设置 `local_roots` 或 `repo_overrides`，检查 `owner`、只读凭据的可见范围和受限名单。

```sh
python3 -B skills/project-hub-brief/mac_timer.py install
python3 -B -m project_hub brief --lang zh
```

安装会用定时任务的环境运行 doctor，成功后立即巡检一次，之后每小时运行。等首次巡检结束再查看缓存简报，核对 `brief --json` 的 `local_checkouts`。请允许系统通知。通知只显示通用提示，处理或确认需另行操作。睡眠、退出登录或网络不可用时无法保证准点检查。更换目录或升级之前运行 `python3 -B skills/project-hub-brief/mac_timer.py uninstall`，保留本地配置和历史。

任务复用本机 gh 登录，不会把临时 `GH_TOKEN` 写入 plist，也不会自动缩小现有凭据的权限。建议使用只读账号或专用凭据。请勿将检查脚本放在他人可修改的目录。

## 安全、贡献与许可

- 数据字典：[docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md)
- 安全边界：[SECURITY.md](SECURITY.md) 与 [docs/decisions/](docs/decisions/)
- 贡献指南：[CONTRIBUTING.md](CONTRIBUTING.md)
- 开源协议：[MIT License](LICENSE)
