---
name: reusable-workflow
description: Reference for reusable workflows in projectbluefin/actions (reusable-build.yml, reusable-release.yml, reusable-execute-release.yml). Use when authoring or debugging shared reusable workflows, wiring consuming repos, configuring multi-arch matrix builds, managing promotion gates, or auditing job permissions. Covers cross-repo action ref resolution, digest output shape, JSON array inputs, SBOM artifact naming, release modes, and permissions hardening.
metadata:
  type: reference
  context7-sources:
    - /websites/github_en_actions
---

# Reusable Workflows

The repo provides these reusable workflows:

| Workflow | Purpose |
|---|---|
| `.github/workflows/reusable-build.yml` | Full Fedora bootc image build pipeline (Path 1) |
| `.github/workflows/reusable-release.yml` | Image stable-release orchestration and Conventional Commits GitHub Release creation |
| `.github/workflows/reusable-execute-release.yml` | Stable promotion gate: resolve digest → testsuite e2e → re-verify cosign → promote tag |
| `.github/workflows/reusable-shared-ci-rerun.yml` | Re-run failed PR checks once a `[shared-ci]` incident ends |
| `.github/workflows/server-installer-test.yml` | Bluefin Server raw installer → `systemd-sysinstall` → installed target QEMU smoke test |

**Permissions hardening:** default reusable workflows to `permissions: {}` at the workflow level, then grant the minimum required scopes per job. Do not rely on workflow-level `packages: write`/`contents: write` unless every job in the file truly needs that access.

When moving an existing workflow-level grant down to its jobs, copy each job's current effective set exactly: a job-level `permissions:` block replaces the workflow-level block entirely, so a job that already has its own block never saw the workflow-level grant, and a job without one received all of it. The move shifts line numbers, so recompute every `file:line` pin in `.github/zizmor.yml` for the edited files in the same PR (`tests/test_zizmor_baseline_pins.py` fails on a drifted pin), and delete any `excessive-permissions` baseline entry the move resolves rather than leaving an empty `ignore:` (it loads as `None`).

**Token requirements (`# requires:` annotation):** Every reusable workflow annotates its `on: workflow_call` block with `# requires: PAT|App-token|any` to give callers a static contract signal:
- `# requires: any` — standard `github.token` is sufficient; caller does not need custom tokens or secrets.
- `# requires: App-token` — caller must provide GitHub App credentials (e.g. `app_id` + `private_key`).
- `# requires: PAT|App-token` — caller must provide a personal access token or GitHub App installation token (e.g. for Renovate where `github.token` cannot trigger CI on created PRs).
- `# requires: App-token|any` or `# requires: PAT|App-token|any` — `github.token` suffices for standard runs, but an App token or PAT is required when operating against protected branches or requiring review bypass.

