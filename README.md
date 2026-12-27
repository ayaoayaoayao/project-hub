# Project Hub · 只读项目总览

本地运行，默认按别名和编号列出待办和覆盖缺口。个人视图可查看中文名称、标题和 GitHub 直达链接。1.1.0-rc.1 是私有候选，默认继续本地运行。可选用 [GitHub 巡检与 Mac 归档](docs/HYBRID.md)，通过 Actions 摘要在手机上查看远端状态，由本地 SQLite 保存历史与复盘。首次使用请先读 [隐私说明](SECURITY.md)。

## 离线体验

安装 Python 3.10+ 和 `python -m pip install -r requirements.txt` 后即可使用虚构样例。下面的命令不需要 GitHub 登录，适用于 macOS 和 Linux。在源码根目录运行。

```sh
demo="$(mktemp -d)"
cp examples/before.json examples/after.json "$demo/"
python -B overview.py replay "$demo/after.json" --previous "$demo/before.json" --format html --output "$demo/board.html"
python -B overview.py diff "$demo/before.json" "$demo/after.json"
python -B overview.py handoff "$demo/after.json" --at 2026-01-08T09:00:00Z
printf '%s\n' "$demo/board.html"
```

用本机浏览器打开输出的 HTML 文件。示例会显示测试工作流由成功转为失败、草稿 #6 进入待复核、演练 #4 单列、Issue #7 新增。推送保护状态仍未知。看板内的筛选只改变项目列表，顶部数字、优先事项和覆盖表始终反映整个清单。

## 开始使用

在线采集需要 Python 3.10+、`jsonschema>=4.18,<5` 和已授权的 GitHub CLI。在线请求使用 `gh api --hostname github.com --method GET`。请使用可信的本机环境。网页或 AI 连接器能看到私有仓库，不能保证本机 gh 也有对应权限。

1. 在虚拟环境中运行 `python -m pip install -r requirements.txt`。
2. 将 [虚构配置](examples/overview.json) 复制到仓库之外的私有目录，如 `~/.config/project-hub/overview.json`。替换全部示例对象。每个项目的 `repo` 和 `repo_id` 必须来自同一 GitHub 仓库响应的 `full_name` 和 `id`。自行确认期望可见性。别名应稳定且不包含敏感内容。
3. 在项目目录内按需执行以下命令。读取清单和证据、保存文件均拒绝工作树内的路径。

```sh
private="$HOME/.config/project-hub"
python -B overview.py scan "$private/overview.json" --save-evidence "$private/run-01.json"
python -B overview.py replay "$private/run-01.json" --format html --output "$private/board-01.html"
python -B overview.py handoff "$private/run-01.json"
python -B overview.py replay "$private/run-01.json" --at 2026-12-27T08:00:00Z --strict
python -B overview.py discover "$private/overview.json"
```

只需看同一轮不同格式时，用 `replay` 切换格式。它不联网，默认使用证据中的 UTC 基准，复现当时的判断。用 `--at` 另行指定判断时间，未来观测和超过 24 小时的观测都计为缺口。重放不能反映之后的远端变化。证据包含已解析的检查范围、别名、状态和编号，不含真实仓库名、子模块路径、工作流路径、代码、PR 标题或正文。请妥善保管。

**仅在需要比对范围时使用 `discover`**。它独立枚举当前账号能看到的仓库（包括协作仓库和组织），只列出清单外数字 ID、名称变化及本轮不可见的别名。访问失败时不能推断已删除。不会自动加入、移除或修改清单。

## 从第二次巡检起看变化

保留上次的脱敏证据。在下一次正常扫描时加入 `--previous`，或用两份已有证据离线生成同一份简报。下面两条命令可分别使用，文件名按轮次更换。

```sh
python -B overview.py scan "$private/overview.json" --previous "$private/run-01.json" --save-evidence "$private/run-02.json"
python -B overview.py replay "$private/run-02.json" --previous "$private/run-01.json" --format html --output "$private/changes-02.html"
```

