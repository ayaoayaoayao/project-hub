# Project Status

**`2.2.0`** — Visibility review and local coverage.

## Current Architecture

- Package `project_hub` with `project-hub` CLI (`pyproject.toml`, Python 3.10+ standard library only, zero runtime dependencies).
- Four isolated core modules (`remote_github`, `local_git`, `store`, `triage`) depending solely on `models`, composed by thin `cli` and enforced by AST checks in `tests/test_models.py`.
- Runtime contract introspection via `project-hub schema`, JSONL `stderr` telemetry (`-v`), structured `--json` errors, and `--dry-run` on all local mutations (human-readable companion in [docs/DATA_DICTIONARY.md](DATA_DICTIONARY.md)).
- The chef’s trio of read-only agent workflows covers [brief](../skills/project-hub-brief/SKILL.md) for daily checks, [recall](../skills/project-hub-recall/SKILL.md) for resuming one project and [correct](../skills/project-hub-correct/SKILL.md) for evidence-based prevention proposals. The CLI keeps the same commands. Storage version 2 adds cached coverage to the existing five tables.
- The [macOS timer](../skills/project-hub-brief/mac_timer.py) is optional and requires local installation. It runs once at load and hourly, without repository writes.
- Release & open-source hygiene checklist at [docs/RELEASE.md](RELEASE.md).
