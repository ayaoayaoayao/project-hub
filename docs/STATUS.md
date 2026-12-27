# 当前开发状态

`2.0.0-rc.1` 注意力防火墙重构候选分支（`v2/attention-firewall`），尚未合入 `main`。

## 本次完成

- 清理旧版 v1（0.1–0.5 契约及手写报表链），切换为 Python 3.10+ 零运行时依赖标准库实现。
- 落地 `hub/` 分层架构（`models`、`remote_github`、`local_git`、`store`、`triage`、`cli`）与跨端技能 `skills/project-hub-brief/SKILL.md`。
- 完成离线单元测试套件、虚构示例配置 `examples/config.json` 与 ADR 0005。

## 仍待决定

- 用户审阅并决定是否将本分支合入 `main`，以及是否关闭或归档旧有未合入 PR。
- 在用户本机 Mac 上配置真实的仓库外 `config.json`（含 `local_roots` 与 `restricted_repos`）并按需接入定时调度。