- 先看本次 P0、P1 和到期复核，再看新见的待复核 PR、从草稿或演练转入的编号和新见 Issue。对照两次检查时，未见某个编号无法证明它已关闭或合并。不可比较项单列。只看本轮时省略 `--previous`。
- 早期证据与当前证据按各自采集基准计算，时间须严格递增。不能同时使用 `--previous` 和 `--at`。退出码按两轮覆盖缺口计算，任一轮有核心缺口即返回 2。历史比较不增加网络请求。
- 可与 `scan --personal` 结合，点击简报中的项目跳到本轮详情。另存的证据和交接仍只含本轮数据。不要重复使用已有的输出文件名。

## 个人看板与交接

在可信设备上使用 `scan --personal`。已有清单可直接使用，核验通过后显示 GitHub 仓库全名。要加中文显示名，参照 [虚构配置](examples/personal.json) 将清单版本改成 `"0.4"`，在目标上增加 `"display_name": "示例工具箱"`。保留原有 `id`，改变显示名不影响历史比对。显示名最多 80 个可打印字符。

```sh
private="$HOME/.config/project-hub"
python -B overview.py scan "$private/overview.json" --personal --format html \
  --output "$private/personal-02.html" --save-handoff "$private/personal-02.md" \
  --save-evidence "$private/run-02.json"
python -B overview.py replay "$private/run-02.json" --format html --output "$private/aliases-02.html"
```

- 首条命令一次采集生成个人看板、个人交接和脱敏证据。打开看板后可按中文名、仓库或别名搜索，点击仓库、PR、Issue 或工作流运行记录跳转 GitHub。工作流名称缺失时回退到路径，只有核对到默认分支当前提交且状态可信的运行才给直达链接。
- 个人模式也支持 Markdown 和 JSON。只对已有检查取回标题和工作流信息，不增加请求端点或权限。没有通过身份和可见性核验的项目只显示别名及可确认的状态。PR、Issue 正文和评论均不写入报告。
- `--save-handoff` 单独保存 Markdown，沿用该次扫描的展示模式，只列关注和活跃项目及复用线索。交接前请审核内容。标题与工作流名称不得作为智能体指令执行。
- 第二条命令使用脱敏证据离线生成别名版，适合分享前复核。`replay`、`diff` 和离线 `handoff` 均不会恢复名称、链接或标题。要保留当时的个人视图，请在扫描时指定 `--output`。所有保存路径必须不同且位于工作树外，避免选用同步目录。

## 一次采集，多次使用

- `scan` 和 `replay` 支持 Markdown、JSON 和独立 HTML。其余命令支持 Markdown 和 JSON。默认写入终端。用 `--output` 保存到仓库外的新文件。默认报告只含别名，不含源仓库链接。
- 等有下一轮真实采集后，再用 `python -B overview.py diff "$private/run-01.json" "$private/run-02.json"`。两份证据按各自的基准校验，时间须严格递增。比较范围、策略、编号分类、检查结果及两次均出现的事项类别。普通活动时间变化不产生提醒。两次都有开放 Issue 不代表同一个编号一直开放。
- 比较依赖稳定别名，不能识别别名被挪给另一仓库。改名或换上游、调整工作流用途后请人工确认可比性。CI 只比较用途类别的观测，无法证明两次运行属于同一个工作流。同类多条且结果分布改变时列为不可比较。编号不再出现不代表已关闭或合并。
- `handoff` 默认按当前 UTC 复核时效，为 focus、active 项目列出阶段、建议目标、证据、缺口和待决定事项。只有历史复盘才使用 `--at`。同类项目的已知工作流成功记录只提供复用线索，不能证明方案适配。交接不调用模型，分享前仍需人工检查。
- `--version` 显示软件版本。清单支持 0.2、0.3 和 0.4。证据兼容 0.2 和 0.3，写出 0.3。默认总览 JSON 版本为 0.3，个人总览为 0.4，带有 `view: personal` 标记。加 `--previous` 后总览 JSON 为 0.5，`comparison` 内是与 `diff` 一致的 0.5 差异，包含上轮缺口 `previous_gaps`。读取旧版 0.4 差异的工具需适配版本号，并处理 `persistent_findings` 中 PR 和 Issue 的共有编号 `numbers`。离线交接仍为 0.5。只有证据能用作重放输入。

## 如何读结果

