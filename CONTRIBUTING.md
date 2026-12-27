# Contributing to Project Hub

Thank you for your interest in Project Hub. Keep contributions small, focused, and faithful to the project's core invariants.

## Non-Negotiable Design Invariants

1. **Read-only GitHub boundary**: Never add auto-merge, auto-close, branch deletion, or token scope expansion.
2. **Zero third-party runtime dependencies**: Python 3.10+ standard library only.
3. **High cohesion, low coupling**:
   - `project_hub/models.py` must have **zero** internal imports.
   - `project_hub/remote_github.py`, `project_hub/local_git.py`, `project_hub/store.py`, and `project_hub/triage.py` must import **only** `project_hub.models` (no cross-imports).
   - `project_hub/triage.py` must remain pure functions with zero IO.
   - This rule is enforced automatically by `tests/test_models.py`.
4. **Privacy isolation**: Never commit real repository names, personal paths, snapshots, tokens, or screenshots. Tests must use mocks or ephemeral temporary directories.
5. **Allowlist `.gitignore`**: Any newly tracked file must be added to `.gitignore` so CI's privacy guard passes.

## Local Development

```sh
python3 -B -m unittest -v
ruff check .
```
