# Project Brief · 项目决策简报

**A quiet-by-default, read-only Attention Firewall for your personal GitHub and local Git repositories.**

English | [简体中文](README.zh-CN.md)

When you maintain a dozen repositories across personal machines and AI coding agents, the real bottleneck is not building — it is **protecting your attention**. Project Brief replaces noisy multi-repo dashboards with a single deterministic brief that stays silent when everything is calm and surfaces only what genuinely needs a decision.

## Why Project Brief?

- **Zero runtime dependencies**: Python 3.10+ standard library + authenticated [`gh`](https://cli.github.com/) CLI.
- **Read-only GitHub sync** uses REST discovery, batched GraphQL (20 repos per batch) and up to three pages of public user events. A targeted Actions REST fallback runs only when `statusCheckRollup` returns `FORBIDDEN`.
- **Structural privacy isolation**: `restricted_repos` are structurally excluded from GraphQL detail queries — only visibility, push timestamp, and open count are read, never titles or content. Expected-private repositories turning public raise an **unmuteable** `visibility_drift` alert.
- **Concurrent local Git checks (including submodules)**: Read-only scan for dirty files, untracked files, unpushed commits, and Git submodule drift/dirty state — with hooks, fsmonitor, and network protocols disabled.
- **Decision memory**: Normalized 5-table SQLite database + append-only `decisions.tsv` supporting `snooze`, `mute`, `ack`, and `maintenance`. Snoozed items wake up automatically when expired or when their state changes.
- **Strict High Cohesion, Low Coupling**: Four isolated core modules (`remote_github`, `local_git`, `store`, `triage`) with zero cross-imports, enforced by an AST test in CI.

## Architecture

```mermaid
flowchart TD
    CLI["project_hub/cli.py (thin shell)"]
    CLI --> RG["project_hub/remote_github.py"]
    CLI --> LG["project_hub/local_git.py"]
    CLI --> ST["project_hub/store.py"]
    CLI --> TR["project_hub/triage.py (pure, zero IO)"]
    RG --> M["project_hub/models.py"]
    LG --> M
    ST --> M
    TR --> M
```

## Quick Start

Requires Python 3.10+, `git`, and an authenticated `gh` CLI (`gh auth status`).

### Install

```sh
# With pipx (recommended)
pipx install .

# Or with uv
uv tool install .

# Or editable install in a virtualenv
pip install -e .
```

### Run (zero config required)

```sh
# Check environment health
project-hub doctor

# Sync GitHub + print your attention brief
project-hub brief --sync

# Output in Chinese or structured JSON
project-hub brief --sync --lang zh
project-hub brief --sync --json
```

### Optional Configuration

Create a starter config outside the repository (`~/.config/project-hub/config.json` is auto-discovered, or override via `$PROJECT_HUB_CONFIG` / `--config`):

```sh
project-hub init
```

Edit `local_roots`, `restricted_repos`, `expected_private`, `muted_repos`, and `thresholds` (see [examples/config.json](examples/config.json)). Private config, SQLite state, and backups are always kept outside any repository working tree.

For a checkout with no usable upstream, the local scan compares the current commit against cached `origin` references. It does not fetch. Stale references can affect the count. Only configured checkouts matching discovered normal repositories are scanned.

A quiet checkout says nothing about commits on other branches. If an auto-matched checkout with pending work disappears while its root is still configured, the brief reports `local_unavailable`. Restore the checkout and sync again, or set `repo_overrides.local_path` to the new location after a move.

### Private repository alerts

Each sync remembers private repositories by GitHub ID in the local database. If the same ID appears public later, every brief that sees it public raises an urgent `visibility_drift`, even after a rename or a gap in access.

On the first sync, review each existing public repository once. After that, each new public ID also gets a `public_review` in the quick list unless an urgent alert already applies. This asks whether publication was intentional without assuming a prior private state. Neither alert can be muted. Confirmed IDs stay quiet about visibility across renames, and a different ID reusing a name needs its own review.

Keep `owner` unset for authenticated discovery and reuse the same Project Brief home. The credential must cover new repositories. Repositories excluded from discovery (including archived ones by default) and visibility changes between scans can go undetected.

If a publication was intentional, verify it on GitHub, run `project-hub brief --sync --json` and use that alert's exact target and fingerprint:

```sh
project-hub decide 'example/app#visibility' --action confirm-public --fingerprint '<fingerprint>' --reason 'Intentional release'
```

This records your review locally for that repository ID. The next private observation restores protection. Neither `expected_private` nor `restricted_repos` can be overridden this way.

Configured privacy rules follow repository IDs through renames while their original selector remains configured. Missing protected repositories raise `protected_repo_missing`. Verify access and update the configuration if the move was intentional. Back up the database before upgrading. The first run adds a column to preserve coverage gaps in cached briefs.

### Checking for exposure between scans

The same sync looks for [PublicEvent](https://docs.github.com/en/rest/using-the-rest-api/github-event-types#publicevent) in the owner's public activity. It records only publication IDs and timing metadata for in-scope repositories. Each previously unseen event prompts a review, including delayed events that occurred before an earlier confirmation. If currently public, the event strengthens the existing visibility alert. If now private, an urgent `past_exposure` asks you to review the incident. Acknowledging it leaves future protection intact.

Filter the [personal security log](https://github.com/settings/security-log) by `repo:OWNER/REPO`, inspect `repo.access` entries around the UTC timestamp and check what might have been exposed. Rotate affected secrets. Only after review, use the actual item key and fingerprint from the brief:

```sh
project-hub decide 'example/app#publication' --action ack --fingerprint '<fingerprint>' --reason 'Security log reviewed'
```

The [public feed](https://docs.github.com/en/rest/activity/events#list-public-events-for-a-user) covers at most 300 recent events within 30 days. Events may be delayed, disappear or be absent for actions by another account. Missing history cannot prove safety. A failed or full three-page scan reports a coverage gap (exit 2) while retaining current checks. The CLI never accesses personal security logs.

### Sample Output

When everything is healthy:

```text
All 12 repositories are quiet. Nothing needs your attention.
```

When action is needed:

```text
Project Hub · 2 item(s) need your attention (10 quiet)

Urgent (1)
- core-app local checkout: 2 modified, 1 unpushed commit(s)
  Pick: Review local git status and commit or push changes | Evidence: ~/Developer/core-app | Risk: High risk: unbacked local work could be lost

Quick calls (1)
- docs-fork stale branch feat/old-draft (12d idle)
  Pick: Delete if no longer needed, or mute this reminder | Evidence: https://github.com/example/docs-fork/branches | Risk: Low risk: leftover branch hygiene

Quiet (10): 8 normal repo(s) clear + 2 restricted private repo(s) metadata-only & clean
```

## Commands

All commands accept `--config`, `--home`, `--lang {en,zh}`, `--json` (including structured recoverable error envelopes on exit `1`), and `-v`/`--verbose` (sanitized JSONL telemetry on `stderr`, zero disk log files) before or after the subcommand:

| Command | Purpose |
|---|---|
| `project-hub init [--output PATH] [--dry-run]` | Create starter config outside repository (`0600`) |
| `project-hub doctor` | Verify Python, `gh` auth, `git`, config, and SQLite health |
| `project-hub schema [--command NAME]` | Emit live machine-readable CLI, config, SQLite, and triage contract JSON |
| `project-hub sync [--no-local]` | Collect remote GitHub and local Git facts into SQLite |
| `project-hub brief [--sync] [--no-local] [--level all\|urgent\|quick]` | Print quiet-by-default attention brief (includes `next_actions` in `--json`) |
| `project-hub snooze <target> --days 7 [--dry-run]` | Temporarily suppress a repo or item until expiry/change |
| `project-hub mute <target> [--dry-run]` | Mute non-security alerts for a repo or item |
| `project-hub unmute <target> [--dry-run]` | Remove a stored decision |
| `project-hub decide <target> --action <...> [--dry-run]` | Record `ack`, `maintenance`, `mute`, `snooze`, or `confirm-public` with reason |
| `project-hub decisions` | List active triage decisions |
| `project-hub stats --days 30` | Query historical sync, closure, CI failure, and local drift metrics |
| `project-hub backup <output.db> [--dry-run]` | Create a consistent SQLite backup (`O_EXCL`, `0600`) |

**Exit codes**: `0` clean, `1` configuration/CLI/target/storage error (structured JSON when `--json` is set), `2` completed with coverage gaps (missing auth, truncated pages, unavailable remote detail, or never synced). Inspect the live contract anytime with `project-hub schema` or read [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md).

## Agent skills · The chef’s trio

Point Antigravity, Claude Code or Codex at the committed Skill for the task. All three keep GitHub read-only and leave decisions to you.

| Skill | When to use it |
| --- | --- |
| [brief](skills/project-hub-brief/SKILL.md) | Check across repositories. Get one quiet sentence or a list of decisions with evidence, risk and coverage gaps. |
| [recall](skills/project-hub-recall/SKILL.md) | Resume one project after a break. Review the last 14 days by default and choose one verifiable next step. |
| [correct](skills/project-hub-correct/SKILL.md) | Review named repositories over 30 days by default. Require two independent incidents before proposing a preventive change. |

`recall` and `correct` run as agent workflows. They use the existing cache without syncing and check the configured restrictions before reading project history.

For a proposed fix, follow the [change handoff](skills/change-handoff.md). Choose whether a separate development session may produce a local diff or open a PR. Check the original symptom again after the change. Project Brief never grants write access or starts that session.

For one Mac or Linux schedule, the [optional check-in script](skills/project-hub-brief/SKILL.md#optional-scheduled-check-in) reports changes and rechecks a prior alert on demand. It requires live-source reporting. Configure the timer and any notifications separately.

## macOS

Choose one scheduler. To use a per-user LaunchAgent, keep this trusted checkout in a stable location, back up existing state and configure local roots outside the repository. Sign in with a dedicated read-only gh credential available to the login session. The installer runs doctor without temporary token variables and does not reduce permissions on an existing account.

```sh
python3 -B skills/project-hub-brief/mac_timer.py install
```

The [timer](skills/project-hub-brief/mac_timer.py) runs at load and hourly during a logged-in session. Allow generic local notifications and inspect the cached `python3 -B -m project_hub brief --json` after the first run to verify local coverage. Sleep and connectivity can delay checks. Before moving or replacing the checkout, run `python3 -B skills/project-hub-brief/mac_timer.py uninstall`. Removal leaves data intact.

## Security & Privacy

Project Brief never modifies remote repositories. See [SECURITY.md](SECURITY.md) and [docs/decisions/](docs/decisions/) for the read-only boundary, local Git hardening, TSV formula-injection sanitization, and private-data isolation rules.

## Contributing & License

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the [MIT License](LICENSE).
