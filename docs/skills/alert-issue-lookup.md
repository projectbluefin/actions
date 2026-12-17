---
name: alert-issue-lookup
description: Find the alert issue a workflow opened by exact title and creator, so a title a stranger can type cannot shadow the lookup. Use when writing or reviewing workflow_run alerting, or migrating an inline "check for existing alert issue" step to the shared action.
metadata:
  type: procedure
  context7-sources:
    - /websites/github_en_actions
    - /websites/github_en_rest
---

# Alert Issue Lookup — Match the Creator, Not Just the Title

## When to Use

Load this when a workflow:

- finds "its own" issue to comment on, edit, reopen, or close — `workflow_run`
  alert jobs, test-freshness warnings, promotion requests, graduation notices;
- matches an issue by a title or a hidden body tag that the workflow itself
  writes;
- is being migrated off an inline `gh api .../issues | jq 'select(.title == ...)'`
  step.

Applies to any repository in the org, not just `projectbluefin/actions`.

## When NOT to Use

- Selecting an issue a **person** is expected to have opened, such as a
  maintainer's tracking issue. The creator filter would stop finding it; use an
  explicit label or a maintainer-authored marker instead.
- Selecting a pull request. PRs from forks are a separate problem: filter
  `isCrossRepository` on the PR lookup (see
  `docs/skills/factory-operations.md` → "Queue-entry guard"). This action covers
  issues only.
- Authenticating the **actor** of a command (who ran `/approve`). That is an
  authorization decision, covered by `docs/skills/prow-labels.md`.

## Core Process

1. Decide which account creates the alert issue. The workflow's own token
   (`GITHUB_TOKEN`) produces `github-actions[bot]`. A dedicated GitHub App or
   bot account produces its own login (`<slug>[bot]` on REST). That login is the
   only trusted creator.
2. Replace the inline lookup with the shared action:

   ```yaml
   - name: Check for existing alert issue
     id: find
     uses: projectbluefin/actions/actions/find-alert-issue@v1
     with:
       title: "[CI] ${{ github.event.workflow_run.name }} failed"
       # author: <bot-login>   # only when the issue is opened by a dedicated App
   ```

   The caller job needs `issues: read` (the alert step already has
   `issues: write`). Pass `token:` only for a non-default token that can read
   issues on the repository.
   The action retries the read-only listing a few times (3 attempts, two
   seconds apart) before failing, so a brief GitHub 5xx does not drop the
   alert. Every attempt failing still fails the step: an unreadable list is
   never reported as "no issue". Never wrap the lookup in `continue-on-error`
   or read an empty output from a failed step as "no issue exists".

   **Match the exact `gh issue create --title` string using GitHub Actions
   expressions, never shell variables.** Existing inline `run:` steps often read
   a job-level `env:` variable such as `"[CI] ${WORKFLOW} failed on main"` or a
   fixed workflow title, while some callers omit `on main`. `with: title:` does
   not expand shell variables (`${WORKFLOW}` passes the literal characters
   `${WORKFLOW}` to the API check), so write
   `${{ github.event.workflow_run.name }}` (or the caller's exact literal title)
   and verify it matches `gh issue create --title` byte-for-byte.

   **Keep consumer `zizmor` checks green.** Repositories running `zizmor` at
   `--min-severity=medium --min-confidence=medium` enforce `hash-pin` by default
   on `unpinned-uses` for non-`actions/*` references. Where `.github/zizmor.yml`
   manages pin policy, add
   `projectbluefin/actions/actions/find-alert-issue: ref-pin` under
   `rules.unpinned-uses.config.policies`; where the repository forbids
   file-level baselines or carries no `.github/zizmor.yml`, place
   `# zizmor: ignore[unpinned-uses]` on the `uses:` line with a reason comment
   immediately above it.
3. Use the output exactly as before:

   ```yaml
   - name: Create or reopen alert issue
     env:
       EXISTING: ${{ steps.find.outputs.issue_number }}
     run: |
       if [[ -n "$EXISTING" ]]; then
         gh issue reopen "$EXISTING" --repo "$GITHUB_REPOSITORY" || true
       else
         gh issue create --repo "$GITHUB_REPOSITORY" --title "[CI] ... failed" --body "..."
       fi
   ```

   `issue_number` is empty when no issue created by the trusted account matches,
   which is the signal to open a new one.
4. Keep the ambiguity refusal. Two issues from the trusted account with the
   same title still fail the step. That is deliberate: guessing which one the
   alert owns would edit the wrong thread. Do not "fix" it by taking the first
   match.
5. Apply the same creator check to inline `actions/github-script` or Node
   lookups that select a sticky comment by an HTML marker (such as
   `<!-- release-status-marker -->`) or an alert issue by exact title:

   ```js
   const existing = comments.find(
     (comment) =>
       comment.user?.login === 'github-actions[bot]'
       && comment.body
       && comment.body.includes(marker),
   );
   ```

   For `github.rest.issues.listForRepo`, paginate with `github.paginate` and
   require `!issue.pull_request && issue.user?.login === 'github-actions[bot]' && issue.title === title`.
6. Verify with the bats and Node suites:

   ```bash
   bats tests/bats/test_find_alert_issue.bats
   node --test tests/node/design_enforcement.test.mjs tests/node/workflow_author_lookup.test.mjs
   ```

## Common Rationalizations

| Excuse | Reality |
|---|---|
| "The title has a `[CI]` prefix, nobody else uses it." | Titles are free text. With one stranger's issue and one bot issue under the same title, the old filter refuses both and the alert step fails (#812). |
| "The bot's issue is always first / newest." | Ordering is not a security control. The REST list interleaves issues and PRs by creation date, and a stranger can open theirs earlier. |
| "Matching on the author would break existing issues opened by a person." | That is true and intended for issues automation owns. If a human legitimately opened the alert issue, configure `author:` to that account only when you also trust them to keep editing it — otherwise let the automation create its own. |
| "Closing is harmless, so only create/edit needs the filter." | The close step also selects by the same lookup. A stranger's issue would be closed (or kept open) by the bot, and the real alert stays open. |
| "A body marker like `<!-- release-status-marker -->` is unguessable enough." | Markers in public workflow source are readable. Same rule: filter the creator. |

## Red Flags

- `select(.title == $title)` with no `user.login` filter.
- `jq -r '.[0]'` on a title match: first-wins is an unstable ownership decision.
- A "must have exactly one match" check that counts **all** matches instead of
  the trusted author's matches — a stray same-titled issue then blocks alerting.
- An `author` input hard-coded to a human login "because it worked once".
- The issues endpoint queried without `--paginate --slurp`; a second page makes
  a matching issue invisible.
- Treating `.pull_request == null` and the creator filter as interchangeable —
  they answer different questions.

## Verification

- `bats tests/bats/test_find_alert_issue.bats` passes; it covers a stranger's
  issue listed first, a stranger-only title, a same-titled PR, two trusted
  matches, a custom author, prefix/regex titles, an empty author, pagination,
  a newline in the title or author, the state passed to the API, a failed
  API call failing the step instead of reporting no issue, and a transient
  failure retried into a successful lookup (#840).
- `node --test tests/node/design_enforcement.test.mjs tests/node/workflow_author_lookup.test.mjs`
  passes; it executes the real `actions/github-script` workflow steps and the
  `design-enforcement` action against outsider-authored comments and issues.
- In the caller, the step consumes `steps.<id>.outputs.issue_number` and the
  create path is exercised by a title that does not exist yet.
- Run `python3 -m pytest tests/test_action_inventory_drift.py` after adding or
  renaming the action, so the README and catalog tables stay complete.
