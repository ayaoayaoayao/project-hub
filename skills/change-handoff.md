# From a finding to a verified change

Project Hub stops at a recommendation. This guide starts no jobs and grants no permissions.

## Check the premise

Compare the reported symptom with the original evidence in the affected environment. Look for a simpler explanation or evidence that contradicts the proposed fix. Say what is unknown. If the issue is already resolved or the proposal would not address it, explain why and stop.

For example, `origin_mismatch` means the checkout could not be matched to the expected repository. Check the mapping before interpreting local status. Never rewrite the remote to make the alert disappear. Missing authentication is a coverage gap and follows the brief's diagnostic budget.

## Choose the smallest useful action

Keep quiet briefs quiet. When a change is justified, include one compact proposal in the existing recommendation. Keep sensitive evidence in the trusted session.

> **Finding** — observed behavior, source, environment and risk.
>
> **Change** — one target repository and base revision, intended effect and allowed files.
>
> **Proof** — the smallest check that could disprove the fix.
>
> **Stop at** — local diff or PR, as explicitly authorized by the user.

| Scope | Environment and stopping point |
| --- | --- |
| Inspect (default) | Read-only repository access. Report evidence or a gap. Leave repository files untouched. |
| Local diff | Separate development session with an isolated writable checkout and no remote write credentials. Show the diff, check result and residual risk. Do not commit or push. |
| PR | Separate development session with existing write access scoped to the target. Submit one focused branch and PR. Keep Skill fixes separate from product changes. Never merge or release. |

These are alternatives. A user can approve a PR directly. A local-only approval ends at the diff. A scheduled run, an Accepted finding, a stored decision, a comment or past success never authorizes a write.

The developer must verify the original user approval, target, base, clean checkout, restrictions and effective permissions. Stop on ambiguity, drift, restricted targets or wider scope. A Git worktree separates files but inherits process permissions. Enforce isolation through the host and credentials. Never expand the scheduled job's permissions or carry consent into another task.

## Verify the outcome

1. When safe, reproduce the failure on the agreed base. For a preventive check, use a sanitized historical failure. Repeat the same check after the fix and run required repository checks.
2. Compare the diff and outcome with the approved scope. If verification fails or is unavailable, report the blocker and stop before publishing.
3. For a PR, return its link, head revision and actual CI results. Distinguish pending, skipped and failed checks from passes. Recheck if the head changes.
4. After the change takes effect, revisit the original symptom in the affected environment at the next requested check. If unavailable, mark the outcome unverified. If it recurs, return the evidence for review without reopening write access.
