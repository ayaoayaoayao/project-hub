# GitHub 巡检与 Mac 归档

默认不启用。只需本地功能时直接看第 1 节。上线前确认所有仓库读者都获准查看别名、编号、状态和时间。仓库含外部协作者或计划原地公开时不要开启真实云端任务。

## 1. 先用本地归档

在长期保留的源码目录和 Python 3.10+ 虚拟环境中安装 requirements.txt。只同步 GitHub 产物时，本地账号仅需对本私有仓库的 Metadata 和 Actions 只读权限。用可信的 GitHub CLI 登录 github.com 并使用 macOS 钥匙串。不要把令牌写入命令行、脚本或 plist。

下例完全离线，使用临时私有目录，不影响正式归档。

```sh
demo="$(mktemp -d)"
cp examples/before.json examples/after.json "$demo/"
python -B archive.py --home "$demo" import "$demo/before.json"
python -B archive.py --home "$demo" import "$demo/after.json"
python -B archive.py --home "$demo" list
python -B archive.py --home "$demo" trends --days 30
printf '%s\n' "$demo/latest.html"
```

正式运行省略 `--home`。Mac 默认目录是 `~/Library/Application Support/project-hub/`，权限 0700，数据库和生成文件 0600。自定义目录应专供本程序，使用本地磁盘并避开共享、同步和代码目录。数据库不加密。自动更新的文件只有本程序标记的 latest.html 和 week.md。

```sh
private="$HOME/.config/project-hub"
python -B archive.py import "$private/run-01.json"
python -B archive.py scan "$private/overview.json"
python -B archive.py list
python -B archive.py board --source local --output "$private/local-01.html"
python -B archive.py export 1 "$private/evidence-01.json"
python -B archive.py backup "$private/backup-01.db"
```

按需使用以上命令。import 读取旧版 0.2 或 0.3 证据，scan 另行发起本地清单所授权的巡检。含本机路径的清单只在 Mac 使用。本地 Git 必须明确开启。同步任务不会重新扫描源仓或上报本地变更。每次导出使用新文件名。list 显示最近 50 个本机批次，export 的编号来自第一列。

## 2. 配置私有 GitHub 运行环境

1. 审核并将版本纳入默认分支 main，确认仓库私有、写入成员可信、主分支和工作流变更受保护。普通 CI 只跑虚构样例。真实采集工作流独立运行，不监听 push 或 PR。不要在未审阅的工作流上配置凭据。
2. 在 Settings → Environments 创建 `hub-scan`，部署分支只允许 main。私有仓库环境依赖 GitHub 套餐。若现有套餐无法隔离凭据或额度不足，保持关闭，使用本地模式。不要将环境密钥降级为普通仓库密钥。检查 Actions 用量和预算，避免自动付费。
3. 参照 examples/overview.json 准备独立云端清单，仅填授权仓库。每个仓库使用稳定、无敏感含义的别名。禁止 local_git、本机路径、真实显示名及个人视图。只用同一账号授权的仓库。第一次使用一个普通低敏仓库和一个仅查元数据的目标，检查结果后再扩大范围。
4. 在以下表格指定的位置配置变量与密钥。密钥仅在 GitHub 的安全输入框中填写，不发给智能体。清单必须是 JSON 对象原文。普通项目和受限项目同时存在时必须提供两份独立凭据。

| 位置 | 名称 | 用途 |
|---|---|---|
| 仓库 Actions 变量 | HUB_REPOSITORY_ID | 本项目仓库的数字 ID，可通过 `gh api repos/OWNER/NAME --jq .id` 获取。未匹配时所有巡检作业跳过 |
| 仓库 Actions 变量 | HUB_DAILY | 初期不设。手动试点完成后填 true 开启北京时间每天 08:17 的计划 |
| hub-scan 环境密钥 | HUB_TARGETS | 云端清单 JSON，不提交到仓库 |
| hub-scan 环境变量及密钥 | HUB_APP_CLIENT_ID 和 HUB_APP_KEY | 前者为 GitHub App Client ID，后者为其私钥。仅为普通项目安装，Metadata、Contents、Actions、Issues、Pull requests 均只读 |
| hub-scan 环境密钥 | HUB_READ | 无 App 时可选普通目标的细粒度只读令牌，权限与上行相同，此时不配置 APP 变量和密钥 |
| hub-scan 环境密钥 | HUB_METADATA | 仅选择 knowledge-base 及 private-backup 仓库的独立细粒度令牌，仅 Metadata 只读。没有此类目标时可省略 |

