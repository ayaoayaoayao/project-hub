# Project Hub Data Dictionary

> **Runtime source of truth**: run `project-hub schema` (or `project-hub schema --command <name>`) to inspect the live machine-readable contract directly from code — commands, flags, defaults, mutation markers, config keys, SQLite tables, triage enums, gap codes, error envelope, and exit codes. This document is the human-readable companion.

## 1. Configuration (`config.json`)

Auto-discovered in order: `--config` → `$PROJECT_HUB_CONFIG` → `~/.config/project-hub/config.json` → built-in defaults. Unknown or duplicate keys are rejected at load time.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `home` | `string` | `~/.local/share/project-hub` | Private data dir (`0700`); overridden by `--home` or `$PROJECT_HUB_HOME` |
| `owner` | `string \| null` | `null` | GitHub username; `null` uses authenticated `user/repos?affiliation=owner` |
| `lang` | `"en" \| "zh"` | `"en"` | CLI output language; overridden by `--lang` |
| `include_archived` | `bool` | `false` | Whether to record archived repositories |
| `local_roots` | `string[]` | `[]` | Parent directories auto-matched against `<root>/<repo-name>/.git` |
| `restricted_repos` | `string[]` | `[]` | Metadata-only repos structurally excluded from GraphQL detail queries; automatically added to `expected_private` |
| `expected_private` | `string[]` | `[]` | Repos that raise an **unmuteable** `visibility_drift` alert if public |
| `muted_repos` | `string[]` | `[]` | Repos excluded from GraphQL detail queries and silenced (except `visibility_drift`, `past_exposure` and `public_review`) |
| `muted_until` | `object` | `{}` | Map `<repo>` → UTC ISO-8601 expiry; temporarily mutes non-security alerts until expiry |
| `repo_overrides` | `object` | `{}` | Map `<repo>` → `{ "local_path"?: string, "pr_stale_days"?: int >= 0 }` |
| `thresholds.pr_stale_days` | `int >= 0` | `3` | Days before a non-draft PR becomes `urgent` (drafts: `2x` → `quick`) |
| `thresholds.issue_stale_days` | `int >= 0` | `14` | Days before an open issue is labeled idle |
| `thresholds.branch_stale_days` | `int >= 0` | `7` | Days before a non-PR extra branch surfaces as `stale_branch` |
| `thresholds.local_unpushed_days` | `int >= 0` | `1` | Days before unpushed-only local commits escalate from `quick` to `urgent` |
| `thresholds.repo_inactive_days` | `int >= 0` | `45` | Days without pushes before suggesting `maintenance` / archival |
| `thresholds.pr_stack_limit` | `int >= 1` | `3` | Open PR count that collapses a repo's PRs into one `pr_stack` urgent call |

Repository name matchers accept either full `owner/name` (exact owner match) or bare `name` (case-insensitive).

A live `brief --sync` evaluates only observations collected in that pass. A plain `brief` reads cached observations, which can have different ages. JSON identifies the `source` (`live` or `cache`) and `local_checkouts` (local records including failed probes). `--no-local` excludes local evidence from either report. An explicit missing `local_path` raises `local_unavailable`. A never-matched or previously clean optional checkout can be absent without a gap.

For an auto-discovered checkout with local changes, unpublished commits, submodule changes or an incomplete local scan (`local_unavailable` or `ahead_unavailable`), the next scan prefers the same path while its root remains configured. A missing checkout reports `local_unavailable` and exit 2, even when a second clone exists. Only the path carries forward. Cached counts never appear as fresh evidence. Restore access, set an explicit replacement path or remove the old root and sync. Changing the GitHub repository ID invalidates the old local snapshot. Local checks cover the current checkout and HEAD only.

Restricted repositories skip local scanning. Both `brief` and `stats` exclude their cached work items and local details using the active restrictions and stored mode. This filters output without erasing historical data or changing private backups. A repository leaving discovery no longer counts as a set of closed issues. Partial GraphQL results preserve open items and report gaps, including `branches_truncated` for incomplete branch lists.

## 2. SQLite Database (`<home>/project-hub.db`, `0600`, WAL)

Header guards: `PRAGMA application_id = 0x50485632` (`PHV2`), `PRAGMA user_version = 2`. Version 1 is upgraded in a transaction by adding `runs.gaps_json` with an empty list for prior runs. Back up before upgrading. Other database formats fail closed.

