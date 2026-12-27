# 安全与私有数据

Project Hub 严格遵循**只读核对**与**运行数据物理隔离**：

- 配置文件、SQLite 数据库（`project-hub.db`）、决策账本（`decisions.tsv`）与备份文件必须放在仓库工作树外。CLI 会主动拒绝位于仓库内部的 `--config`、`--home`、`init --output` 和 `backup` 输出路径。
- 私密数据目录按 `0700` 创建，配置文件、数据库、账本与备份文件按 `0600` 创建；`init`（未传 `--force`）与 `backup` 使用独占创建（`O_EXCL`），拒绝覆盖现有文件或符号链接。
- `restricted_repos` 在 `project_hub/remote_github.py` 中被结构性排除出 GraphQL 详情查询，仅保留仓库发现接口返回的元信息，不读取标题、正文、分支名或提交细节。
- `expected_private`（默认自动包含 `restricted_repos`）仓库若意外变为公开，`visibility_drift` 告警无法被 `mute`、`snooze` 或 `maintenance` 静音。
- 只读本地 Git 检查禁用 hooks、fsmonitor、网络协议、懒拉取及全局/系统配置，避免触发不可信仓库脚本；对子模块仅执行非递归只读状态检查。
- 外部标题、分支名、作者名与错误输出均视为不可信数据；决策目标键（`target`）在边界拒绝控制字符、空白、`..` 与查询/命令元字符；`decisions.tsv` 写入时过滤换行与制表符，并对 `=`、`+`、`-`、`@` 开头单元格加单引号前缀以防表格公式注入。
- 所有本地写入命令（`init`、`snooze`、`mute`、`unmute`、`decide`、`backup`）均支持 `--dry-run` 零落盘预检，方便人与智能体先验证再写入。
- 调试开关 `-v` / `--verbose` 仅向 `stderr` 输出脱敏后的 JSONL 诊断事件（计数、耗时与错误分类码），不写盘生成日志文件，不打印令牌、原始响应、私有仓名称或标题。
- 仓库只访问 GitHub 读取接口，不执行自动合并、关闭 PR、删分支、推送或扩权。所有写操作必须由使用者在明确确认后自行或授权执行。
- 发现安全问题请优先通过 GitHub 平台提供的私密安全报告通道联系维护者。
