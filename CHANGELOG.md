# Changelog

## 2.2.0

- Add an optional hourly macOS LaunchAgent with generic notifications. Scope reference checks to live evidence during gaps in publication history.

- Flag commits missing from cached origin references when Git cannot report an upstream comparison.

- Bind explicit protections to repository IDs, report missing protected repositories and retain coverage gaps in cached briefs. Review late publication events by ID.

- Check the owner's public event feed during sync for evidence of publication between scans. Flag past exposure separately when the repository is now private and report incomplete event coverage.

- Request one explicit review per previously unknown public repository ID, including on the first sync. An urgent visibility alert takes precedence.
- Remember private repositories by GitHub ID across syncs and warn on later public visibility. A local `confirm-public` decision acknowledges one intentional publication without overriding explicit protections.

## 2.1.0

- Add an optional [scheduled check-in](skills/project-hub-brief/check_in.py) that suppresses repeats and rechecks alert references without granting write access.

- Document a shared [change handoff](skills/change-handoff.md) for scoped approval, independent verification and follow-up in the original environment.
- Complete the chef’s trio with [recall](skills/project-hub-recall/SKILL.md) for resuming one project and [correct](skills/project-hub-correct/SKILL.md) for proposing safeguards after repeated incidents. Both use existing data without adding commands or tables.
- Limit [brief](skills/project-hub-brief/SKILL.md) to one sync and at most one diagnostic on failure. Document read-only credentials and automation setup.
- Map rules to enforcers in [AGENTS.md](AGENTS.md) and check Skill metadata, relative links and the Git allowlist in CI.

## 2.0.1

- **Runtime Schema Introspection (`project-hub schema`)**: Added zero-I/O `project-hub schema [--command NAME]` emitting live CLI flags, mutation markers, config keys, SQLite table schemas, triage enums, gap codes, and exit codes directly from code, paired with [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md).
- **Structured JSONL Telemetry on `stderr` (`-v` / `--verbose`)**: Emits compact sanitized JSONL diagnostic events (`ts`, `event`, counts, timings, error codes) to `stderr` only — zero disk log files, zero tokens or private repo details, and clean `stdout` JSON.
- **Structured Recoverable JSON Errors**: When `--json` is set, CLI argument, config, target, and I/O failures emit `{"ok": false, "error": {"code", "message", "retryable", "next_command"}}` with exit code `1`.
- **Agent Safety & Actionability**: Hardened CLI target keys (`validate_target_key`) against control characters, whitespace, `..`, and metacharacters; added zero-write `--dry-run` support to all six local mutating commands (`init`, `snooze`, `mute`, `unmute`, `decide`, `backup`); added `next_actions` command templates on attention items (empty for unmuteable `visibility_drift`) and gap hints in `brief --json`.
- **Guardrail Hygiene**: Pruned [AGENTS.md](AGENTS.md) to concise unencodable security and policy guardrails already complemented by CI checks and `project-hub schema`.

## 2.0.0

- **Packaging & CLI**: Renamed package to `project_hub`, added PEP 621 `pyproject.toml` with the `project-hub` console script (zero runtime dependencies, Python 3.10+ stdlib only), and allowed global flags (`--config`, `--home`, `--json`, `--lang`) before or after any subcommand.
- **Ergonomics**: Added `init`, `doctor`, and `decisions` commands, `$PROJECT_HUB_CONFIG` / `~/.config/project-hub/config.json` auto-discovery, `$PROJECT_HUB_HOME` support, and clean bilingual (`en` / `zh`) output.
- **Correctness & Reliability**:
  - Reconcile deleted, archived, or transferred repositories on complete remote discovery so stale records never linger in SQLite.
  - Wired `thresholds.local_unpushed_days` so fresh unpushed-only commits surface as quick calls while older unpushed commits or dirty working trees surface as urgent.
  - Surface explicit `not_synced_yet`, `gh_not_installed`, `gh_not_authenticated`, and `discovery_truncated` gaps instead of silent empties.
  - Removed unused `RepoOverride.role` configuration field.
- **Architecture & Quality**: Encoded the strict high-cohesion, low-coupling rule (four core modules depend only on `project_hub.models`) as an automated AST test, upgraded CI to run `pip install -e .` and `ruff check .` across Python 3.10 and 3.12, and refreshed English/Chinese docs, `CONTRIBUTING.md`, `docs/RELEASE.md`, and `skills/project-hub-brief/SKILL.md`.

## 1.0.0-rc.1

- Historical milestone: read-only overview, offline dashboard, diff, and handoff (superseded by 2.0.0).

## 0.2.0

- Historical milestone: read-only PR triage and offline replay.