### `runs`
| Column | Type | Notes |
|---|---|---|
| `id` | `INTEGER PK` | Monotonic run ID |
| `started_at` | `TEXT` | UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`) |
| `source` | `TEXT` | `remote` or `local` |
| `repo_count` | `INTEGER` | Repositories processed |
| `gap_count` | `INTEGER` | Count of repository and global gaps |
| `duration_ms` | `INTEGER` | Collection wall time in milliseconds |
| `gaps_json` | `TEXT` | Global gaps saved with the remote snapshot for cached briefs |

### `repos`
| Column | Type | Notes |
|---|---|---|
| `full_name` | `TEXT PK` | `owner/name` |
| `repo_id` | `INTEGER` | GitHub numeric repository ID |
| `is_private`, `is_archived`, `is_fork` | `INTEGER` | `0` or `1` |
| `mode` | `TEXT` | `normal` \| `restricted` \| `muted` \| `archived` |
| `default_branch`, `head_sha`, `ci_state` | `TEXT \| NULL` | `ci_state`: `SUCCESS` / `FAILURE` / `ERROR` / `TIMED_OUT` / `PENDING` / `NULL` |
| `pushed_at`, `updated_at`, `last_synced_at` | `TEXT` | UTC ISO-8601 timestamps |
| `open_issues_count` | `INTEGER` | Open issue count (metadata-only count for `restricted` repos) |
| `extra_branches_json` | `TEXT` | JSON array of `{"name", "committed_at", "merged_pr_number"?, "merged_pr_url"?}` excluding default branch |
| `latest_release`, `url`, `sync_gap` | `TEXT \| NULL` | Release tag, HTML URL, or per-repo gap code |

### `work_items`
| Column | Type | Notes |
|---|---|---|
| `item_key` | `TEXT PK` | `<repo>#pr:<n>`, `<repo>#issue:<n>`, `<repo>#ci:<branch>:<sha7>` or `private:<repo_id>` |
| `repo`, `kind`, `state` | `TEXT` | `kind`: `pr` \| `issue` \| `ci_failure` \| `private_watch` \| `privacy_binding` \| `public_event`. `state`: `open` \| `closed` |
| `number`, `is_draft` | `INTEGER \| NULL` | PR/issue number or visibility revision for a watch, `0`/`1` draft flag |
| `title`, `url`, `author`, `mergeable`, `ci_state`, `head_ref` | `TEXT \| NULL` | Item attributes (`head_ref` excludes active PR branches from `stale_branch`) |
| `first_seen_at`, `updated_at`, `last_seen_at`, `closed_at` | `TEXT \| NULL` | Lifecycle timestamps. PRs and issues only close on clean sync (`sync_gap IS NULL`). |

A `private_watch` follows the GitHub ID and survives removal from `repos`. A counter of zero means the repository was first seen public and has never been observed private. An open watch with zero requests a review, while a closed watch records the confirmed public baseline. Sync seeds missing watches from existing private snapshots before replacing them. Each private observation or previously unseen publication advances the revision and opens the watch. Replays keep its fingerprint stable.

A `privacy_binding` links an active config selector in `repo` to a repository ID in `number`. It survives a rename or missing observation. Remove or update the old selector deliberately to change policy. A `public_event` key includes the repository and GitHub event IDs. `updated_at` is event time, `first_seen_at` is observation time, and `closed_at` records confirmation. Only the events already observed for the confirmed revision are closed. These records do not contribute to PR, issue or CI totals.

### `local_state`
| Column | Type | Notes |
|---|---|---|
| `repo` | `TEXT PK` | `owner/name` |
| `local_path`, `branch`, `head_sha`, `tracking` | `TEXT \| NULL` | `tracking`: `tracked` \| `untracked` \| `detached` |
| `dirty_count`, `untracked_count`, `ahead`, `behind` | `INTEGER \| NULL` | Working tree & tracking counts |
| `submodule_dirty`, `submodule_drift` | `INTEGER` | Non-recursive Git submodule dirty / pointer-drift counts |
| `last_commit_at`, `observed_at`, `sync_gap` | `TEXT \| NULL` | Latest commit timestamp, scan time, or `origin_mismatch` / `local_unavailable` / `ahead_unavailable` |

