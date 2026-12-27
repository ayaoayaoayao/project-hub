# Project Status

**`2.0.1`** — Stable open-source release.

## Current Architecture

- Package `project_hub` with `project-hub` CLI (`pyproject.toml`, Python 3.10+ standard library only, zero runtime dependencies).
- Four isolated core modules (`remote_github`, `local_git`, `store`, `triage`) depending solely on `models`, composed by thin `cli` and enforced by AST checks in `tests/test_models.py`.
- Runtime contract introspection via `project-hub schema`, JSONL `stderr` telemetry (`-v`), structured `--json` errors, and `--dry-run` on all local mutations (human-readable companion in [docs/DATA_DICTIONARY.md](DATA_DICTIONARY.md)).
- Cross-agent read-only skill at [skills/project-hub-brief/SKILL.md](../skills/project-hub-brief/SKILL.md).
- Release & open-source hygiene checklist at [docs/RELEASE.md](RELEASE.md).