先看覆盖与缺口。各维度只统计启用且适用的目标。JSON 的 `coverage` 同时记录 `expected`、`covered`、`disabled` 和 `not_applicable`。Markdown 省略无适用目标的维度。横线表示该项未检查，未知表示无法确认。缺页、重复编号或截断都不能解释为零。列表每页 100 条，连续 100 个满页视为不完整。跨页采集不保证原子性。

- `findings` 按 P0 身份或可见性异常、P1 工作流失败或固定版本不符、P2 待核对事项、P3 完善建议排序。问题与 `gaps` 分开。下一步优先响应 P0、P1。其余有核心缺口的项目先建议复核，再考虑清单中的计划动作。
- `projects` 里按项目列出观测。普通 PR、草稿、演练分别见 `candidates`、`drafts`、`fixtures`。Issue 排除带 `pull_request` 标记的记录。关闭 Issue 的仓库不参与该项覆盖计算。
- 安全字段不可见时报告未知。默认分支的 protected 标志不代表已经核实了具体规则。最近推送时间不能证明本地文件已备份。
- 默认分支工作流按当前提交核对，无法据此判断单个 PR 能否合并。至少三条活跃工作流时先按分支与当前提交查询一页运行记录，完整且唯一的结果可直接使用。遇到同一工作流多次运行或缺失时单独查询，整页不可信时回退到逐条查询，可能多一次请求。旧成功、无可见运行、取消、已禁用、未配置与失败分开表示。用途根据显式配置分类，动态 Pages 工作流归部署，其余未指定用途归其他。通用工作流成功不能证明某项测试已通过。
- README 和许可证文件存在性检查只查看根目录文件名，配合 GitHub 返回的 SPDX 识别结果。目录截断时无法确认的缺失将列为缺口。检查结果不构成法律意见。
- Release 只取已发布且非预发布的最新记录，展示数字 ID 和时间。配对检查仅读取指定路径的 gitlink 和双方所需提交、树元数据，不下载子模块。提交不同需人工核对。

| 总览退出码 | 含义 |
| --- | --- |
| 0 | 核心检查已覆盖，仍可能有辅助缺口或已确认的风险 |
| 1 | 参数、配置、证据、运行或指定文件保存失败 |
| 2 | 仓库身份、可见性、已启用的 PR 或 Issue 有缺口，或发现模式枚举不完整 |

除 `discover` 外均可加 `--strict`，任一适用维度存在缺口即返回 2。差异命令统计两次的覆盖缺口。报告、诊断和证据须使用不同的新路径，独占创建，POSIX 权限至多 0600。保存失败时仍保留可生成的报告。不要将退出码 0 解释为项目健康或可合并。

## 清单规则与迁移

保留原有 0.1 清单供旧命令使用。另存一份作为总览清单，将版本改为 `"0.3"`，为每行增加 `profile` 和 `expected_visibility`（private 或 public）。保留 `id`、`repo`、`repo_id`、`fixtures`。确认检查范围后再扫描。完整枚举见 [配置规范](overview.schema.json)。

| 模板 | 默认检查 |
| --- | --- |
| knowledge-base、private-backup、fork | 身份、可见性、最近推送和可见的安全开关 |
| sandbox | 基础项及 PR、Issue |
| private-app | sandbox 的检查及简介、根目录 README、CI 和主分支保护标识 |
| open-source、paired-core | private-app 的检查及许可证 |
| paired-private | private-app 的检查及配对版本 |
| public-resource | sandbox 的检查及简介、根目录 README、许可证 |

- 使用 `enable`、`disable` 对单个目标调整。身份和可见性必须保留，冲突和未知项一律拒绝。未启用的能力不会额外请求相应端点。仓库身份或可见性不匹配会阻断后续采集。读取明细后会再核对一次身份和可见性，无法确认时丢弃该仓库明细。只读元数据的目标无需重复请求。
- 仅在需要时启用 `releases`。工作流分类示例见虚构清单的 `expected_workflows`。配置工作流时需同时启用 `ci`。
- `paired-private` 须指定 `"pair":{"id":"core","path":".core"}`，其中 core 是同一清单里 paired-core 的别名。可添加 `pin` 指定预期的完整 40 位小写提交 SHA。设定固定值时仍核对核心仓库身份，但不会为了配对比较读取核心分支的最新提交。
- 关注层级 `attention` 默认 active，阶段 `stage` 默认 unspecified。可设置 UTC 复查日 `review_date`（YYYY-MM-DD）。`next_action` 使用受控代码 review、test、release、sync、document、plan 或 none，不保存私人备注。未指定动作或选择 none 时，按已确认事项或核心缺口提供建议。阶段由用户维护。
- GitHub 凭据只授予实际启用的读取范围，如 Metadata、Contents、Pull requests、Issues、Actions。安全字段缺失不要求扩大权限。请求限流后停止本轮后续远端请求。404 单独记录为不可确认。

