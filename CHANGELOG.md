# Changelog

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