## Contents
- [reusable-build.yml — calling from a consuming repo](#reusable-buildyml--calling-from-a-consuming-repo)
- [`server-installer-test.yml` — exported installer smoke test](#server-installer-testyml--exported-installer-smoke-test)
- [`reusable-shared-ci-rerun.yml` — re-run failed PR checks after an incident](#reusable-shared-ci-rerunyml--re-run-failed-pr-checks-after-an-incident)
- [How action refs work inside the reusable workflow](#how-action-refs-work-inside-the-reusable-workflow)
- [Tag generation and manifest scope](#tag-generation-and-manifest-scope)
- [Digest output shape](#digest-output-shape-multi-arch-safe)
- [JSON array inputs](#json-array-inputs)
- [SBOM artifact shape](#sbom-artifact-shape)
- [reusable-release.yml](#reusable-releaseyml--calling-from-a-consuming-repo)
- [reusable-execute-release.yml — stable promotion gate](#reusable-execute-releaseyml--stable-promotion-gate)

---

## `reusable-build.yml` — calling from a consuming repo

```yaml
jobs:
  build:
    uses: projectbluefin/actions/.github/workflows/reusable-build.yml@v1
    secrets: inherit
    with:
      brand_name: bluefin
      stream_name: stable
      image_flavors: '["main", "nvidia-open"]'
      architecture: '["x86_64"]'
```

### Submodule checkout with retry

`build_container` checks out the caller repository with `submodules: false` and immediately follows with `Checkout submodules with retry`. Never switch `Checkout` back to `submodules: recursive` without a retry wrapper: external submodule hosts can transiently return HTTP 5xx, and `actions/checkout`'s built-in retries give up within about a minute and fail the job before any build work starts.

The retry step:
- skips immediately with exit 0 when `.gitmodules` is absent or empty, so callers without submodules incur no extra git calls,
- runs `git submodule sync --recursive` and `git -c submodule.fetchJobs=1 -c url.https://github.com/.insteadOf=git@github.com: submodule update --init --recursive --force --depth=1` (`--depth=1` preserves shallow-clone parity with `actions/checkout`, `--force` refills any interrupted submodule worktree even when `HEAD` already matches the pin, and `insteadOf` preserves `actions/checkout`'s SSH-to-HTTPS rewrite for GitHub submodules),
- retries up to 5 attempts with linear backoff (`10s`, `20s`, `30s`, `40s`) and fails closed when all attempts are exhausted.

Covered by `tests/test_reusable_build_submodule_retry.py`, which asserts the checkout setting, step order, unchanged inputs/outputs, and executes the verbatim `run:` block against no-submodule, retry, fail-closed, and real recursive-submodule fixtures.

---

The final `check` job must list both `preflight` and `build_container` in `needs`.
GitHub exposes only direct dependencies in the [`needs` context](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#needs-context).
If preflight fails or is cancelled, the build is skipped. Since the check accepts skipped builds,
it needs the preflight result to report that failure. Run `python -m pytest tests/test_reusable_build_check_gate.py` to verify both cases.

## `server-installer-test.yml` — exported installer smoke test

This workflow owns only the GitHub-hosted runner setup: artifact download, QEMU/KVM packages, and failure-artifact upload. The consuming repository owns installer semantics through a `test-installer-artifact` Just recipe. Keep local build orchestration in a separate wrapper such as `show-me-the-future`; CI tests artifacts from the existing build job rather than rebuilding them.

The caller uploads one artifact rooted like its `dist/` directory:

```text
bluefin-server-installer-*.raw.zst
bluefin-server-pxe-vmlinuz-*
bluefin-server-pxe-initrd-*.cpio.gz
```

Then call the workflow after the producing job:

```yaml
installer-test:
  needs: build
  uses: projectbluefin/actions/.github/workflows/server-installer-test.yml@v1
  permissions:
    actions: read
    contents: read
  with:
    artifact-name: server-installer-test
```

The reusable workflow checks out the caller at the triggering revision and runs `just test-installer-artifact`. It deliberately does not use Lima: Linux GitHub-hosted runners already expose KVM, and QEMU is the runtime under test.

GitHub-hosted Ubuntu runners create `/dev/kvm` before workflow udev rules are installed, and retriggering the device does not reliably update its ownership. On the ephemeral runner, assign the device to `$USER` before invoking caller-owned, rootless QEMU commands; do not rely on a late udev rule.

Set `XDG_CACHE_HOME` to a non-hidden workspace directory before invoking the caller recipe. `upload-artifact` does not reliably expand `~` in path globs, and its hidden-file filtering can silently discard `~/.cache` evidence.

Upload only `serial.log` from the retained work directory. The directory also contains multi-gigabyte raw disk images; uploading the directory wastes storage and can consume the job timeout while reporting a failure.

---

## `reusable-shared-ci-rerun.yml` — re-run failed PR checks after an incident

When an outside service breaks CI (Sigstore's Rekor, a registry, a mirror), the hive files a
`[shared-ci]` incident in the affected repository. The hive's own sweep can re-run the failed PR
jobs for some repositories, but not for the projectbluefin ones: that needs Actions write on its
App, which was refused by owner decision. A workflow's own `github.token` can re-run jobs in its
own repository, so this workflow replaces the App requirement.

Call it hourly from each consumer. It takes no inputs and needs only `github.token`:

```yaml
name: Re-run CI after a shared outage
on:
  schedule:
    - cron: '23 * * * *'
  workflow_dispatch:
permissions: {}
jobs:
  rerun:
    permissions:
      actions: write
      checks: read
      issues: read
      pull-requests: write
      contents: read
    uses: projectbluefin/actions/.github/workflows/reusable-shared-ci-rerun.yml@v1
```

How it decides:

- Incidents are open issues authored by `hivecommons-hive[bot]` whose title starts with
  `[shared-ci]`; a matching issue from any other author is ignored.
- The affected check is the incident body's `- Check:` bullet, with backticks stripped and any
  trailing note (`red on main, ...`) dropped. Older incidents without that bullet fall back to
  the first bullet of their `## Affected checks` section.
- An incident is over only when the newest completed run of that check on the default branch
  started after the issue opened and concluded `success`. Runs are read from every
  default-branch commit since the issue opened (up to the newest 100) and from the commit that
  was the tip when it opened (where a re-run of the red job recovers), not just the current
  tip, and the outage is taken to have ended at the first success of the trailing run of
  successes; later passes on the default branch do not move that point.
- A PR qualifies only when the newest check run on its head SHA concluded `failure` and its
  `completed_at` is later than the incident's `created_at` and its `started_at` is earlier than
  the `started_at` of that first recovering default-branch success. A failure from
  before the incident belongs to an older one; a failure that started after the outage ended is
  an ordinary failure and is left alone, even while the incident issue stays open; a pass needs
  nothing.
- The run to re-run comes from the check run's `details_url`. A check name that does not map to
  a single Actions run there is skipped with a warning, never guessed at.

It leaves one comment per PR per incident, starting with
`<!-- hive-shared-ci-rerun-<n> -->`. The hive's sweep writes the same marker, so both sides stop
at the same PR. It never closes the incident and never comments on it; that stays with people and
the hive. It does not check out any pull request and changes no code, branch or label.

The inline shell is covered by `tests/test_shared_ci_rerun.py`, which extracts the `run:` block
and drives it with a stand-in `gh` on `PATH`.

---

## How action refs work inside the reusable workflow

When a consuming repo calls the workflow:
- `github.repository` = the **caller's** repo (e.g. `projectbluefin/bluefin`)
- `actions/checkout` checks out the **caller's** code into `GITHUB_WORKSPACE`
- `just` commands run against the **caller's** Justfile — this is intentional

### Self-repository syntax

For implementation-time calls owned by this repository, use the self-repository prefix:

```yaml
uses: $/bootc-build/setup-runner
uses: $/.github/workflows/reusable-release-gate.yml
```

`$/` resolves the action or reusable workflow from the repository and commit that owns the running workflow. It prevents a reusable workflow called by a consumer from accidentally resolving `./` paths against the consumer's checked-out workspace, and avoids stale self-repository SHA pins. GitHub-hosted runners must provide runner version 2.336.0 or newer for this syntax.

Use `$/` only for same-repository implementation references. Keep third-party actions and cross-repository calls fully qualified and pinned as required. Keep consumer-facing examples such as `projectbluefin/actions/.github/workflows/reusable-build.yml@v1` unchanged: those are the public interface. Checkouts remain required whenever caller source, Justfiles, artifacts, or git operations are used.

Do not migrate references in comments, documentation examples, or shell commands that inspect consumer-facing `projectbluefin/actions/...@v1` calls. A focused regression test (`tests/test_self_repository_references.py`) scans active implementation YAML under `.github/`, `actions/`, and `bootc-build/`; run it after changing composition refs. Validate both the focused test and YAML/actionlint checks; the repository's pinned actionlint 1.7.7 needs the scoped `.github/actionlint.yaml` compatibility ignores until native `$/` parsing support lands.

**Commit-bound E2E evidence:** `reusable-release-gate.yml` reads the latest status whose context matches `e2e_status_context` from the source commit named by `head_sha`. A producer workflow triggered through `workflow_run` must publish that status explicitly on `github.event.workflow_run.head_sha`; the producer run's own `head_sha` belongs to the default-branch workflow definition and does not identify the tested source commit.

Pin GitHub-hosted Linux jobs to explicit runner labels (`ubuntu-24.04` / `ubuntu-24.04-arm`) instead of `ubuntu-latest`, and set `timeout-minutes` on every lightweight helper job (`preflight`, `check`, `collect-digests`, release/validation/report jobs). The build matrix itself gets the longer explicit timeout because it can otherwise hold a runner indefinitely when podman or registry operations hang.

---

## Tag generation and manifest scope

`reusable-build.yml` intentionally keeps tag generation in the caller repo by running `just generate-build-tags` instead of `bootc-build/generate-tags`. That is part of the Path 1 Justfile contract, alongside `image_name`, `generate-default-tag`, `build-ghcr`, and `tag-images`.

`bootc-build/generate-tags` exists for Path 2 / à la carte pipelines that want the shared default tag policy without adopting the full reusable workflow contract.

`bootc-build/create-manifest` is also a Path 2 building block today. The reusable workflow builds and pushes per-architecture images and emits digests, but it does **not** assemble or push a multi-arch manifest index; callers that need a manifest job should add an explicit follow-on `create-manifest` step in their own workflow.

### `publish_stream_tag` and the e2e gate

`publish_stream_tag` (string, default `"true"`) decides whether the mutable stream pointer (`:testing`, `:stable`, `:stable-daily`, `:latest`) is pushed at build time. Consumers that gate the stream tag behind a post-build e2e job pass `"false"`; a separate `promote-to-testing`-style job then does `skopeo copy @digest → :testing` only after the suites pass.

**The alias tag list already contains the stream tag.** `just generate-build-tags` emits `<stream> <stream>-<version> <stream>-<date>` — the bare stream tag is `alias_tags[0]`, not a separate value. So gating cannot be implemented by only choosing a different `push_default`: the stream tag must be *filtered out of the tag list itself*. Any future edit to `compute-push-tags` must keep that filter, and the guard in `tests/bats/test_compute_push_tags.bats` must be updated in the same change.

**Compare string inputs explicitly.** `publish_stream_tag` is `type: string`, so `if: inputs.publish_stream_tag` is truthy even for `"false"`. Always compare against the literal (`== 'true'` in an `if:`, `[[ "$X" == "true" ]]` in bash) and fail closed on any value that is not exactly `true` or `false`.

---

## Digest output shape (multi-arch safe)

The `digests` output is a nested JSON map: `{ "image-name": { "platform": "digest" } }`. Platform keys use OCI names (`amd64`, `arm64`), mapped from runner architecture names (`x86_64`, `aarch64`) during artifact writing. Single-arch builds produce one platform key per image; multi-arch builds produce one per architecture.

This shape is directly compatible with `create-manifest`'s `digests-json` input — callers can iterate the outer map and pass each inner object to `create-manifest` without reshaping.

The digest artifact files use pipe-delimited format (`image_name|oci_platform|digest`) so that the `collect-digests` job can build the nested structure without key collisions across architectures.

---

## JSON array inputs

Any input consumed via `fromJson()` must be valid JSON. That means string items inside the array must use **double quotes**.

Always use **single outer quotes** with **double-quoted inner strings**:

```yaml
# ✅ correct
image_flavors: '["main", "nvidia-open"]'
architecture: '["x86_64", "aarch64"]'
install-tools: '["just", "cosign", "oras", "syft"]'
```

Wrong:

```yaml
# ❌ wrong — invalid JSON, fromJson() will fail
architecture: "['x86_64']"
```

The reusable workflow's `architecture` input is the concrete pattern to follow because the matrix parses it with `fromJson(inputs.architecture)`. Use `architecture: '["x86_64"]'` or `architecture: '["x86_64", "aarch64"]'`, never single-quoted strings inside the JSON array.

---

## SBOM artifact shape

The workflow stages SBOMs as `IMAGE_NAME.sbom.json` (flat rename from `sbom_out/IMAGE_NAME/sbom.json`) before upload. The `generate-release.yml` workflow expects this `*.sbom.json` glob shape.

SBOM generation and upload run for every non-PR build except the `testing` stream, where they are opt-in (see below). That exception carries a cost a consumer has to weigh: weekly promotions retag testing digests directly to production tags, so a consumer that promotes from testing without opting in ships promoted images with no signed SBOM referrer. Opt in with `rechunk: 'true'` unless the runner cannot survive Syft on those images.

**Testing-stream skip and the `rechunk` opt-in.** By default the workflow skips SBOM generation/upload, `Apply package update-interval xattrs`, and `Rechunk Image` on the `testing` stream: Syft OOM-kills the runner by mmapping large OCI images, and rechunking would re-introduce the same memory pressure. A consumer whose testing images are small enough can opt back in with `rechunk: 'true'`, which re-enables all three step groups and the rechunk-metadata verification for testing builds. Treat `rechunk` like `publish_stream_tag`: it is a string input, so compare explicitly (`inputs.rechunk == 'true'`), never truthy-check it. Secureboot Check stays skipped on the testing stream regardless.

---

## Promotion gate E2E contract

`reusable-release-gate.yml` requires producer-published, commit-bound evidence
rather than inferring provenance from a `workflow_run` record. It accepts only
statuses created by the GitHub Actions integration (app ID `15368`), so a user-
authored status with the same context cannot authorize promotion. The caller
must:

- pass the exact promotion source SHA as `head_sha`
- configure a non-empty `e2e_image` and keep `run_e2e: true`
- publish `success` or `failure` on that SHA under `e2e_status_context`
- publish success only after every required E2E suite passes and the tested
  digest becomes the mutable source tag consumed by the release gate

An absent status is a neutral waiting state: digest and signature checks still
run, the PR receives `release/pending`, but the workflow stays green and does
not enqueue. An explicit producer failure, digest failure, or signature failure
fails closed, marks `release/blocked`, and opens or updates a `priority/important-soon`
issue. A later passing gate closes that issue. Because status is attached to an
immutable commit, it remains valid for that commit and needs no age-based
revalidation.

`reusable-promote-squash.yml` runs the release gate only when
`enqueue_promotion` is true. Refresh-only events maintain the PR, remove stale
release labels, and do not post the required `validate` status. After the gate
reports `ready=true`, the enqueue job posts `validate` and enrolls the PR. Queue
and auto-merge enrollment are idempotent, and the single exact `do-not-merge`
decision is shared by validation and enrollment.

`enqueue_promotion` answers "does this run enroll the PR"; `auto_merge` answers
"does anything ever merge this PR without a human". Only `auto_merge` reaches the
rendered PR body. Do not forward the cadence flag in its place: the body is
re-rendered on every refresh event, and in the bluefin model those events all
carry `enqueue_promotion: false`, so the PR would advertise a human merge for the
whole week between release windows and drop the `do-not-merge` instruction
exactly while it is the actionable one. A repository whose promotion PR really is
merged by hand pins `auto_merge: false` alongside its `enqueue_promotion: false`.

Release callers that resolve mutable source tags may pass `source_branch` to
`reusable-execute-release.yml`. Before resolving tags, it requires that branch's
current tree to match `fast_forward_sha`; a concurrent source advance fails
closed. Recovery callers can omit `source_branch` after independently selecting
and verifying the intended source digest.

---

## `reusable-release.yml` — calling from a consuming repo

### Image stable-release mode (artifact path)

Use this when your build workflow uploads a `*.sbom.json` artifact via `reusable-build.yml`:

```yaml
jobs:
  release:
    uses: projectbluefin/actions/.github/workflows/reusable-release.yml@v1
    secrets:
      github_token: ${{ secrets.GITHUB_TOKEN }}
    with:
      stream_name: stable
      build_workflow: build-image-stable.yml
      build_branch: stable
      image: ghcr.io/projectbluefin/bluefin
      project_name: Bluefin
      cert_identity_regexp: ^https://github\.com/projectbluefin/(bluefin|actions)/\.github/workflows/
      notable_packages: >-
        [
          {"sbom_name": "kernel",         "label": "Kernel"},
          {"sbom_name": "gnome-shell",    "label": "GNOME Shell"},
          {"sbom_name": "mesa-filesystem","label": "Mesa"},
          {"sbom_name": "flatpak",        "label": "Flatpak"},
          {"sbom_name": "systemd",        "label": "systemd"}
        ]
```

This mode finds the latest successful build run for the requested stream that was not started by a `pull_request*` event, downloads the uploaded SBOM artifact, resolves the current image digest, and calls `bootc-build/create-release` to publish the GitHub Release. The reusable workflow owns the `production` environment gate and grants only `contents: write` plus `actions: read` to the image release job. Both image modes canonicalize the `image` input (strip a `docker://` prefix, lowercase) before any `skopeo` or Syft call, because OCI repository names must be lowercase and `github.repository_owner` preserves an owner's display case.

**Bind the Git tag and notes to the promoted commit.** For either image mode,
pass `target_sha` from the promotion's locked source SHA, not the caller's
`github.sha` or the latest build run. `checkout_ref` controls only the local
checkout. [Generated notes](https://docs.github.com/en/rest/releases/releases#generate-release-notes-content-for-a-release)
and [`gh release create`](https://cli.github.com/manual/gh_release_create) need
separate targets. Both ignore the target for an existing tag, so a conflicting
same-day tag fails rather than moving it. Use the workflow's `release_tag`
output for subsequent edits, not the newest release in the repository.
An explicit `target_sha` always takes precedence and does not select an SBOM.
Without it, the release uses the repository default branch unless artifact binding selects a build.

**Bind the SBOM to the released image with `sbom_digest_binding`.** By default the newest successful build run and the image digest are resolved independently, so a build that finishes between promotion and release can publish its package inventory on an older image's release, and a failed artifact download becomes an empty SPDX placeholder. Set `sbom_digest_binding: true` to make the selection follow the image:

```yaml
    with:
      stream_name: stable
      build_workflow: build-image.yml
      build_branch: main
      sbom_artifact: sbom-finpilot
      sbom_digest_binding: true
      # ... other inputs
```

With binding on, the workflow resolves `<image>:<stream_name>` with `skopeo inspect`, lists up to 100 successful `<build_workflow>` runs on `<build_branch>`, skips `pull_request*` runs (a fork's pull request can share the branch name and upload an artifact claiming the released digest), and downloads each remaining run's `<sbom_artifact>` until one contains an `image-digest` file whose content equals that digest. The release instructions use the matched digest. When the caller omits `target_sha`, the tag and generated notes use the same run’s `headSha`, even if a newer build has finished. If the digest cannot be resolved, or no retained artifact carries it, the job fails before the release is created instead of publishing a placeholder, and the SBOM artifact download is no longer `continue-on-error`. The build workflow must write the pushed digest to `image-digest` at the artifact root and upload it inside the SBOM artifact (finpilot's `sbom` step does this); the separate `image-digest-*` artifacts uploaded by `reusable-build.yml` do not satisfy this contract. Leave the default (`false`) when the artifact has no `image-digest` file: binding on with no match fails the release.

Image release notes also embed the latest testsuite desktop screenshot at:
`https://projectbluefin.github.io/testsuite/screenshots/<slug>-smoke-latest.png`
where `<slug>` is the image ref with the registry/org prefix removed and `:` replaced by `-`
(for example `ghcr.io/projectbluefin/bluefin:stable` → `bluefin-stable`).

### Image inline-SBOM mode (promote-from-testing path)

Use `generate_sbom_inline: true` when promotion retags a testing image directly (no intermediate build run with a SBOM artifact to download). The workflow scans the promoted image straight from the registry with Syft (`registry:<image>:<stream>`, `--scope squashed`, `--parallelism 1`, `--override-default-catalogers rpm-db-cataloger`). It does not `skopeo copy` to a local OCI archive — that path OOM-killed standard runners on large desktop images. Syft runs on a separate runner in the `inline-sbom` job (`continue-on-error: true`, 20-minute timeout, `contents: read`) and uploads the result as the `inline-sbom-<stream>` artifact. `image-release` downloads it with `continue-on-error: true` and falls back to a minimal valid SPDX document when the download fails, so a scan failure — even one that kills the scan runner — never blocks the release. The digest used in release instructions comes from `skopeo inspect`, not from the SBOM.

```yaml
    with:
      stream_name: stable
      image: ghcr.io/projectbluefin/bluefin
      generate_sbom_inline: true
      checkout_ref: main
      # ... other inputs
```

**Do NOT use `generate_sbom_inline: true` for BST-built images** (e.g. dakota). BST images have no RPM/dpkg database — Syft returns 0 or 1 packages. Use the artifact path instead and upload the BST-native SBOM (from `just sbom` / `buildstream-sbom`) with a static artifact name.

### `notable_packages` — SPDX name reference

`sbom_name` must match the exact `name` field in the SPDX packages array. Values differ by image type:

| Package | Fedora/CentOS RPM (`sbom_name`) | BST/GNOME OS (`sbom_name`) |
|---|---|---|
| Kernel | `kernel` | `linux` |
| GNOME Shell | `gnome-shell` | `gnome-shell` |
| Mesa | `mesa-filesystem` | `mesa` |
| Flatpak | `flatpak` | `flatpak` |
| systemd | `systemd` | `systemd` |
| bootc | `bootc` | `bootc` |

Unmatched entries are silently skipped — no error. Verify against a real SBOM if the Key Components table is empty.

### Variants table (multi-image promotions)

`reusable-release.yml` generates release notes for a single primary image. For repos that promote multiple variants (e.g. `bluefin` + `bluefin-nvidia`), add a `post-release-variants` job that prepends a digest table after `release-notes` completes. See `projectbluefin/bluefin:.github/workflows/execute-release.yml` for the reference implementation.

## `reusable-execute-release.yml` — stable promotion gate

Promotes one or more OCI variants (e.g. `:testing` → `:stable`) for bootc image repos. The workflow resolves the source digest once, optionally runs testsuite e2e against that exact digest, then re-verifies cosign and promotes the same digest to the target tag. The digest is never re-resolved after the gate, eliminating TOCTOU drift between test and promotion.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `registry` | no | `ghcr.io/projectbluefin` | Registry prefix for image refs |
| `variants` | **yes** | — | JSON array of `{image, source_tag, target_tag}` objects |
| `cosign_identity_regexp` | **yes** | — | Cosign certificate identity regexp for re-verification |
| `fast_forward_branch` | no | `''` | Branch to fast-forward after promotion (e.g. `main`) |
| `fast_forward_sha` | no | `github.sha` | SHA to fast-forward the branch to |
| `tag_name` | no | `''` | Release tag for Discord notification |
| `run_release_gate` | no | `true` | Run testsuite e2e against the candidate digest before promotion |
| `gate_suites` | no | `smoke,common` | Comma-separated suites for the release gate |
| `gate_extra_tags` | no | `''` | Behave tag expression appended to the gate's tag filter (testsuite `extra-tags`), e.g. `~@orca` to exclude a group the image does not ship yet |
| `gate_test_ref` | no | `v1` | Testsuite ref the gate runs; pin to the commit your pre-release E2E validated so the gate cannot drift |

### Caller example

```yaml
jobs:
  execute:
    uses: projectbluefin/actions/.github/workflows/reusable-execute-release.yml@v1
    secrets: inherit
    permissions:
      actions: read
      contents: write
      issues: write
      packages: write
      pull-requests: write
    with:
      registry: ghcr.io/projectbluefin
      variants: >-
        [
          {"image":"bluefin","source_tag":"testing","target_tag":"stable"}
        ]
      cosign_identity_regexp: ^https://github\.com/projectbluefin/(bluefin|actions)/\.github/workflows/
      gate_suites: smoke,common
```

### Gate behavior

- The gate runs one matrix job per variant, so multi-variant promotions test each image independently.
- The e2e job calls `projectbluefin/testsuite/.github/workflows/e2e.yml` pinned to the current `v1` SHA.
- The image ref passed to testsuite uses the digest resolved in the `resolve` job (`ghcr.io/projectbluefin/<image>@sha256:…`), not the source tag.
- Set `run_release_gate: false` only as an emergency escape hatch; changing the default affects every consumer of this reusable workflow.

### Permissions

The caller must grant `packages: write` so the nested testsuite workflow can push desktop-screenshot OCI artifacts. The promotion job itself needs `contents: write`, `issues: write`, `packages: write`, and `pull-requests: write` for the release mechanics.

---

### Legacy semver mode

```yaml
jobs:
  release:
    uses: projectbluefin/actions/.github/workflows/reusable-release.yml@v1
    secrets:
      github_token: ${{ secrets.GITHUB_TOKEN }}
    with:
      tag: ${{ github.ref_name }}   # e.g. v1.2.3
      # draft: false                # optional
      # prerelease: false           # optional
      # cliff-config: cliff.toml    # optional; defaults to repo root
```

The legacy semver mode checks out with `fetch-depth: 0` (required by git-cliff), runs `generate-release-notes`, and creates a GitHub Release with the generated body.

**`cliff.toml` requirement:** a `cliff.toml` must exist in the caller's repo root (or override via `cliff-config` input). A factory-wide config is available at the root of this repo and can be copied verbatim.

---

## `reusable-execute-release.yml` — stable promotion gate

Promotes one or more OCI variants (e.g. `:testing` → `:stable`) for bootc image repos. The workflow resolves the source digest once, optionally runs testsuite e2e against that exact digest, then re-verifies cosign and promotes the same digest to the target tag. The digest is never re-resolved after the gate, eliminating TOCTOU drift between test and promotion.

### Testsuite e2e pin — keep aligned with testsuite's managed `v1` tag

The `release-gate` job calls `projectbluefin/testsuite/.github/workflows/e2e.yml@<SHA> # v1`. The testsuite repo manages a floating `e2e.yml@v1` tag (advanced by its `update-v1-tag.yml` workflow) rather than pinning a SHA itself. This repo's pin must therefore match the SHA that testsuite's `v1` tag currently resolves to. The two workflows execute the same testsuite e2e code — a consumer repo at PR time, the release gate at promotion time. A drift between them means the gate and consumer CI can disagree on the same image.

> **Source of truth is the testsuite repo itself.** `projectbluefin/bluefin` previously mirrored testsuite's `@v1` tag in its `run-testsuite.yml`, but that repo was archived in September 2026. Always resolve the SHA directly against `projectbluefin/testsuite` — never against the archived bluefin repo.

To verify alignment before merging a change to this workflow, resolve testsuite's `v1` tag to the SHA it points at and confirm the in-repo pins match that SHA:

```bash
# The pins in this repo (release gate, migration-test, upgrade-test) — all must be one SHA:
grep -n 'testsuite.*e2e.yml@' .github/workflows/*.yml

# What testsuite's floating @v1 tag actually resolves to (the source of truth).
# Lightweight tag: one `refs/tags/v1` line with the commit SHA.
# Annotated tag: also prints `refs/tags/v1^{}` — use that peeled commit SHA.
git ls-remote --tags https://github.com/projectbluefin/testsuite 'v1*'
```

If the in-repo pin differs from the commit SHA `v1` resolves to, bump this workflow's pin to that SHA in the same PR (and every in-repo caller — see below). Do not trust the `# v1` version comment — verify the SHAs themselves. The testsuite `v1` tag auto-tracks `main` on every testsuite merge, so the managed tag advances independently of this pin; the pin is the SHA the gate actually executes and must be a deliberate, verified match.

Every in-repo caller of testsuite `e2e.yml` (`reusable-execute-release.yml`, `migration-test.yml`, `upgrade-test.yml`) uses the same SHA and the same `# v1` version comment. Renovate reads the version comment as the tracked ref, so a caller with a different comment (e.g. `# main`) is updated on a separate track — or not at all — and drifts from the release gate. When bumping the pin, update all callers in the same PR.

### Gate behavior

- The gate runs one matrix job per variant, so multi-variant promotions test each image independently.
- The image ref passed to testsuite uses the digest resolved in the `resolve` job (`ghcr.io/projectbluefin/<image>@sha256:…`), not the source tag.
- Set `run_release_gate: false` only as an emergency escape hatch; changing the default affects every consumer of this reusable workflow.

### Permissions

The caller must grant `packages: write` so the nested testsuite workflow can push desktop-screenshot OCI artifacts. The promotion job itself needs `contents: write`, `issues: write`, `packages: write`, and `pull-requests: write` for the release mechanics.

---

## When to Use

Use this skill when:
- Authoring, maintaining, or debugging the shared reusable workflows (`reusable-build.yml`, `reusable-release.yml`, `reusable-execute-release.yml`).
- Integrating a consumer repository with `reusable-build.yml` (Path 1 consumer integration).
- Configuring JSON array inputs for matrix builds, architectures, or flavor lists.
- Hardening permissions on reusable workflow caller jobs and step definitions.
- Aligning testsuite e2e pins between `reusable-execute-release.yml` and consumer repos.

## When NOT to Use

Do not use this skill to:
- Learn individual composite action interfaces or implementations (use `composite-actions.md` and `action-reference.md`).
- Implement consumer repo custom Justfiles (use `consumer-guide.md`).
- Manage high-level promotion schedules and 2-human approval gates (use `factory-operations.md`).

## Core Process

1. **Review workflow contract**: Check `workflow_call` triggers, inputs, and secrets required by the reusable workflow.
2. **Apply permissions hardening**: Set top-level `permissions: {}` and grant minimum required permissions on each individual job.
3. **Use self-repository syntax**: Reference internal actions using `$/bootc-build/<name>` rather than hardcoded repo refs.
4. **Preserve multi-arch digest shapes**: Ensure build jobs emit immutable image digests rather than mutable tags.
5. **Verify pins across repos**: Ensure external pins (like testsuite e2e) match the caller repos exactly.
6. **Validate with actionlint**: Run `actionlint` locally before submitting PRs.

## Common Rationalizations

| Rationalization | Reality |
|---|---|
| "Top-level `permissions: write-all` is easier for reusable workflows." | Reusable workflows inherit wide permissions if set at the top level; per-job least privilege prevents token compromise. |
| "A tag is fine as an output instead of a digest." | Tags are mutable and introduce race conditions (TOCTOU) between testing, signing, and promotion; digests are immutable. |
| "The e2e pin comment matches, so the SHA must match." | Comments can drift from actual commit SHAs; always compare SHA hashes directly via git or the API. |

## Red Flags

- Top-level workflow permissions granting write access globally across all jobs.
- Passing bare unvalidated JSON strings into matrix dimensions without decoding.
- Resolving image digests multiple times across gates instead of carrying a single resolved digest.
- Mismatched `projectbluefin/testsuite` e2e pins between the release gate and consuming repos.
- `secrets: inherit` on a call to a reusable workflow that reads no `secrets.*`. `GITHUB_TOKEN` is always available to the called workflow, and keyless `cosign verify` needs no secret. Pass only the secrets the called workflow reads, by name. This requires the called workflow to declare them under `on.workflow_call.secrets`; `reusable-execute-release.yml` does not declare `DISCORD_RELEASES_WEBHOOK` yet, so its callers still need `secrets: inherit` for release notifications.

## Verification

- [ ] Top-level `permissions: {}` is set on the workflow.
- [ ] Each job specifies only the exact permissions needed for its execution.
- [ ] Internal composite action invocations use `$/bootc-build/...` self-repo syntax.
- [ ] Output digests are verified immutable SHA-256 strings (`sha256:...`).
- [ ] Actionlint and consumer contract checks pass without errors.
- [ ] Every reusable-workflow call in this repository's workflows passes only the secrets the called workflow reads, by name; `.github/zizmor.yml` has no `secrets-inherit` entry.
