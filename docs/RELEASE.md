# Release & Open-Source Checklist

Before publishing or tagging a formal release:

1. **CI green**: Confirm `Python 3.10`, `Python 3.12`, and `Repository privacy guard` all pass on the release commit (including `pip install -e .`, `project-hub --version`, `ruff check .`, and `python -B -m unittest -v`).
2. **Privacy audit**: Verify tracked files, commit messages, PR descriptions, and example configs contain zero personal repository names, local paths, tokens, or real user data.
3. **Branch hygiene**: Remove superseded draft branches before exposing the repository publicly.
4. **Tag & release**: Create an annotated tag (`v2.0.0`) on `main` and publish concise release notes matching [CHANGELOG.md](../CHANGELOG.md).
5. **Visibility**: Flip repository visibility to Public only after Steps 1–4 are verified.
