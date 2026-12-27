# Project Status

**`2.1.0`** — Target version.

## Current Architecture

- Package `project_hub` with `project-hub` CLI (`pyproject.toml`, Python 3.10+ standard library only, zero runtime dependencies).
- Four isolated core modules (`remote_github`, `local_git`, `store`, `triage`) depending solely on `models`, composed by thin `cli` and enforced by AST checks in `tests/test_models.py`.
- Runtime contract introspection via `project-hub schema`, JSONL `stderr` telemetry (`-v`), structured `--json` errors, and `--dry-run` on all local mutations (human-readable companion in [docs/DATA_DICTIONARY.md](DATA_DICTIONARY.md)).
- The chef’s trio of read-only agent workflows covers [brief](../skills/project-hub-brief/SKILL.md) for daily checks, [recall](../skills/project-hub-recall/SKILL.md) for resuming one project and [correct](../skills/project-hub-correct/SKILL.md) for evidence-based prevention proposals. The CLI and database schema are unchanged.
- Release & open-source hygiene checklist at [docs/RELEASE.md](RELEASE.md).
