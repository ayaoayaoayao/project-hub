# Publishing a stable release

1. Review the version in `pyproject.toml` and `project_hub/__init__.py` and the matching
   `## X.Y.Z` section of [CHANGELOG.md](../CHANGELOG.md). Check the diff and notes for
   private names, paths, credentials and real user data.
2. Confirm **Repository privacy guard**, **Python 3.10** and **Python 3.12** passed on
   the exact `main` commit. For timer changes, also validate the generated plist on macOS.
3. In **Actions → Publish release → Run workflow**, select `main` and enter `vX.Y.Z`.
   Use this single manual entry point. Retire the per-version `publish/*` workflow pattern.
4. Check the run summary and the public release. Verify the annotated tag resolves to
   the reviewed commit and the notes match the changelog.

[Publish release](../.github/workflows/release.yml) serializes writes across versions.
Let the active run finish. GitHub may replace an older pending request with a newer one.
If `main` advances before publication, review the new commit and dispatch again.

A repeated request for the same published tag and commit exits with a notice. If only
the matching annotated tag exists, a retry can finish the release. A different target,
a draft or prerelease, a failed API read or missing green CI blocks publication.
Investigate the error before retrying. Never move an existing release tag.