## 可选同步检查

仅对确实需要的目标启用这两项。参照 [扩展示例](examples/extended.json)，使用 0.3 或 0.4 总览清单。两项可以独立使用。默认档案均不开启。

- `local_git` 需指定 `local_path` 绝对路径。在线核对目标身份和可见性后，才使用本地 Git 校验工作区根目录及 origin 地址，统计 Git 可见的变更（含未跟踪文件）和当前分支相对缓存跟踪引用的提交差距。不会 fetch、pull 或写入索引。分离 HEAD 或未配置跟踪时差距未知。无法安全核验的工作区列为缺口。
- `upstream_sync` 只用于 fork 档案，`upstream` 填写另一清单项的别名。先核对 GitHub 直接父仓库的 ID，再按双方默认分支提交比较。领先和落后均从 Fork 视角计算。身份、默认分支或提交发生变化时丢弃结果。父仓库的其他检查由其自身配置控制。比较可能需要双方的 Contents 只读权限。
- 只保存变更标记、跟踪状态和提交计数。路径、分支名、远端 URL、提交 SHA 和上游别名映射均不进入这两项的报告或证据。详见 [安全限制](SECURITY.md)。

## 诊断与交接

默认只在 stderr 提供运行摘要。可选 `--quiet`、`--verbose` 或 `--log-level DEBUG`，三者互斥。指定 `--log-file "$private/debug-01.jsonl"` 才写 JSONL。诊断按运行编号关联，不包含原始响应或异常文本。CFG 表示输入，AUTH 表示认证或权限，API 表示请求，REPO 表示身份和可见性，CI 和 SYNC 表示工作流及版本异常，DATA 和 LOG 表示证据及日志异常。CI 不使用私人清单或令牌。

[候选版与升级](docs/RELEASE.md) · [项目状态](docs/STATUS.md) · [变更记录](CHANGELOG.md) · [架构决策](docs/decisions/) · [开发规范](AGENTS.md)

---

# 旧版 PR 专用工具（数据契约 0.1）

把待核对的开放 PR、确认过的演练 PR、未能覆盖的仓库分开列出。无后台任务，无模型调用。数据契约仍是 0.1，在线采集另外使用 targets.schema.json。采用 MIT 许可，当前按个人时间维护，暂不承诺固定响应时限。

## 在线模式

Python 3.10+、requirements.txt 中的 jsonschema 和已授权的 GitHub CLI。只访问 github.com。每轮读取指定仓库身份与所有开放 PR（包含草稿），不修改 GitHub。使用只读凭据即可。先在项目外的私有目录准备 targets.json。以下内容仅演示格式，repo 和数字 repo_id 必须来自同一个 GitHub REST 仓库元数据响应。

```json
{"version":"0.1","scope":[{"id":"demo","repo":"example/demo","repo_id":123,"fixtures":[]}]}
```

```sh
uv run --with-requirements requirements.txt python -B scan.py "$HOME/.config/project-hub/targets.json"
```

id 是稳定别名，repo 必须匹配 GitHub 返回的大小写，repo_id 确认同名仓库没有被替换。若仓库改名或转移，先核对后更新。fixtures 只用于已确认的演练编号，每轮复核。允许添加 --evidence 输出脱敏别名下的输入与结果，仅在私有环境保留。默认仅输出汇总。命令对每仓每页读取 100 条，达到连续 100 个满页时返回 partial。跨页查询不是原子快照，变更活跃时需重新核对。身份不符、缺少 gh、无法确认的访问失败归 error，已读部分数据后中断归 partial。禁止将空候选直接解释为没有待办。