应用授权只勾选指定普通项目。受限类型仅保留身份、可见性、活动时间及可见的安全开关。无法读取的安全配置标记未知，不申请管理权限。GitHub 可能返回额外字段，投影在 runner 内执行。项目类型来自清单，工具不根据名字猜测。

5. 在 Actions → Project Hub daily → Run workflow 选择 main。检查 Summary 的时间、覆盖缺口及别名编号，不应出现标题、路径和仓库名。下载产物并核对只含 evidence.json。若没有工作流入口，确认该版本已进入默认分支。若任务跳过，先核对仓库可见性、分支和 ID。
6. 巡检成功后启用 HUB_DAILY。计划任务可能延迟或丢失。手机可在 GitHub 网页查看最新一轮 Summary。云端只比较仍能取得的最近一轮核心覆盖完整证据。核心缺口仍先上传有效快照，再让作业失败。出现 CI 失败等已确认风险，不等同于采集失败。无基准时不推断新增或恢复。

## 3. Mac 自动增量同步

将 OWNER/NAME 换成本私有运行仓库。先验证一次同步再安装。安装后首次加载、用户登录和每天 Mac 本地时间 09:17 会拉取新产物。不开机不执行，错过的记录在下次可用时补齐。只使用一个长期保存的检出目录及虚拟环境。

```sh
python -B archive.py sync OWNER/NAME
python -B archive.py list
python -B mac_sync.py install OWNER/NAME
open "$HOME/Library/Application Support/project-hub/latest.html"
```

每个归档目录仅用于一个云端来源。按 GitHub 产物编号去重。导入前核对私有仓库、主分支工作流、对应提交、调用方式和最新尝试，核对可用的 SHA-256 摘要。只在内存中读取一个不超过 4 MiB 的 evidence.json，拒绝个人报告、目录、未知字段与本地 Git 数据。不要把摘要校验当作签名认证。局部错误不会让其余文件失效。失败项下次重试。

标准输出为计数。0 表示命令成功，1 表示输入或存储失败，2 表示同步存在失败或可见的过期缺口，或本地采集与导入有核心缺口。后台不存原始日志，查看 list 中的最近同步时间和统计。没有新快照可能是定时任务尚未执行，请核对实际采集时间。过期产物被 GitHub 移除后可能无法发现。工作流申请保留 90 天，受仓库策略限制。不要依赖产物作为永久备份。

## 4. 看板、复盘与恢复

存在云端来源时默认显示云端快照，下方附最近本地巡检的 Git 状态及独立采集时间。云端与本地各自选择上一轮有效基准。最新一轮有缺口仍展示，避免旧结果冒充最新。所有趋势按实际存档时点计数。

```sh
python -B archive.py trends --source cloud --days 30
python -B archive.py projects --source cloud
python -B archive.py board --source cloud --output "$HOME/cloud-01.html"
```

projects 每行输出一个供私有 GitHub Projects 草稿使用的项目摘要，需人工审核后添加。工具不写 Projects、不授权 Gemini、不对外发送报告。对单个 PR 的合并资格仍需回原仓核实。

用 backup 创建 SQLite 一致副本，另存于可信加密介质。恢复时在新的 0700 目录中放置副本，命名为 project-hub.db 并设置 0600，用 `archive.py --home 新目录 list` 核对，再导出看板。不要覆盖现用数据库。同来源同秒的不同证据会拒绝覆盖，应单独保管并复核。

停用时关闭 HUB_DAILY，移除 HUB_REPOSITORY_ID 并撤销环境凭据，检查历史运行产物。移动源码或虚拟环境之前在原目录运行 `python -B mac_sync.py uninstall`，该操作不会删除归档。

参考 [GitHub Environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)、[计划任务](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) 和 [Actions 产物](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)。