### `decisions` & Append-Only Ledger (`<home>/decisions.tsv`, `0600`)
SQLite columns: `target_key` (PK), `action`, `reason`, `snooze_until`, `fingerprint`, `created_at`.

`decisions.tsv` columns (tab-separated, append-only; `\t`/`\r`/`\n` stripped and leading `=+-@` prefixed with `'`):
`ts` · `target` · `action` · `reason` · `snooze_until` · `evidence`.

## 3. Agent-Native Contracts, Telemetry & Exit Codes

- **Runtime schema (`project-hub schema [--command NAME]`)**: zero-I/O JSON contract derived directly from the live `argparse` tree and module contract helpers (`config_contract`, `storage_contract`, `triage_contract`).
- `confirm-public` requires an unpinned `owner/repo#visibility` target, its current alert fingerprint and a nonblank reason. It closes that watch and appends to the ledger without creating an active decision. Dry runs validate inputs and configuration only.
- `past_exposure` reports a previous publication of a currently private repository. Only an exact `ack` on `owner/repo#publication` with the matching repository and event IDs fingerprint clears the review. This never authorizes publication.
- **Decision `action`**: `snooze` (active until `snooze_until` unless fingerprint changes), `mute` (suppresses non-security alerts), `ack` (suppresses while `fingerprint` matches), `maintenance` (suppresses `inactive_repo` and `stale_branch` only).
- **Attention `level` & `kind`**:
  - `urgent`: `past_exposure` and `visibility_drift` (unmuteable, `next_actions: []`), `ci_failure`, `pr_stack`, `pr_urgent`, `restricted_attention`, `local_unpushed_or_dirty` (dirty/submodule or unpushed ≥ `local_unpushed_days`).
  - `quick`: `public_review` (unmuteable, `next_actions: []`), `pr_ready`, `pr_draft_stale`, `open_issue`, `stale_branch`, `inactive_repo`, `local_unpushed_or_dirty` (fresh unpushed-only commit).
- **Safe local mutations (`--dry-run` & target hardening)**: all six local mutating commands (`init`, `snooze`, `mute`, `unmute`, `decide`, `backup`) accept `--dry-run` to validate inputs and paths with zero disk or SQLite writes. Target keys reject control characters, whitespace, `..`, and query/shell metacharacters (`?`, `%`, `&`, `;`, `\`).
- **Coverage `gap` codes**: `not_synced_yet`, `gh_not_installed`, `gh_not_authenticated`, `remote_discovery_failed`, `discovery_truncated`, `protected_repo_missing`, `public_events_unavailable`, `public_events_truncated`, `graphql_batch_failed`, `remote_detail_unavailable`, `prs_truncated`, `issues_truncated`, `branches_truncated`, `origin_mismatch`, `local_unavailable`, `ahead_unavailable`.
- **CLI `--json` shapes**:
  - `brief --json`: `{generated_at, source, level, local_checkouts, total_repos, is_quiet, urgent[], quick[], deferred_quick_count, deferred_urgent_count, silent_repos[], restricted_quiet_count, gaps[], next_actions[]}` (each item in `urgent[]`/`quick[]` also includes `next_actions[]`; `--level` accepts `all`, `urgent`, or `quick`)
  - `sync --json`: `{synced_at, repos, locals, gaps[]}`
  - `stats --json`: `{window_days, since, runs_count, active_repos[], open_items_count, closed_items_count, recurring_ci_failures[], longest_open_items[], inactive_repos[], unpushed_locals[]}`
  - `decisions --json`: array of `{target_key, action, reason, snooze_until, fingerprint, created_at}`
  - `doctor --json`: `{version, ok, checks: {python, gh, git, config, store}}`
  - **Structured JSON error envelope** (exit `1` whenever `--json` is passed): `{"ok": false, "error": {"code": "...", "message": "...", "retryable": false, "next_command": "..."}}`
- **Telemetry (`-v` / `--verbose`)**: emits compact JSONL event records (`{"ts": "...", "event": "...", ...}`) to `stderr` only — zero disk log files, zero tokens/raw stderr/private repo details, and zero pollution of `stdout` JSON.
- **Exit codes**: `0` clean, `1` CLI/config/target/storage error (or unhealthy `doctor`), `2` completed with coverage gaps.