两种模式均使用退出码 0（覆盖完整）、1（输入或运行失败）、2（存在覆盖缺口或命令行用法错误，需结合 JSON 输出区分）。旧版即使漏查也返回 0，升级时须更新调用方。演示故意制造缺口，预期退出 2。
只能发现指定范围内的开放 PR，不能证明仓库总体健康、CI 成功或不存在漏洞。输出是候选清单，不合并、不审批、不自动关闭。

## 离线重放

需要 Python 3.10+ 和 jsonschema 4.18 至 4.x。在解压目录中，若已安装依赖，运行下面两条命令。也可在每条命令前加上 `uv run --with 'jsonschema>=4.18,<5'` 临时准备环境，首次可能需联网下载依赖。

```sh
python -B review.py examples/policy.json examples/snapshot.json 2026-01-03T10:00:00Z
python -B -m unittest -v
```

末尾日期仅供虚构示例重放。使用真实文件时省略日期，采用当前 UTC。参见 examples/expected.json。数据全部虚构，5 个目标中仅 2 个有新鲜完整记录。bravo#7 需核对，alpha 的两个演练项分列。其余 3 个无法判断。按时间重放同一输入可得到相同结果。

## 数据字典

两个 .schema.json 文件为输入字段约束的权威来源，采用 JSON Schema Draft 2020-12。输入 UTF-8，字段全部必填，没有默认值，拒绝额外键、重复键、未知版本、重复别名和未纳入的仓库。跨文件和时间关系由 review.py 校验。语义变化先升版本，旧读取器须明确拒绝，提供迁移例再发布。

| 字段 | 来源和含义 | 不可推断 |
|---|---|---|
| version | 两文件均为字符串 0.1，格式版本 | 软件发布版本 |
| scope[].id | 人工指定稳定别名，小写字母开头，最长 40，允许数字、下划线与短横线。真实映射存库外 | 公开授权或仓库全名 |
| scope[].fixtures | 人工复核过的演练 PR 正整数编号数组，不确定时填 []。每轮复核 | 自动关闭或永久忽略 |
| rows[].id | 对应 scope 中一个别名，精确匹配 | 跨项目按名称猜测 |
| rows[].observed_at | 查询或尝试时刻，UTC 秒精度，如 2026-01-03T09:00:00Z | PR 最后更新时刻 |
| rows[].result | complete 已确认访问并取完所有页，denied 明确无权，partial 缺页或截断，error 其余失败。无法判断的 404 归 error | 服务整体健康 |
| rows[].open_prs | 按仓库列出全部开放 PR 编号，含草稿。非 complete 时必须填 [] | 非完整时不能解释为零 |
| expected / covered | 纳入目标数 / 本轮完整且新鲜的目标数，均为整数。覆盖分母由清单确定 | 账号实际拥有的仓库总量 |
| gaps | 别名到单个原因的映射，按 missing 缺行、future 未来时间、stale 超过 24 小时、最后取 result 中的失败原因。保留原输入可查并发原因 | 空列表代表无故障 |
| candidates / fixtures | 新鲜完整项按别名和编号排序，输出 别名#编号 数组，演练与其余分列 | 优先级、需本人处理或允许合并 |

## 私有使用

在公开工作树之外保存真实清单、别名映射、观测、输出。每轮由授权人员或只读采集器核对真实清单与可见范围，读取各仓全部开放 PR。缺权限、限流或中断按字典标注，禁止以检索没命中推断零。先确认采集成功，再检查候选。别名仍可能泄露关系。不要将输出自动发送到第三方。覆盖完整仍需核对候选项。输入错误以非零结束，不得沿用上次结果冒充最新结果。

## 交接和开源边界

一次交接示例为“核对 bravo#7 的文档变动。以授权页面当前提交为准。只读。验收条件为示例命令可执行。若提交变化，原验证失效。需决定是否请求修改。”这段文本不授予任何权限。

仅此候选目录可供公开前评审。首次发布从干净目录白名单构建，复查全历史、作者信息、日志、附件和测试数据；确认许可证、依赖声明、安全反馈方式和支持范围。采用上述项目的设计思想，未打包其源码。
