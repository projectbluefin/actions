---
name: composite-actions
description: Authors, modifies, and debugs composite GitHub Actions in projectbluefin/actions. Use when writing or modifying composite actions in bootc-build/, updating action inputs or outputs, managing SHA pinning for third-party actions, debugging shell steps in action YAML, or rolling out changes across factory consumers. Covers action structure, SHA pinning, shell best practices, rollout strategy, CI-fix-first workflow, and known workarounds. For full action-by-action details see composite-actions/action-reference.md; for reusable workflow details see composite-actions/reusable-workflow.md.
metadata:
  type: reference
  context7-sources:
    - /renovatebot/renovate
    - /websites/github_en_actions
---

# Composite Actions - Authoring Skill

Reference for writing and maintaining composite GitHub Actions in this repo.

**Update this file** when you discover a new pattern, workaround, or convention - in the same PR as your change.

## Contents
- [Structure](#structure)
- [SHA Pinning](#sha-pinning)
- [Shell steps](#shell-steps)
- [Action catalog](#action-catalog)
- [Rollout strategy](#rollout-strategy)
- [Adding a new action](#adding-a-new-action)
- [Common editing pitfalls](#common-editing-pitfalls)
- [CI-fix-first workflow (for agents)](#ci-fix-first-workflow-for-agents)
- [Known workarounds](#known-workarounds)
- [Self-repository composition](#self-repository-composition)

**Sub-files (load as needed):**
- [`composite-actions/action-reference.md`](composite-actions/action-reference.md) - full action-by-action reference
- [`composite-actions/reusable-workflow.md`](composite-actions/reusable-workflow.md) - reusable-build.yml and reusable-release.yml details

---

## Structure

Every action lives at `bootc-build/<name>/action.yml`. No build system, no scripting layer - only YAML + inline shell.

Required top-level keys:

```yaml
name: "bootc-build/<name>"
description: "One-line summary"
author: "projectbluefin"
inputs: { ... }
outputs: { ... }      # omit if no outputs
runs:
  using: "composite"
  steps: [ ... ]
```

---

## SHA Pinning

**Third-party actions** (anything outside `projectbluefin/`) must be pinned to a full commit SHA with a version comment:

```yaml
uses: sigstore/cosign-installer@7e8b541eb2e61bf99390e1afd4be13a184e9ebc5 # v3.10.1
```

Never use floating tags (`@main`, `@v3`, `@latest`) on third-party actions. Renovate runs in **this repo** and auto-merges SHA pin and digest bumps when CI passes.

The version comment must match a **released** version tag (e.g. `v3.10.1`, not just `v3`). If a repo has no releases or tags, use a descriptive comment instead:

```yaml
uses: ublue-os/some-action@abc123def456... # no-release, Merge PR #18 (2026-02)
```

**First-party actions** (anything inside `projectbluefin/actions`) use `@v1` - never SHA-pin your own code:

```yaml
# Correct
uses: projectbluefin/actions/bootc-build/create-release@v1
uses: projectbluefin/actions/.github/workflows/reusable-release-gate.yml@v1

# Wrong - stale SHA pins on first-party code cause silent failures
uses: projectbluefin/actions/bootc-build/create-release@abc1234... # v1
```

SHA pinning is a third-party supply-chain defence (prevents tag hijacking on external repos you don't control). It does not apply to code you own.

### Renovate must be told to leave first-party refs alone

`config:best-practices` pulls in `helpers:pinGitHubActionDigests`, whose entire body is
`{ matchDepTypes: ["action"], pinDigests: true }`. **Reusable workflow refs are also
`depType: action`**, so this pins every `uses:` it finds — including this repo's
references to itself. Once pinned, Renovate keeps
opening "update projectbluefin/actions digest to …" PRs forever. Blocking an individual PR
only treats the symptom; the next Renovate run regenerates it, and eventually someone merges
it without noticing.

The fix is a terminal `packageRules` entry disabling the dep outright. It lives in **both**
config files:

- `.github/renovate.json5` — this repo's own Renovate config
- `default.json` — the shared preset other repos consume via `local>projectbluefin/actions`

```json5
// Keep this LAST in packageRules: later rules win, so it must override the
// automerge rules above rather than be overridden by them.
{
  "matchManagers": ["github-actions"],
  "matchPackageNames": ["projectbluefin/actions"],
  "enabled": false
}
```

**Why `matchPackageNames: ["projectbluefin/actions"]` catches everything:** the
`github-actions` manager derives depName from the **repository only**, stripping the
subdirectory and the workflow filename. So `projectbluefin/actions/bootc-build/chunka@v1`
and `projectbluefin/actions/.github/workflows/reusable-release-gate.yml@v1` both report as
depName `projectbluefin/actions`. One rule covers actions, composite actions, and reusable
workflows.

**Scope this to `projectbluefin/actions` only — not `projectbluefin/*`.** Other org repos
(`projectbluefin/testsuite`, `projectbluefin/bonedigger`) are genuinely cross-repo: this repo
does not control their tags and does not advance them, so their refs stay SHA-pinned and
Renovate must keep updating them. `docs/skills/consumer-validation.md` applies the same
narrow scope to the `no-floating-action-tags` pre-commit hook.

**Why the rule must be last:** Renovate's `applyPackageRules()` iterates `packageRules` in
order and merges every matching rule with `mergeChildConfig()`. The last matching rule wins
on any given property, so an `enabled: false` placed above the automerge rules would be
silently overridden by them.

Verified against Context7 `/renovatebot/renovate`
(`lib/config/presets/internal/helpers.preset.ts`, `lib/util/package-rules/index.ts`).

---

## Shell steps

### Error handling

Start every non-trivial shell step with:
```bash
set -euo pipefail
```

Use `set -eux` for steps where verbose trace output aids debugging (e.g., package installs).

### Passing inputs to shell

Pass inputs through the `env:` block - do not expand `${{ inputs.foo }}` inline inside `run:` scripts:

```yaml
# ✅ correct
env:
  IMAGE: ${{ inputs.image }}
  DIGEST: ${{ inputs.digest }}
run: |
  cosign sign -y "${IMAGE}@${DIGEST}"

# ❌ wrong - shell injection risk, harder to trace
run: |
  cosign sign -y "${{ inputs.image }}@${{ inputs.digest }}"
```

This applies to **all** expression types in `run:` blocks: inputs, matrix values, context values (`github.actor`, `github.event_name`), step outputs, and especially secrets. The only safe place to reference `${{ ... }}` in shell is via env vars.

This rule covers **reusable workflows** (`.github/workflows/reusable-*.yml`) as well as composite actions: a `workflow_call` step's `run:` block interpolates its caller's `inputs` the same way, so branch inputs in `reusable-sync-branches.yml` are passed through `env:` and referenced as `${SOURCE_BRANCH}` / `${TARGET_BRANCH}` rather than expanded inline.

**Glob inputs:** when an input is a shell glob (e.g. `shellcheck-glob`), pass it via env and expand it unquoted:

```yaml
env:
  SHELLCHECK_GLOB: ${{ inputs.shellcheck-glob }}
run: |
  shopt -s globstar nullglob
  # shellcheck disable=SC2086
  shellcheck ${SHELLCHECK_GLOB}
```

Word splitting on an env var is safe for globs but is NOT command injection - `;` in a variable is not a command separator.

### Secrets in run: steps

Pass secrets via `env:` and reference with `${VAR}`:

```yaml
env:
  GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
run: |
  echo "${GITHUB_TOKEN}" | podman login ...
```

Never do `echo ${{ secrets.GITHUB_TOKEN }}` directly in `run:`. GitHub masks it in logs but error messages and downstream uses may still leak it.

### Lowercasing registry paths

Registry/org names must be lowercased before any push or reference:

```bash
REGISTRY_LOWER="${REGISTRY,,}/${GITHUB_REPOSITORY_OWNER,,}"
```

For reusable workflows, normalize the public `registry` input once in a
preparation job and expose the canonical, `docker://`-stripped lowercase value
as a job output. Every job that logs in to a registry or constructs an OCI
reference must consume that output rather than `inputs.registry`. Reusables
remain safe for direct callers this way; callers may continue to pass
`ghcr.io/${{ github.repository_owner }}` without pre-normalizing it.

### Privileged operations

Container/storage commands that need root use `sudo -E` to preserve the environment:

```bash
sudo -E podman push ...
```

---

## `github-token` pattern

Actions that need registry access or GitHub API calls take an explicit `github-token` input (required). The calling workflow supplies `${{ secrets.GITHUB_TOKEN }}` or a PAT - the action never uses it implicitly.

```yaml
inputs:
  github-token:
    description: "Token for registry login"
    required: true
```

---

## Failing fast with `::error::`

Surface actionable errors using the `::error::` workflow command before `exit 1`:

```bash
echo "::error::signing-mode=keyless requires 'id-token: write' permission in the calling job."
exit 1
```

---

## Action catalog

Quick reference - for full details see [`composite-actions/action-reference.md`](composite-actions/action-reference.md).

| Action | Purpose |
|---|---|
| `setup-runner` | Update Podman, configure BTRFS or opt-in native overlay storage, install tools |
| `dnf-cache` | Restore/save buildah layer cache |
| `preflight` | Validate registry auth, normalize image refs |
| `push-image` | Push with retry, digest capture, skopeo alias tags |
| `sign-and-publish` | Cosign keyless/key + Syft SBOM + SLSA provenance attestation |
| `apply-pkg-intervals` | Set `user.update-interval` xattrs on RPM files — run before `chunka` |
| `chunka` | OCI-native chunkah v0.6.0 rechunking - the single rechunk implementation for all Fedora-based images |
| `rechunk` | rpm-ostree `compose build-chunked-oci` rechunking - retained for consumers that still require the rpm-ostree path |
| `ghcr-cleanup` | Prune old/untagged GHCR images |
| `detect-changes` | Detect changed paths, compute image-flavor build matrix |
| `validate-pr` | Run just check, shellcheck, hadolint, pre-commit |
| `scan-image` | Trivy CVE scan before push, SARIF upload, optional CVE issue creation |
| `generate-tags` | Generate Bluefin/Fedora OCI alias tags (Path 2 only) |
| `create-manifest` | Multi-arch OCI manifest index assembly |
| `generate-release-notes` | git-cliff Conventional Commits changelog |
| `create-release` | Factory-standard release: SBOM diff + release card + supply chain notes |
| `validate-pr-title` | Enforce Conventional Commits PR title format |
| `design-enforcement` | Enforce the seven-label issue and review workflow |
| `discord-release-notify` | Post a release card to a Discord forum webhook (no-op without a webhook) |
| `render-pr-body` | Render the testing-to-stable promotion PR body |
| `render-gate-section` | Replace the gate checklist section of a promotion PR body in place |
| `merge-label-guard` | Locate the fail-closed hold policy invoked immediately before merge/enrollment writes |
| `check-token-health` | Fail fast when a token is expired, revoked, or missing required scopes |
| `find-alert-issue` | Find the alert issue a workflow opened by exact title and creator; refuses to pick between two trusted matches |

---

## Rollout strategy

### Additive-only rule

All changes to existing actions must be **additive**: new optional inputs with defaults that preserve existing behavior. Never remove or rename an input, and never change the behavior an existing caller already relies on, without a major version bump.

Valid additive change:
```yaml
# Adding a new optional input with a safe default
force-compression:
  description: "Force recompression on push"
  default: "false"   # ← existing callers are unaffected
```

Invalid (breaking) change: removing `tags`, renaming `github-token`, or changing a default that alters behavior for existing callers.

### Force-compression input rationale

The `chunka` and `push-image` actions expose an optional `force-compression` input (default: `false`). This input exists for CentOS Stream 10 and other non-Fedora consumers that need to migrate existing registry layers from `gzip` to `zstd:chunked`. Fedora consumers should leave it at the default because Fedora images are already `zstd:chunked` and forcing recompression strips `ostree.components` layer annotations.

### Package cadence intervals (apply-pkg-intervals + reusable-pkg-cadence)

`bootc-build/apply-pkg-intervals` is wired into `reusable-build.yml` between the build and rechunk steps. It sets `user.update-interval` xattrs on every RPM-owned file so chunkah can group packages by how often they actually update. A typical weekly update then only pulls layers containing that week's changed packages — not fonts, firmware, or other stable content that shares layers separately.

**Zero-config for existing consumers:** the action silently no-ops if `files/pkg-intervals.tsv` doesn't exist in the consumer repo. No Containerfile changes are needed.

**Adopting as a new consumer:**

1. Add `.github/workflows/pkg-cadence.yml` to your repo:

```yaml
# Trigger on your stable-push/release workflow completing — not a cron.
# This ensures you measure exactly the image users just received.
on:
  workflow_run:
    workflows: ["Execute Release"]   # replace with your stable-push workflow name
    types: [completed]
  workflow_dispatch:
    inputs:
      force_reclassify:
        type: boolean
        default: false

permissions: {}

jobs:
  cadence:
    if: github.event_name == 'workflow_dispatch' || github.event.workflow_run.conclusion == 'success'
    uses: projectbluefin/actions/.github/workflows/reusable-pkg-cadence.yml@v1
    with:
      image: ghcr.io/yourorg/yourimage:stable
      repo: yourorg/yourimage
      force_reclassify: ${{ inputs.force_reclassify || false }}
    secrets: inherit
```

2. Run the workflow once manually (`workflow_dispatch`) to bootstrap `files/pkg-intervals.tsv`. It opens a PR on a `cadence/update-intervals-*` branch — merge that PR. A direct push to `main` is rejected: the cadence app lacks a direct `contents:write` grant and the default branch sits behind a merge-queue ruleset (see projectbluefin/bluefin-lts#503). An optional `target_branch` input (default `main`) points the PR at your repo's default branch.

3. From that point, `apply-pkg-intervals` runs automatically on every non-PR, non-testing build via `reusable-build.yml`, and the cadence workflow self-updates after each release.

4. After ~4 weeks, bootstrap heuristics are replaced by observed churn data automatically.

**State persistence across runs:**

- Every run writes `files/pkg-versions.json` and `files/pkg-churn.json` to an orphan state branch (`cadence/state-<target_branch>`) via git plumbing without modifying the working tree or opening a PR.
- On startup, the workflow restores both files from `cadence/state-<target_branch>` first, falling back to `<target_branch>` when the state branch does not exist yet so existing consumers need no migration.
- A PR on `cadence/update-intervals-<target_branch>` is opened or updated only when `files/pkg-intervals.tsv` itself changes (including on first-run bootstrap when it is untracked). Keeping `cadence/state-*` unprotected in consumer rulesets lets churn counts accumulate across runs even when no interval changes or a cadence PR is still open.

- When `pkg-intervals.tsv` matches `<target_branch>` again, any open same-repository cadence PR is closed, so it cannot be merged with outdated values.

**Rolling window:** `pkg-churn.json` stores the date of each change (`change_dates`). Dates older than 90 days are dropped one by one and `changes` is the number left, so counts never restart from zero. `window_start` records when tracking began and only gates the 4-week bootstrap.

**Bootstrap heuristics** (used for the first 4 weeks):

| Pattern | Interval |
|---|---|
| `tailscale`, `bootc`, `distrobox`, `fastfetch`, `uupd` | `weekly` |
| `*-fonts*`, `google-noto-*`, `liberation-*`, `*cantarell*` | `yearly` |
| `*firmware*`, `alsa-*-firmware` | `quarterly` |
| everything else | `monthly` |

**Threshold calibration** (90-day window, weekly stable builds ≈ 13 builds):

| Changes in window | Interval |
|---|---|
| ≥ 8 | `weekly` |
| 2–7 | `monthly` |
| 1 | `quarterly` |
| 0 | `yearly` |

If your build cadence differs from weekly, pass `force_reclassify: true` after adjusting the thresholds in the reusable workflow, or open an issue to add a `build_cadence` input.

### Breaking change policy

If a breaking change is unavoidable:
- Option A: create a versioned subdirectory (`bootc-build/<name>/v2/action.yml`) and route new callers there while old callers keep `v1`
- Option B: coordinate a single wave - update all consuming repos in one PR sweep, then bump `@v1`

Document the blast radius (which repos, which inputs change) in the PR description. Do not merge without a link to passing CI in at least one consumer.

See [`consumer-validation.md`](consumer-validation.md) for the required before-merge protocol.

---

## Adding a new action

1. Create `bootc-build/<name>/action.yml`.
2. Pin all external `uses:` to commit SHAs with version comments.
3. Use the `env:` block pattern for all inputs passed to shell.
4. If the action downloads or references any external file (Containerfile, script, config) at runtime, vendor it or verify its SHA-256 - see `docs/skills/supply-chain.md`.
5. Add the action to the table in `README.md`.
6. Add a row to the skill routing table in `docs/SKILL.md`.
7. Add an entry to [`composite-actions/action-reference.md`](composite-actions/action-reference.md).
8. Add the action to the catalog table in `docs/skills/consumer-guide.md`.

---

## Common editing pitfalls

### Dropping `with:` when editing `uses:`

When you change only the SHA or comment on a `uses:` line, it's easy to accidentally delete the `with:` block below it. The result is a valid-looking YAML step where `uses:` runs but all inputs are silently dropped - actionlint catches this on push.

```yaml
# ❌ broken - with: block dropped, all inputs silently gone
- name: Upload artifact
  uses: actions/upload-artifact@abc123 # v7.0.1
    path: /tmp/output/               # ← this is now orphaned YAML, not under with:

# ✅ correct
- name: Upload artifact
  uses: actions/upload-artifact@abc123 # v7.0.1
  with:
    path: /tmp/output/
```

Always verify the `with:` block is still present after editing a `uses:` line. Actionlint enforces this but only on push - not in local editors.

### Multi-line strings in `run:` blocks

A double-quoted multi-line string inside a YAML `run:` block breaks shellcheck (and therefore
actionlint). The newlines inside the YAML block scalar cause the parser to see subsequent lines as
stray YAML keys rather than shell string content.

```yaml
# ❌ broken - shellcheck sees an unclosed double-quoted string
- run: |
    git commit -m "subject line

Assisted-by: foo
Co-authored-by: bar"   # actionlint: SC1072 / SC1073 / unexpected YAML key

# ✅ correct - use ANSI-C quoting ($'...') to embed newlines
- run: |
    msg="subject line"$'\n\n'"Assisted-by: foo"$'\n'"Co-authored-by: bar"
    git commit -m "${msg}"
```

Use `$'...\n...'` concatenation whenever a shell string must contain literal newlines inside a
YAML block scalar. Heredocs are also acceptable for longer messages.

---

## CI-fix-first workflow (for agents)

When an agent working in a **consuming repo** (bluefin, aurora, bazzite...) discovers a CI issue that involves duplicated inline steps or pinned third-party actions, the fix belongs **here first**:

1. **Check if an action already exists** — scan the catalog above. If the shared action doesn’t exist yet, create it here (follow “Adding a new action” above).
2. **Open a PR in this repo** on a feature branch with the new or updated action.
3. **Open a draft PR in the consumer repo** using `@v1` references (no SHA pinning needed). CI must pass there before this repo’s PR merges.
4. **Merge this repo’s PR**, then advance `@v1` to the new main HEAD (see `@v1` runbook in AGENTS.md). Consumer repos pick up the change automatically on their next workflow run.

**What belongs here vs. in the consumer repo:**

| Belongs here (`projectbluefin/actions`) | Stays in the consumer repo |
|---|---|
| Shared step sequences (lint, validate, detect-changes) | Caller-specific permissions scoping |
| Third-party action pins (hadolint, install-action, paths-filter) | `secrets: inherit` decisions |
| Reusable logic used in ≥2 workflows or repos | Repo-specific Justfile recipes |
| Path-filter definitions shared across workflows | Workflow scheduling and triggers |

Never add a new inline `uses:` for a third-party action in a consumer workflow if that action is already wrapped here. Inline pins create Renovate drift across all consumer workflows - centralize them.

---

## Known workarounds

| Workaround | Location | Issue |
|---|---|---|
| `chown /run/user/$UID/containers` before login | `push-image`, `create-manifest` | Earlier `sudo podman login` can leave root-owned auth files that break later user-space login |
| `native-overlay: true` with runner Podman | `setup-runner` | A rootful `fuse-overlayfs` image mount beneath a kernel overlay can return `ESTALE` when scanned inside another container; reset storage and verify kernel overlay with no `mount_program` before building |

## Trigger patterns

**Never use a cron to run a workflow that depends on another workflow completing.** Crons embed a timing assumption that drifts and creates silent races. Use `workflow_run` with a `conclusion == 'success'` guard instead:

```yaml
on:
  workflow_run:
    workflows: ["Execute Release"]
    types: [completed]
jobs:
  my-job:
    if: github.event.workflow_run.conclusion == 'success'
```

Always add `workflow_dispatch` alongside `workflow_run` so the workflow can be triggered manually without waiting for the upstream workflow to run.
| `chmod 777` before cache save | `dnf-cache` | [actions/cache#1533](https://github.com/actions/cache/issues/1533) - root-owned files break cache agent |
| `chown ~/.sigstore` before cosign | `sign-and-publish` | Runner sigstore cache created with wrong ownership |
| podman upgraded from Ubuntu resolute | `setup-runner` | Ubuntu 24.04 podman too old for `ostree.components` annotations + `zstd:chunked` push (skipped on 26.04 runners after verifying Podman >= 5) |
| `-v $(pwd):/run/src` + `--security-opt=label=disable` | `chunka` | buildah < v1.44 drops bind-mounts without these; needed for the OCI output dir (`out/`) to survive to the final stage |
| `sudo rm -rf out` | `chunka` | Containerfile.splitter leaves `out/` dir in CWD (v0.6.0+; was `out.ociarchive` in v0.5.0); stale dir breaks re-runs |
| `sudo podman save \| podman load` | `chunka` | buildah (root) and podman (user) use separate container stores |
| `sudo buildah push --authfile ${RUNNER_TEMP}/push-auth.json` | `push-image` | `sudo podman push` cannot reach root container storage; `--authfile` bypasses `XDG_RUNTIME_DIR` inaccessible to sudo on Ubuntu 24.04 |
| Largest-free tmpdir selection + `sudo mktemp -d -p <dir>` + `sudo chmod 755` for overlay dirs | `chunka` | BTRFS volume is root-owned; default `/var/tmp` is only ~1 GB on runners with BTRFS loopback; picks `/var/lib/containers` (~49 GB) when it has more free space; `sudo mktemp` needed because the dir is root-owned |
| `sudo mktemp` for the chunkah config temp file (never a bare `mktemp`) | `chunka` | `/var/tmp` is a world-writable sticky directory (1777). A runner-owned file opened later by root (`sudo tee`) is rejected by `fs.protected_regular` (`may_create_in_sticky`, `fs/namei.c`): the caller owns neither the file nor the directory, and there is no root/CAP_FOWNER exemption. Create it as root so root owns it from the start |

### Reusable workflow caller permissions ceiling

GitHub enforces the caller's `permissions:` block as a hard ceiling for every callee job. A callee
job declaring `contents: write` is **silently downgraded** to `contents: read` if the caller only
grants `contents: read`.

**Pattern:** audit the caller's top-level `permissions:` block against every job the callee
declares, and ensure the caller grants the union of all permissions any callee job requires.

```yaml
# lifecycle-caller.yml: ceiling must include write because on-pr-lgtm inside
# lifecycle.yml calls `gh pr merge --auto`, which needs contents: write
permissions:
  issues: write
  pull-requests: write
  contents: write   # required even though most jobs only need read
```

Silent failure mode: the callee job runs without errors, but any operation that needs write
(merge, push, tag) returns a silent 403.

### PR branch rebase with conflicting intermediate commits

When a PR branch contains an intermediate "stepping stone" commit that conflicts with main,
do not attempt a full rebase of the branch. Instead:

1. Create a new branch off `origin/main`
2. `git cherry-pick <final-commit-SHA>` - skip the intermediate commit entirely
3. Resolve any conflict in the final commit (usually trivial)
4. Force-push to the PR branch

This avoids pulling obsolete intermediate state into main and produces a clean single commit.

### Issue and review workflow (Prow managed)

This repository and organization use Prow-managed issue and review controls aligned with `projectbluefin/.project/prow.yaml`. Legacy numbered queue stages (`1-triage`, `2-discussing`, `3-human-queue`, `3-clanker-queue`, `4-review`) are obsolete and retired. Use standard `/kind`, `/area`, `/triage accepted`, and `/hold` commands.
## Self-repository composition

When implementation code in this repository invokes another action or reusable workflow owned by this repository, use the self-repository prefix `$/` rather than a qualified `projectbluefin/actions/...@ref` or workspace-relative `./` reference:

```yaml
steps:
  - uses: $/bootc-build/push-image

jobs:
  gate:
    uses: $/.github/workflows/reusable-release-gate.yml
```

`$/` resolves the action or workflow from the repository and commit currently executing. This is distinct from `./`, which resolves against the caller's checked-out workspace and therefore is unsafe for reusable workflows invoked by another repository. Keep `actions/checkout` when the caller's source tree, Justfile, artifacts, or git operations are needed; `$/` does not replace a checkout used for caller-owned files.

Do not convert third-party or cross-repository references, including consumer-facing `projectbluefin/actions/...@v1` examples and references in comments that document how consumers call this repository. The syntax requires GitHub Actions runner **2.336.0 or newer**. The repository's pinned actionlint 1.7.7 predates this syntax, so `.github/actionlint.yaml` scopes parser ignores to the two affected messages until actionlint supports it. Validate with:

```bash
python3 scripts/check-self-repository-references.py
python3 -m pytest tests/test_self_repository_references.py -q
actionlint
```

### Gotcha: escaping `$` in `.github/actionlint.yaml` ignore patterns

`paths.<glob>.ignore` entries are Go regular expressions matched against the
error message text. In a YAML **single-quoted** scalar a backslash is already
literal — `''` is the only escape — so writing `'\\$/.+'` compiles to the regex
`\\$/.+` (literal backslash, then an end-of-line anchor) and silently matches
nothing. Use a single backslash:

```yaml
- 'specifying action "\$/.+" in invalid format because ref is missing'   # correct
- 'specifying action "\\$/.+" in invalid format because ref is missing'  # never matches
```

A dead ignore pattern fails open, not closed: actionlint keeps reporting and CI
stays red, so verify any new pattern locally with the same actionlint version
pinned in `.pre-commit-config.yaml` before pushing. Always confirm the ignore is
scoped rather than wholesale by checking that an unrelated injected error is
still reported.

Do not pass a bare `-ignore` flag to the actionlint pre-commit hook. `-ignore`
takes a pattern argument and will otherwise consume the next value on the
command line. Repository-wide ignores belong in `.github/actionlint.yaml`.

---

## When to Use

Use this skill when:
- Authoring a new composite action or modifying an existing one under `bootc-build/` or `.github/actions/`.
- Adding or renaming inputs, outputs, or shell steps in an action.
- Updating SHA pins for third-party actions or configuring Renovate behavior for action refs.
- Debugging CI failures or runtime quirks (such as actionlint errors, multi-line output parsing, or `GITHUB_ACTION_PATH` resolution) in composite actions.
- Planning rollouts of action changes across consuming repos via `@v1`.

## When NOT to Use

Do not use this skill to:
- Modify factory-wide release policies or promotion schedules without coordination (use `factory-operations.md`).
- Bypass the required consumer validation protocol before merging (use `consumer-validation.md`).
- Implement consumer repo build logic or Justfile recipes (use `consumer-guide.md`).

## Core Process

1. **Check existing patterns**: Review the [Action catalog](#action-catalog) and `composite-actions/action-reference.md` for similar actions and reusable patterns.
2. **Follow action structure**: Create or edit `bootc-build/<name>/action.yml` with required keys (`name`, `description`, `author`, `runs.using: "composite"`).
3. **Enforce SHA pinning rules**: Full commit SHA + release version comment for third-party actions; `@v1` for first-party actions (`projectbluefin/actions`). Never SHA-pin internal actions.
4. **Harden shell steps**: Set `shell: bash` on every run step, quote shell variables, use `set -euo pipefail` (default for composite bash), and avoid single-bracket `[` tests or `eval`.
5. **Run local validation**: Validate YAML with actionlint (`pre-commit run actionlint --all-files`) and execute unit/bats tests if scripts or helpers are touched.
6. **Execute consumer validation**: Follow the CI-fix-first workflow and consumer validation protocol before merging.

## Common Rationalizations

| Rationalization | Reality |
|---|---|
| "Floating `@v4` is fine for popular actions like `actions/checkout`." | Floating tags can be compromised or deleted. SHA pinning is an org-wide security requirement enforced by pre-commit. |
| "I'll SHA-pin our own repo reference to be extra safe." | SHA-pinning first-party refs breaks Renovate and stalls consumers; first-party actions MUST use `@v1`. |
| "It's just an internal action, so we don't need consumer validation." | All consuming repos consume `projectbluefin/actions` at `@v1`; any breaking change immediately breaks downstream builds. |
| "A subshell or inline script doesn't need quotes." | Unquoted variables cause word splitting and silent failures in filenames with spaces or empty strings. |

## Red Flags

- Floating action tags (`@main`, `@v3`, `@latest`) on third-party actions.
- SHA-pinned first-party actions (`projectbluefin/actions@<sha>`) instead of `@v1`.
- Steps missing `shell: bash`.
- Writing new scripts inside composite `run:` blocks when they exceed ~20 lines (extract to `scripts/` or a helper).
- Using `github-token: ${{ secrets.GITHUB_TOKEN }}` without providing a default or supporting the caller's token.
- Reading an image digest back from a mutable tag (`skopeo inspect :tag`) after a push: a stale registry read returns the previous image, which then gets signed. Take the digest from `buildah push --digestfile` and copy aliases from `@<digest>`.
- Modifying action inputs or outputs without checking downstream compatibility in `docs/consumer-contract.yml`.

## Verification

- [ ] Every third-party `uses:` is pinned to a 40-character commit SHA with a version comment.
- [ ] Every first-party `uses:` in workflows or composites uses `@v1` (or self-repository `$/` syntax).
- [ ] Every composite step has explicit `shell: bash`.
- [ ] `actionlint` passes locally with zero errors or warnings.
- [ ] Consumer validation protocol is satisfied if any consumer-facing action or workflow changed.
- [ ] `docs/consumer-contract.yml` is updated if action inputs/outputs were added or modified.
