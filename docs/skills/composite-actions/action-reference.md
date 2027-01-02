---
name: composite-actions-reference
description: Full action-by-action reference for all bootc-build composite actions. Use when implementing, configuring, or debugging any specific action in bootc-build/ (setup-runner, dnf-cache, preflight, push-image, sign-and-publish, chunka, rechunk, apply-pkg-intervals, ghcr-cleanup, detect-changes, validate-pr, scan-image, generate-release-notes, create-release, validate-pr-title, generate-tags, create-manifest). Covers inputs, outputs, environment requirements, quirks, and integration examples.
metadata:
  type: reference
  context7-sources:
    - /websites/github_en_actions
---

# Action-by-Action Reference

Detailed reference for each action in `bootc-build/`. For authoring conventions (SHA pinning, shell
patterns, github-token pattern), see the parent [`composite-actions.md`](../composite-actions.md).

## Contents
- [setup-runner](#setup-runner)
- [dnf-cache](#dnf-cache)
- [preflight](#preflight)
- [push-image](#push-image)
- [generate-tags](#generate-tags)
- [create-manifest](#create-manifest)
- [sign-and-publish](#sign-and-publish)
- [chunka](#chunka)
- [rechunk](#rechunk)
- [apply-pkg-intervals](#apply-pkg-intervals)
- [ghcr-cleanup](#ghcr-cleanup)
- [detect-changes](#detect-changes)
- [validate-pr](#validate-pr)
- [scan-image](#scan-image)
- [generate-release-notes](#generate-release-notes)
- [create-release](#create-release)
- [validate-pr-title](#validate-pr-title)

---

## `setup-runner`

Sets up a GitHub Actions runner for bootc image building. Two storage backends:

- `btrfs` (default): mounts a BTRFS volume at `/var/lib/containers` via `ublue-os/container-storage-action`
- `remove-software`: frees disk by nuking Android/Haskell/dotnet toolchains

Upgrades podman from Ubuntu **resolute** (26.04) on `ubuntu-24.04` runner images because stock noble ships Podman 4.9.x, which is too old to support layer annotations (`ostree.components`) and `zstd:chunked` push. On `ubuntu-26.04` runner images, setup-runner verifies the runner already ships Podman 5.x or newer and skips the resolute apt source. Any other runner image fails fast with an actionable error.

Installs optional tools (`just`, `cosign`, `oras`, `syft`) via `install-tools` JSON array input.

### Cached Ubuntu packages

`apt-packages` accepts space-separated Ubuntu package names (default `""`, no extra
install). For example, set `update-podman: "false"` and
`apt-packages: qemu-system-x86` to prepare a VM runner. Packages install with
`--no-install-recommends` from the runner's own Ubuntu sources, **before** adding
the resolute source. This works independently of the Podman upgrade on both
Ubuntu 24.04 and 26.04. Release selectors, versions, and apt options are not
accepted as package names.

Both installs use `setup-runner/apt-cache.sh`: on a hit, restore the staged `.deb`
archives and package lists, then install with `--no-download` and **no** `apt update`,
so a usable cache survives Ubuntu mirror outages. The cache is never a trust root:
each cached `InRelease` must verify with the runner's apt keyrings (`gpgv`), every
cached list in its group must match the signed hashes, and only verified lists are
restored. A list apt keeps recompressed locally (for example `…_Packages.lz4`) is checked by
hashing its decompressed content against the signed uncompressed entry. Each cached `.deb` is copied only if its SHA256 is in
a verified list, because apt compares only the size of a file already in its archive folder. If verification or the
offline install fails, the script falls back to the retry/timeout-protected
`apt update` and install, which fails if the mirror is down. The log says why: one line
per cached `InRelease` (verified, or which file failed), and on a fallback a
`apt cache: N package(s) not in the cache` group listing the `.deb`s apt still wanted.
Misses stage only regular `.deb` and list files, excluding locks and working directories,
then chown the staging folder to the runner user. Never cache the root-owned apt
directories directly: unreadable lock/partial files make cache saves fail. Also
preserve downloaded packages with `-o APT::Keep-Downloaded-Packages=true`;
`apt` otherwise deletes them. The `Binary::apt::` form does not work on the
command line: apt folds that subtree in before it parses `-o`, so the option
is never read, the saved cache lacks the packages, and every hit fell back
online.

Native keys start with `apt-pkgs-v2-`; Podman keys start with `apt-resolute-podman-v2-`.
`v2` retires the entries saved before the packages were kept.
Both include `ImageOS`, architecture, `ImageVersion`, the hash of the sorted
native package list, and the ISO week. Image version isolation matters because
preinstalled dependency versions change between runner images. The native list
also affects Podman's dependency baseline when both installs run. Do not add
broad restore prefixes: lists and archives from another image or package set
may not match. Cache entries are immutable; a stale entry only
causes re-downloads until the key rotates.

For hosted validation, run the same caller twice on fresh runners in the same
week and image version: confirm the first saves successfully, and the second
reports a hit, skips `apt update`, downloads no package bytes, and prints the expected
tool versions. Test the native-only input separately from the resolute upgrade.

References: [cache restore outputs](https://github.com/actions/cache/blob/main/restore/README.md#outputs)
and [cache save inputs](https://github.com/actions/cache/blob/main/save/README.md#inputs).

### Native rootful overlay mode

Set `native-overlay: "true"` when a build mounts a rootful Podman image, places a kernel overlay
on that mount, and then bind-mounts the result into another container. GitHub runner images can
configure their static Podman bundle with `fuse-overlayfs`; that nested FUSE → kernel overlay →
container path can fail directory walks with `ESTALE` (`Stale file handle`).

Native-overlay mode is opt-in and destructive to existing **rootful** Podman state. It:

1. requires the runner's Podman 5.x or newer;
2. runs `sudo podman system reset --force` while the old storage configuration is active;
3. replaces `/etc/containers/storage.conf` with a rootful native-overlay configuration;
4. removes the stale `overlay/.has-mount-program` marker;
5. scrubs `XDG_RUNTIME_DIR` from every rootful Podman call and sweeps root-owned leftovers out
   of the user runtime dir (GitHub runners' sudo preserves the variable, so rootful Podman
   would otherwise drop root-owned crun state into `/run/user/<uid>` and break every later
   rootless Podman invocation with `EACCES`);
6. fails unless `sudo podman info` reports the `overlay` driver and no `mount_program` graph
   option. The `Native Overlay Diff` status is diagnostic only and a `false` value produces a
   notice, not a failure: when the kernel's overlay module has `redirect_dir` enabled (the
   Ubuntu default), containers/storage falls back to naive diff computation while still
   mounting layers with kernel overlayfs.

Combine it with `update-podman: "true"` when the consumer requires Podman 5 on every hosted
runner. Runner images that predate the static Podman bundle ship apt Podman 4.9.3, which fails
the version gate unless Resolute packages are installed. On `ubuntu-26.04` runners, `update-podman: "true"`
verifies the runner's Podman is already version 5 or newer and skips the Resolute apt source as a no-op.
Images that include the bundle keep `/usr/local/bin/podman` ahead of the Resolute packages on `PATH`
(including sudo's `secure_path`); normalizing that mixed stack is a separate concern from this mode. Use
`update-podman: "false"` only when the caller can rely on the runner-provided Podman already
being version 5 or newer on any runner image.

Do not merely delete `mount_program` from the runner configuration: the FUSE-only `fsync=0` mount
option and containers/storage's persistent mount-program marker must be removed too.

```yaml
- uses: projectbluefin/actions/bootc-build/setup-runner@v1
  with:
    storage-backend: btrfs
    update-podman: "true"
    native-overlay: "true"
    install-tools: '["just"]'
```

References: [containers-storage.conf `mount_program`](https://github.com/containers/storage/blob/main/docs/containers-storage.conf.5.md#storage-options-for-overlay-table),
[`podman system reset`](https://github.com/containers/podman/blob/main/docs/source/markdown/podman-system-reset.1.md),
and [containers/storage native-overlay detection](https://github.com/containers/storage/blob/main/drivers/overlay/overlay.go).

---

## `dnf-cache`

Wraps `actions/cache/restore` and `actions/cache/save` for the buildah layer cache at `/var/tmp/buildah-cache-*`.

**Known workaround:** cache save requires recursively `chmod 777` on every matching `/var/tmp/buildah-cache-*` directory before the save step — buildah may create multiple numbered cache directories, not just `-0`; see [actions/cache#1533](https://github.com/actions/cache/issues/1533). This is intentional, not a bug.

**Empty-glob guard (cold build):** the `chmod` loop must use `if [[ -d "$d" ]]; then ... fi` rather than `[[ -d "$d" ]] && cmd`. On a cold build where no `/var/tmp/buildah-cache-*` directory exists yet, bash expands the glob to the literal string, `[[ -d "..." ]]` returns false, and the `&&` chain propagates that as a non-zero exit even under `set -e`. The `if` form treats the false branch as a no-op.

Restore behavior should include two fallback tiers: first a flavor-scoped restore key (`${{ runner.os }}-${{ inputs.architecture }}-buildah-<flavor>-` when `image-flavor` is set, or `${{ runner.os }}-${{ inputs.architecture }}-buildah-<cache-name>-` otherwise) for partial matches within the same flavor/version family, then the broader `${{ runner.os }}-${{ inputs.architecture }}-buildah-` fallback.

Save behavior should be guarded with `always() && !cancelled()` so failed builds still persist downloaded packages for the next retry.

Cache key format: `Linux-<arch>-buildah-[<flavor>-]<cache-name>`. Pass `image-flavor` (e.g., `main`, `nvidia-open`) to partition caches per flavor and prevent cross-flavor pollution. The input is optional — callers that don't pass it fall back to the old format.

**Exposing `cache-hit` to the caller:** the composite exposes a `cache-hit` output (`steps.restore.outputs.cache-hit`). To read it in the calling workflow's telemetry/summary, give the `uses:` step an `id:` (e.g., `id: dnf-cache-restore`) and reference `steps.dnf-cache-restore.outputs.cache-hit`. Without the `id`, the output is silently empty.

---

## `preflight`

Validates registry auth, normalizes image refs to lowercase, and checks required secrets are non-empty.

Outputs `registry-lowercase` and `image-ref` (if `image-name` was supplied).

---

## `push-image`

Pushes using a configurable `compression-format` (default `zstd:chunked`) via a **single** `sudo -E podman push` for the default tag. Default behavior must **not** pass `--force-compression`: rechunked Fedora images are already `zstd:chunked`, and forcing recompression strips `ostree.components` layer annotations.

The `compression-format` input controls `--compression-format` on `podman push`. Use the default (`zstd:chunked`) for Fedora/rpm-ostree consumers. Use `zstd` for BST-based consumers like dakota that export plain OCI tarballs without chunked layer annotations.

For chunkah-based images that need to migrate existing registry layers from `gzip` to `zstd:chunked` (for example bluefin-lts), expose a `force-compression` input and conditionally append `--force-compression` inside the push loop via an env-backed shell flag.

Capture the pushed digest with `--digestfile` on the single `sudo buildah push`, then `chown` the root-written file to the runner user. Never read it back from the mutable tag: a stale registry read returns the previous image's digest, which then gets signed.

Before the user-space registry login, restore ownership of `/run/user/$(id -u)/containers` if it exists. Earlier `sudo podman login` calls in consuming workflows can leave root-owned auth files there and break the later unprivileged login. Keep this as an opt-out input (`fix-auth-permissions`, default `true`) so callers can disable it when unnecessary.

Alias tags are applied server-side via `skopeo copy` from `@<digest>` (no re-upload).

Retry logic: outer `while` loop up to `max-attempts` (default 3), with `retry-wait-seconds` (default 15s) between attempts. Keep the push as the condition of an `if`: under `set -e` a bare failing push ends the step before the loop can retry. The inner `podman push` also carries `--retry 5 --retry-delay 30s`.

---

## `generate-tags`

Generates the shared Fedora/Bluefin-style OCI alias tags from the built image's `org.opencontainers.image.version` label plus GitHub event context. Use this in **Path 2** or other custom pipelines that want the repo's stock tag policy without depending on a consumer Justfile.

The reusable workflow intentionally does **not** call this action. **Path 1** keeps tag generation inside the caller's Justfile contract via `just generate-build-tags`, so consuming repos retain control over tag policy and can evolve it without changing shared workflow wiring.

---

## `create-manifest`

Assembles and pushes a multi-arch OCI manifest index from a JSON map of `platform -> digest` values (for example `{"amd64":"sha256:...","arm64":"sha256:..."}`). The local manifest name should match the lowercased remote path: `${REGISTRY,,}/${GITHUB_REPOSITORY_OWNER,,}/${IMAGE_NAME}`.

**Caller-provided tooling:** this action does **not** install dependencies. Callers must provide `podman` and `jq` themselves (for example by running in a Wolfi container or on an Ubuntu runner that already has them available).

Population pattern:
- create the manifest locally with `podman manifest create`
- iterate `digests-json` with `jq` and add each digest using `podman manifest add ... --arch <platform>`
- apply newline-separated OCI annotations via `podman manifest annotate --index --annotation`; falls back to `buildah manifest annotate --annotation` when the runner ships podman < 5.0 (GitHub Actions runners ship 4.9.x and do not support `--index`)

Push pattern:
- push the **first** tag with `podman manifest push --all=false --digestfile ...` to capture the manifest-list digest
- push all remaining tags with `podman manifest push --all=false` so each alias tag is published without a separate digest-capture pass
- wrap each tag push in a small retry loop (3 attempts)

---

## `sign-and-publish`

Two signing modes:

- `keyless` (default): OIDC/Fulcio via `cosign sign -y`. **Requires** `id-token: write` in the calling job. Validated early — fails immediately if `ACTIONS_ID_TOKEN_REQUEST_URL` is unset.
- `key`: `cosign sign -y --key env://COSIGN_PRIVATE_KEY`. Requires `inputs.signing-key` to be set.

**Signature format — `new-bundle-format` (default `"false"`). Do not change this.**

All four `cosign sign` invocations pass `--new-bundle-format=false`. cosign 3.x flipped
this default to `true`, which writes the signature as an OCI 1.1 referrer under a
`sha256-<digest>` tag instead of the legacy `sha256-<digest>.sig` tag.

`containers/image` — the library behind podman, skopeo and `bootc switch` — discovers
signatures **only** via the `.sig` tag. A new-format signature is therefore invisible to
a `policy.json` `sigstoreSigned` entry: the image is signed, `cosign verify` passes, and
podman still rejects it. Because `cosign verify` accepts both formats, nothing in CI
catches the regression, which is why the `Assert legacy .sig tag exists` step exists —
it queries the registry directly for the `.sig` tag and fails the build if it is absent.

Only set `new-bundle-format: "true"` if every consumer of the image verifies with cosign
rather than with podman/bootc policy.

**Step order (important):** gen-sbom → GitHub SBOM attestation → ORAS attach → sign SBOM artifact → SLSA provenance attestation.

**SBOM flow** (when `generate-sbom: true`): Syft generates SPDX JSON → `actions/attest` with `sbom-path` creates a GitHub-native SBOM attestation in the attestation store → ORAS attaches the same SPDX JSON as an OCI referrer artifact → cosign signs the ORAS artifact digest. Both are needed: ORAS serves OCI-native consumers; the GitHub attestation store serves `gh attestation verify` and GitHub-native consumers.

**GitHub Attestation 16MB limit guard:** GitHub Attestations (`actions/attest`) enforces a hard 16MB (16,777,216 bytes) size limit on predicate/SBOM files. For large bootc images (e.g. `bluefin-lts` on CentOS Stream 10 or Fedora), package-to-file relationships produce 100k+ edges that push the SBOM to 35-50MB. `sign-and-publish` mitigates this on two levels:
1. `SYFT_RELATIONSHIPS_PACKAGE_FILE_OWNERSHIP="false"` is set during SBOM generation, keeping all packages, versions, and licenses while dropping redundant file-ownership edges (~85% size reduction, bringing large OS images well under 16MB).
2. The action checks the generated SBOM file size before calling `actions/attest`. If the file exceeds 16MB, it outputs `attestable=false` with a warning and skips `actions/attest` (which also has `continue-on-error: true`), ensuring that ORAS attach, Cosign signing, and SLSA provenance attestation proceed uninterrupted rather than failing the build.

**SLSA Build L2 provenance:** `actions/attest-build-provenance` (when `push-attestation: true`) emits the `https://slsa.dev/provenance/v1` predicate automatically from the OIDC token — capturing workflow ref, git SHA, trigger event, and runner environment. This satisfies SLSA Build L2 on GitHub-hosted runners. Self-hosted runners are **explicitly out of scope** — see `docs/skills/supply-chain.md`.

**Cosign verify scoping:** After the keyless image sign step, `cosign verify` runs immediately with `--certificate-identity-regexp` sourced from the `certificate-identity-regexp` input (default: `projectbluefin/(bluefin|dakota|common|aurora|actions)`). This is scoped to specific repos rather than the entire org to prevent a compromised org repo from passing verification. Callers outside the org must override the input with their own prefix. A failed verify is retried up to 4 times (waits of 10s, 20s, 30s), because the registry may not serve a just-written signature yet; the fourth failure is fatal.

**Retry policy:** All four `cosign sign` invocations (image keyless, image key-based, SBOM keyless, SBOM key-based) use `nick-fields/retry` — up to 6 attempts, 60s apart, with a 5 min timeout per attempt. GitHub provenance and SBOM attestations run up to 3 times, waiting 60s and then 120s between attempts. The final failure remains fatal. In composite actions, inspect each step's `outcome` (before `continue-on-error` is applied) to decide whether to retry.

**Known workaround:** `sudo chown -R "$(id -u):$(id -g)" "${HOME}/.sigstore"` is needed before cosign operations — the sigstore cache directory sometimes has wrong ownership on GitHub-hosted runners.

Verify attestations after a build with:
```bash
gh attestation verify oci://ghcr.io/projectbluefin/bluefin@<digest> --repo projectbluefin/bluefin
```

---

## `apply-pkg-intervals`

Sets `user.update-interval` xattrs on RPM-owned files before rechunking, giving chunkah the cadence signal it needs to group packages into layers by how often they actually update. Without these xattrs chunkah defaults everything to `weekly` and packs blind.

**Run order:** must run after `Build Image` and **before** `chunka`. Already wired into `reusable-build.yml` at the correct position — consumers using `reusable-build.yml` get this for free.

**Zero-config opt-in:** the action silently skips if `files/pkg-intervals.tsv` doesn't exist, so builds work before the file is bootstrapped. Add the file by running `reusable-pkg-cadence` once.

| Input | Default | Description |
|---|---|---|
| `source-image` | **required** | Local image ref in rootful storage (e.g. `localhost/bluefin:latest`) |
| `intervals-file` | `files/pkg-intervals.tsv` | Path to the `name<TAB>interval` TSV in the workspace |

**How it works:** creates a `buildah` working container from the image, copies the TSV in, runs a `setfattr` loop over `rpm -ql` output for each package, commits back in-place. No script is shipped in the final image.

**Maintaining `pkg-intervals.tsv`:** use `reusable-pkg-cadence.yml`. See below.

---

## `chunka`

OCI-native rechunking via [chunkah v0.6.0](https://github.com/coreos/chunkah). Uses `buildah build`
with a **vendored** `Containerfile.splitter` — no rpm-ostree required. This is the **single rechunk
implementation** for all Fedora-based bootc images. `reusable-build.yml` calls it directly via
`uses: projectbluefin/actions/bootc-build/chunka@<sha>` — no Justfile `rechunk` recipe required
in consumer repos.

**Consumer integration pattern:**
- All rechunking happens in `reusable-build.yml` via the `chunka` action — consumers do NOT need a
  `rechunk` recipe in their Justfile.
- The `max_layers` workflow input (default: "128") is passed to the action. Upstream chunkah default
  is 64; bootc images benefit from higher values for better layer reuse granularity.
- **Without `user.update-interval` xattrs, chunkah defaults all RPMs to `weekly` and packs blind.**
  bluefin ships ~1,831 RPMs and fully saturates all 128 layers (~14 RPMs/layer). Use
  `bootc-build/apply-pkg-intervals` before `chunka` to give chunkah cadence signal — fonts and
  firmware get their own stable layers, fast-movers get volatile layers. See the
  `apply-pkg-intervals` section above.
- Source image must be `localhost/<IMAGE_NAME>:<DEFAULT_TAG>` in rootful storage (result of
  `just build-ghcr` which runs with sudo).

**dakota exception:** dakota uses a different `chunkify` recipe (podman run + overlay/fakecap-restore
for xattr injection). Full centralization is deferred — the xattr/overlay architecture is
incompatible with the composite action's current interface. See projectbluefin/dakota#231.

Key design decisions:
- `CHUNKAH_VERSION`, `CHUNKAH_SHA256`, `CHUNKAH_SHA`, and `bootc-build/chunka/Containerfile.splitter` are all version-pinned. **Bump all four together** when upgrading. `CHUNKAH_SHA256` is the checksum of the vendored `Containerfile.splitter`: a reviewer sets it by hand from independently reviewed upstream provenance, it is never computed in CI, and the vendor job fails until it matches. See `docs/skills/supply-chain.md` for the step-by-step procedure.
- `Containerfile.splitter` is vendored at `bootc-build/chunka/Containerfile.splitter` and referenced by local path (`${{ github.action_path }}/Containerfile.splitter`). It is **never fetched from the network at build time** — fetching from a mutable release URL is a supply-chain attack vector.
- Existing OCI labels (`containers.bootc=1`, etc.) are passed to chunkah as a JSON file rather than on argv, to avoid E2BIG on large base images. The file is created with `sudo mktemp` in `/var/tmp` so root owns it — see the workarounds table below and `docs/skills/composite-actions.md` → Known workarounds.
- Mandatory cleanup flags (`--prune /sysroot/ --label ostree.commit- --label ostree.final-diffid-`) strip stale OSTree annotations and are hardcoded — they are correctness requirements, not tuning knobs.
- `output-image` defaults to `source-image` (in-place rechunk).
- `source-date-epoch` is forwarded to chunkah as `--source-date-epoch` and defaults to `auto`,
  which resolves the committer timestamp of the checked-out source (`$GITHUB_WORKSPACE`). It is
  not cosmetic — chunkah derives the default mtime clamp *and* every component stability score
  from it, and stability decides the packing bins and the final layer order. Accepts `auto`,
  digits, or empty (empty leaves chunkah on its own default and forfeits reproducibility);
  anything else fails the action, because the value is interpolated into a shell line by the
  vendored `Containerfile.splitter`. Consumers whose image is not built from the checked-out tree
  should pass an explicit timestamp. See `docs/skills/determinism.md`.
- `force-compression` input is optional and defaults to `false` (preserves existing compression). Use `true` for images that must migrate from existing registry compression (e.g. CentOS Stream bases transitioning from gzip to zstd:chunked).
- v0.6.0 uses `--output oci:/run/src/out` + `FROM oci:out` (avoids tar/untar round-trip). v0.5.0 used `> /run/src/out.ociarchive` + `FROM oci-archive:out.ociarchive`. Consumer repos must NOT vendor their own Containerfile.splitter.
- **The chunkah pull retry loop fails closed.** It retries `podman pull` three times and `exit 1`s
  with an `::error::` line once attempts are exhausted. Do **not** rewrite the last-iteration guard
  as `[[ "${attempt}" -lt 3 ]] && sleep 10`: under `set -euo pipefail` that `&&` list returns
  non-zero on the final attempt without triggering errexit, so the loop falls through and the build
  continues as if the pull had succeeded — the next `podman run` then fails with a misleading error
  (#663). Keep the explicit `if [[ "${attempt}" -eq 3 ]]; then exit 1; fi` that mirrors the
  `push-image` and `create-manifest` retry loops.

**Workarounds carried from consuming repos:**

| Workaround | Reason |
|---|---|
| `--skip-unused-stages=false` | buildah may skip the final import stage without this |
| `-v "$(pwd):/run/src"` + `--security-opt=label=disable` | Required for buildah < v1.44 (Ubuntu 24.04 ships 1.33.x) — keeps the `/run/src` bind-mount alive so `out/` is findable by the final stage |
| `sudo rm -rf out` | v0.6.0 Containerfile.splitter leaves `out/` dir in CWD; clean up to avoid stale files on re-runs |
| `sudo mktemp` for the config temp file | `/var/tmp` is a world-writable sticky directory; `fs.protected_regular` rejects root's `O_CREAT` open of a runner-owned file there, so the file must be created root-owned before `sudo tee` writes it |
| `sudo podman save "${OUTPUT_TAG}" \| podman load` | Copies image to user (rootless) storage as a convenience; rootful storage (from `sudo buildah build`) is still intact and is what `reusable-build.yml` downstream steps use |

**Root storage prerequisite:** `source-image` must be visible to rootful container storage (i.e., built or imported with `sudo`/buildah). Images built rootless won't be found by `sudo buildah build --from`.

---

## `rechunk`

rpm-ostree rechunking via `rpm-ostree compose build-chunked-oci`, retained for
consumers that still require the rpm-ostree path. `chunka` is the default for
all Fedora-based factory images; `rechunk` is **not** wired into
`reusable-build.yml`.

Inputs: `source-image` (required), `output-image` (default `rechunked`),
`max-layers` (default `127`), `format-version` (default `2`), `previous-build`
(optional delta base), `bootc` (default `true`).

Output: `image-ref` — `containers-storage:localhost/<output-image>`.

**Security note:** the action runs `source-image` itself as a `--privileged`
container with `/var/lib/containers` bind-mounted, i.e. the source image is the
privileged executor. Only use it with trusted, internally built images.

Contract-frozen in `docs/consumer-contract.yml`; shell logic covered by
`tests/bats/test_rechunk.bats`.

---

## `ghcr-cleanup`

Thin wrapper around `dataaxiom/ghcr-cleanup-action`. Deletes untagged/old images older than `older-than` (default: 90 days), keeping at least `keep-n-tagged` and `keep-n-untagged` (both default: 7).

| Input | Default | Description |
|---|---|---|
| `packages` | — (required) | Comma-separated GHCR package names. |
| `older-than` | `90 days` | Age threshold for deletion. |
| `keep-n-tagged` | `7` | Newest tagged images to keep. |
| `keep-n-untagged` | `7` | Newest untagged images to keep. |
| `exclude-tags` | `""` | Tags never deleted. Comma-separated wildcards, or one regular expression when `use-regex` is `true`. Excluding a tag protects its whole image: platform children, signatures and attestations are kept with it. |
| `use-regex` | `false` | Read `exclude-tags` as one regular expression instead of comma-separated wildcards. |
| `dry-run` | `false` | Log every deletion without performing it. |
| `github-token` | — (required) | Token with `packages: write`; deleting also needs the workflow's repository to hold the package Admin role. |

**Preview before the first live run.** Set `dry-run: true`. The action's log lists every version it would delete (`deleting package id … tag: …`), grouped per package, and its job summary has the per-package counts. Review that list before granting the package permission that deletion needs.

**Check LTS aliases in the preview.** Check `lts`, `lts-hwe`, `lts-testing` and `lts-hwe-testing`. For CentOS Stream 10, check `10-hwe`, `10-testing`, `10-hwe-testing`, `stream10-hwe`, `stream10-testing` and `stream10-hwe-testing`. The numeric pattern covers plain `10`; also check `stream10`. Check the versioned forms such as `10-testing-50`, and the separately tagged `-amd64` and `-arm64` LTS copies such as `lts-testing-amd64` and `lts-testing-50-arm64`, which are not the images inside the channel index. Match the exact channel tag on the multi-architecture index. The cleanup action keeps its amd64 and arm64 images with it. When reviewing the deletion list, compare version IDs or digests for the index and both platform images because the platform images can be untagged.

**Keep release tags.** `exclude-tags` must cover everything a promote or rollback can point at: the floating channel tags (`latest`, `stable`, `stable-daily`, `gts`, `lts`, `testing`, `beta`), their dated release builds (`<stream>-<fedora>.<YYYYMMDD>`, `<stream>-<YYYYMMDD>`), the bare dated build, the Fedora-version aliases (`<fedora>`, `<fedora>-<version>`), and the full 40-character commit-SHA tags Dakota promotes and rolls back by (`source_tag` in `execute-release.yml`, the `skopeo inspect` target in `rollback-stable.yml`). `.github/workflows/ghcr-cleanup.yml` keeps the single regex for the org's packages. `safe-regex2` rejects nested quantifiers, so leave every group unquantified — write flat alternatives instead of an optional group around `+` or `{n}`.

---

## `detect-changes`

Wraps `dorny/paths-filter` with configurable path filters. Eliminates duplicate path-filter blocks across `pr-validation.yml` and `build-image-testing.yml` in consuming repos, and centralizes the `dorny/paths-filter` pin so Renovate updates propagate via a single PR here.

Inputs:

| Input | Default | Description |
|---|---|---|
| `filters` | bluefin/aurora paths | Full `dorny/paths-filter` YAML defining `image` and `nvidia` filters. Override for repos with different path conventions. |

Outputs:

| Output | Description |
|---|---|
| `image_changed` | `true` if any image-affecting path changed |
| `should_build` | Alias for `image_changed` |
| `nvidia_changed` | `true` if Containerfile or the akmods kernel script changed |
| `image_flavors` | JSON array — `["main"]` or `["main","nvidia-open"]` |

**Standard usage (bluefin/aurora — no override needed):**

```yaml
detect-changes:
  runs-on: ubuntu-24.04
  outputs:
    image_flavors: ${{ steps.detect.outputs.image_flavors }}
    should_build:  ${{ steps.detect.outputs.should_build }}
  steps:
    - uses: actions/checkout@...
    - uses: projectbluefin/actions/bootc-build/detect-changes@v1
      id: detect
```

**bluefin-lts override (build_scripts, image-versions.yaml):**

```yaml
    - uses: projectbluefin/actions/bootc-build/detect-changes@v1
      id: detect
      with:
        filters: |
          image:
            - 'Containerfile'
            - 'build_scripts/**'
            - 'system_files/**'
            - 'image-versions.yaml'
            - 'Justfile'
          nvidia:
            - 'Containerfile'
```

---

## `validate-pr`

Centralises all PR-validation action pins (hadolint, taiki-e/install-action, pre-commit). Previously each consumer had `hadolint/hadolint-action` and `taiki-e/install-action` (via a local `.github/actions/bootstrap-just/`) pinned inline, causing per-workflow Renovate bump PRs. With this action, Renovate updates happen once here; all consumers inherit the fix on their next SHA bump.

Steps executed in order:
1. Install `just` (via `taiki-e/install-action`)
2. Install `shellcheck` (apt), pinned to the exact package for the runner image's Ubuntu release (24.04 or 26.04; any other release fails the step)
3. Install `pre-commit` (pip)
4. Restore `~/.cache/pre-commit` from GHA cache (keyed by `runner.os + runner.arch + hashFiles('.pre-commit-config.yaml')`)
5. `just check`
6. `shellcheck` over `inputs.shellcheck-glob`
7. Optional `shellcheck` over `inputs.system-files-shellcheck-glob`
8. Optional `desktop-file-validate` over `system_files/**/*.desktop`
9. Optional submodule drift check for paths listed in `inputs.check-submodule-drift`
10. `hadolint/hadolint-action` with configurable dockerfile + config path
11. `pre-commit run --all-files`

Inputs:

| Input | Default | Description |
|---|---|---|
| `dockerfile` | `Containerfile` | Path to lint with hadolint |
| `hadolint-config` | `.hadolint.yaml` | hadolint config file |
| `shellcheck-glob` | `build_files/**/*.sh` | Shell scripts glob |
| `system-files-shellcheck-glob` | `""` | Optional additional shell glob for `system_files` scripts |
| `enable-desktop-file-validate` | `"false"` | Optional `desktop-file-validate` for `system_files/**/*.desktop` |
| `check-submodule-drift` | `""` | Optional comma-separated submodule paths to diff for manual edits |

The optional `system-files-shellcheck-glob` step expands matches with `compgen` and
passes them as an array so shell scripts under directories containing spaces remain
individual shellcheck arguments.

**Consumer layout gotcha — `validate-pr` default glob is bluefin-specific:** The default `shellcheck-glob` is `build_files/**/*.sh`, which is the bluefin/aurora layout. Repos with different conventions must override:
- `bluefin-lts`: uses `build_scripts/**/*.sh` (not `build_files`)
- `bluefin` and `common` can opt into `system-files-shellcheck-glob`, `enable-desktop-file-validate`, and `check-submodule-drift` for stricter `system_files` validation without changing defaults for other consumers
- Pass `hadolint-config: ""` if the repo has no `.hadolint.yaml`

**Usage pattern:**

```yaml
- uses: projectbluefin/actions/bootc-build/validate-pr@v1
  # no inputs needed for standard bluefin/aurora layout
```

**When updating hadolint or taiki-e/install-action SHA pins:** edit only the pin in `bootc-build/validate-pr/action.yml`. All consuming repos pick up the update automatically when their `projectbluefin/actions` Renovate bump PR merges.

**Pin `taiki-e/install-action` to a release tag, never a per-tool tag:** use `taiki-e/install-action@<SHA of a vX.Y.Z tag> # vX.Y.Z` with `with: tool: <name>`. Per-tool tags such as `just` are force-moved to new orphan commits, so a SHA taken from one is on no tag or branch upstream. `gh actions-lock` rejects such a pin as `unreachable-pin`, and every consumer that locks its workflows fails `gh actions-lock --verify`.

**Pinning rule for PR tooling:** treat `.pre-commit-config.yaml` hook repos and `validate-pr` package installs with the same supply-chain discipline as `uses:` lines. External pre-commit hook repos must use full commit SHAs with inline release comments, `pre-commit` must be installed at an exact version while clearing inherited `PIP_CONSTRAINT` values from consumer repos, and `shellcheck` must be pinned to the Ubuntu 24.04 package version used by GitHub runners.

---

## `scan-image`

Wraps `aquasecurity/trivy-action` to scan a locally built OCI image for CVEs **before push**. Uploads SARIF results to the GitHub Security tab unconditionally (always, whether the scan passes or fails) so findings appear as annotations.

**Placement rule:** must run per-arch in the matrix build job, after `Tag Images` and **before** `Push to GHCR`. Scanning after push means shipping a known-critical image to the registry. This action is already wired into `reusable-build.yml` at the correct position.

`scan-image` is now **always non-blocking** for CVE findings: it forces Trivy `exit-code: 0`, uploads SARIF, parses Trivy JSON output for CRITICAL findings, and can optionally open a GitHub issue summarizing the affected packages, CVE IDs, and fixed versions. When Trivy crashes and produces no results file, the summarize step **fails closed** (exit 1) with a `::error::` annotation — scan infrastructure failures are visible in CI, never silently masked as "no CVEs".

**Unsupported OS (e.g. Hummingbird-based images):** Trivy identifies the distro from `/etc/os-release`. When it cannot (it logs `Detected OS family="none"` / `Unsupported os`), it skips the rpmdb and scans only language packages, so the CVE list is silently missing every RPM. Trivy has no flag to force an OS family. The summarize step detects this from the JSON report (`Metadata.OS.Family` empty or `none` and no `os-pkgs` result), emits a `::warning::` and writes **"OS packages not scanned: unsupported OS"** to the job summary so an empty result is never read as clean. The action output `os-packages-scanned` is `false` in that case; give the `uses:` step an `id:` to read it as `steps.<id>.outputs.os-packages-scanned`. Fedora/CentOS-based images are unaffected.

**Secret findings:** Trivy also looks for credentials in the image files and `ENV` lines. These findings are report-only. The summarize step emits a `::warning::`, lists severity, rule and file in the job summary, and sets the `secrets-found` output, so a finding stays visible when the SARIF upload fails. When editing this step, never print Trivy's `Match` or `Code` fields: they can hold the secret itself. Only severities in `severity-threshold` are reported; see `docs/skills/supply-chain.md` → "Secret scanning".

Inputs:

| Input | Default | Description |
|---|---|---|
| `image` | optional | Local image ref to scan (e.g. `localhost/bluefin:latest`) |
| `input` | optional | Docker/OCI archive path to scan (for example a `podman save` tarball) |
| `severity-threshold` | `CRITICAL` | Report vulnerabilities at this severity and above |
| `exit-code` | `0` | Deprecated compatibility input; the action always exits `0` |
| `ignore-unfixed` | `true` | Skip vulns with no available fix |
| `ignore-file` | `""` | Optional workspace-relative Trivy ignore file; every entry must carry an expiry so it lapses unless re-reviewed (`CVE-ID exp:YYYY-MM-DD` in `.trivyignore`, `expired_at: YYYY-MM-DD` in `.trivyignore.yaml`). An entry without a valid expiry, or a missing file, fails the scan |
| `create-issue` | `false` | When `true`, file a GitHub issue if CRITICAL CVEs are detected |
| `github-token` | required | Token for SARIF upload and fallback issue creation |
| `gh-token` | `""` | Optional token override for `gh issue create` |

In `reusable-build.yml`, `scan-image` stays report-only on every event, and `create-issue` is enabled only for non-PR runs in `projectbluefin/*` repos. The auto-issue step deduplicates per CVE ID by searching open issues before filing and only applies `priority/critical-urgent`, `area/security`, and `kind/bug` labels when those labels already exist in the caller repo. This preserves the org-wide prohibition on automated writes to `ublue-os/*` while still auto-filing actionable CVE issues for Bluefin-managed images. The `scan-severity-threshold` workflow input lets callers override the reporting threshold (default: `CRITICAL`), and `scan-ignore-file` passes a reviewed ignore file from the caller repo (default: none).

**Permissions required:** the calling job needs `security-events: write` for SARIF upload. If `create-issue: true`, it also needs `issues: write`. Both are already set on the `build_container` job in `reusable-build.yml`.

---

## `generate-release-notes`

Wraps `orhun/git-cliff-action` to parse Conventional Commits and generate structured markdown changelogs. Requires a `cliff.toml` in the repo root (a factory-wide config is provided at the root of this repo and can be copied).

Inputs:

| Input | Default | Description |
|---|---|---|
| `tag` | required | Release tag to generate notes for (e.g. `v1.2.3`) |
| `output-file` | `CHANGELOG.md` | Path to write the changelog |
| `config` | `cliff.toml` | Path to cliff.toml |
| `github-token` | required | For GitHub-flavored commit links |

Outputs: `changelog` (file path), `content` (markdown string suitable as a GitHub Release body).

**Validate the tag input first:** before passing `inputs.tag` to git-cliff, add a small shell step that validates a semver-like tag pattern (for example `v1.2.3`, `1.2.3`, `v1.2.3-rc.1`). Pass the input through `env:` and fail with `::error::` on malformed values.

**Fetch depth:** git-cliff needs full commit history. Call with `fetch-depth: 0` when checking out.

Used by `reusable-release.yml` to automate GitHub Release creation on tag push. See [`reusable-workflow.md`](reusable-workflow.md).

---

## `create-release`

Creates a GitHub Release backed by a full supply chain story: SBOM diff,
release card (light + dark PNG), and step-by-step user-facing verification
instructions using CNCF / OpenSSF tools.

**This is the factory-standard release action for bluefin, bluefin-lts, and
dakota.** It replaces the per-repo `changelogs.py`, `hanthor/changelog-action`,
and `sbom_diff.py + render_card.py` scripts.

### Flow

```
calling workflow
  └─ download current SBOM artifact (already produced by sign-and-publish)
       └─ bootc-build/create-release
            1. validate SBOM (spdxVersion check)
            2. fetch previous SBOM from last GitHub Release (*.spdx.json asset)
            3. sbom_diff.py  → versions.json  (added / changed / removed)
            4. render_card.py → release-card.png + release-card-dark.png
               (falls back to placeholder PNGs + _card_placeholder marker if
                Playwright/browser rendering is unavailable; the release then
                drops the card instead of publishing a blank one)
            5. render_notes.py → release-notes.md
                 • key components table (notable packages)
                 • collapsible full SPDX package inventory
                 • supply chain section (cosign, oras, gh)
            6. gh release create (attaches card PNGs when drawn + SBOM)
```

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `sbom-path` | ✅ | — | Path to current SPDX-JSON SBOM on disk |
| `tag` | ✅ | — | Release tag to create |
| `target-sha` | | `""` | Full commit SHA for generated notes and Git tag creation. A conflicting existing tag fails the action. |
| `title` | ✅ | — | Release title |
| `image` | ✅ | — | Full image ref (no tag), e.g. `ghcr.io/projectbluefin/bluefin` |
| `digest` | ✅ | — | Image digest (`sha256:...`) for verification instructions |
| `repo` | ✅ | — | `org/repo` slug |
| `notable-packages` | ✅ | — | JSON array: `[{"sbom_name":"linux","label":"Kernel"},...]` |
| `cert-identity-regexp` | ✅ | — | cosign `--certificate-identity-regexp` for user-facing instructions |
| `github-token` | ✅ | — | Token with `contents: write` |
| `project-name` | | `Bluefin` | Display name on the release card |
| `accent-color` | | `#0ea5e9` | CSS colour for the card accent stripe |
| `badge-label` | | `Stable` | Badge text on the card (e.g. `LTS`, `Alpha`) |
| `docs-url` | | `https://docs.projectbluefin.io/changelogs` | Footer and supply chain link |
| `sbom-filename` | | basename of `sbom-path` | Asset filename attached to the release |
| `enable-desktop-screenshot` | | `true` | Include testsuite desktop screenshot section |
| `draft` | | `false` | Create as draft |
| `prerelease` | | `false` | Mark as pre-release |

Outputs: `release-url` (URL of the created release).

**Reliability behavior:** `create-release` no longer installs Playwright/Chromium at runtime.
`render_card.py` attempts browser rendering if Playwright is already present; otherwise it writes
placeholder `release-card*.png` assets plus a `_card_placeholder` marker and continues so release
publication is never blocked by browser provisioning. When the marker is present the release
**drops the card** instead of publishing it: `render_notes.py --skip-card` omits the card line and
`gh release create` attaches no `release-card*.png`. When Playwright is present the card is drawn,
shown and attached exactly as before.

**Empty SBOMs:** `reusable-release.yml` hands over an SBOM with no packages when generation fails.
`sbom_diff.py` skips the package diff when either the current or the previous SBOM is empty, so the
notes never claim that every package was removed or that nothing changed. When the current SBOM is
empty the notes say the package list is not available, and the supply chain section notes that the
attached release asset lists no packages (`render_notes.py` `_section_supply_chain`).

### Supply chain verification section (user-facing)

The generated `release-notes.md` always includes a **Supply chain** section
with four numbered steps:

1. **`cosign verify`** — image keyless signature (Sigstore)
2. **`oras discover` + `oras pull`** — SBOM OCI referrer (CNCF ORAS, graduated), if attached to the image digest
3. **`cosign verify-attestation --type https://spdx.dev/Document`** — GitHub SBOM attestation, if published for the image digest
4. **`gh attestation verify`** — SLSA Build L2 provenance (GitHub CLI) +
   `cosign verify-attestation --type slsaprovenance1` as the Sigstore path

**Never promise digest-level SBOM artifacts unconditionally:** `render_notes.py` only inspects the
release SBOM file, not the OCI registry or attestation store. Published images may lack an OCI SBOM
referrer or a signed SBOM attestation even when the release asset lists packages (for example,
inline-generated release SBOMs, best-effort `sign-and-publish` SBOM steps, or SBOMs exceeding
GitHub's 16 MiB attestation cap). Keep steps 2 and 3 conditionally worded regardless of package
count, and vary only the release-asset description when `total == 0`.

All install via `brew install cosign oras gh`. Do not use `slsa-verifier` here: its
`--source-versioned-tag` needs a semver Git tag, but images are built from a branch and released
under tags such as `stable-20260101`.

### Per-repo `notable-packages` examples

**bluefin / bluefin-lts:**
```json
[
  {"sbom_name": "kernel", "label": "Kernel"},
  {"sbom_name": "gnome-shell", "label": "GNOME"},
  {"sbom_name": "mesa-filesystem", "label": "Mesa"},
  {"sbom_name": "podman", "label": "Podman"},
  {"sbom_name": "nvidia-driver", "label": "Nvidia"}
]
```

**dakota (BST — uses `spdxid_filter` to pick the right linux entry):**
```json
[
  {"sbom_name": "linux", "label": "Kernel", "spdxid_filter": "components-linux.bst"},
  {"sbom_name": "gnome-shell", "label": "GNOME"},
  {"sbom_name": "mesa", "label": "Mesa"},
  {"sbom_name": "podman", "label": "Podman"},
  {"sbom_name": "bootc", "label": "bootc"},
  {"sbom_name": "ghostty", "label": "ghostty"}
]
```

`spdxid_filter` is a substring match on the SPDX ID. It picks the matching entry in both the current
and the previous SBOM when several share one name. The component is omitted when no entry matches.

### Release body size limit

GitHub enforces a hard 125,000-character limit on release bodies (HTTP 422 if exceeded).
The action guards against this automatically:

- `render_notes.py` assembles the full notes then checks the character count.
- If over **120,000 chars**, the full notes are written to `release-notes-full.md`
  and attached to the release as an asset; the release body is trimmed to a compact
  summary (header + key components + supply chain section) with a pointer to the asset.
  The pointer is an absolute `/releases/download/` URL, because a relative link on a release page is a 404.
- If even the compact body would overflow (extremely unlikely), it is hard-truncated at 120,000 chars.

This was triggered by the first dakota stable promotion after a 12-day gap (~3,000 packages in the SBOM).

### Calling from a consumer workflow

The caller is responsible for downloading the SBOM artifact produced by the
build job before calling this action:

```yaml
- name: Download current SBOM
  uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8
  with:
    name: sbom-${{ env.IMAGE_NAME }}
    path: sbom-current

- name: Create release
  uses: projectbluefin/actions/bootc-build/create-release@v1
  with:
    sbom-path:             sbom-current/sbom.json
    tag:                   ${{ steps.meta.outputs.tag }}
    title:                 ${{ steps.meta.outputs.title }}
    image:                 ghcr.io/projectbluefin/bluefin
    digest:                ${{ steps.build.outputs.digest }}
    repo:                  ${{ github.repository }}
    notable-packages:      '[{"sbom_name":"kernel","label":"Kernel"},...]'
    cert-identity-regexp:  '^https://github\.com/projectbluefin/(bluefin|actions)/\.github/workflows/'
    project-name:          Bluefin
    accent-color:          "#0ea5e9"
    badge-label:           Stable
    sbom-filename:         bluefin.spdx.json
    github-token:          ${{ secrets.GITHUB_TOKEN }}
```

**Accent colours by repo:**
- bluefin: `#0ea5e9` (sky blue)
- bluefin-lts: `#0ea5e9` (sky blue)
- dakota: `#7c3aed` (purple)

---

## `validate-pr-title`

Validates that a PR title matches the Conventional Commits format required across all factory repos. Lives at `.github/actions/validate-pr-title/action.yml` (not `bootc-build/`).

Pattern enforced: `^(feat|fix|chore|docs|refactor|test|perf|ci|build|revert)(\(.+\))?: .+$`

Accepts an optional `custom-pattern` input for repos with stricter conventions. On failure, emits a clear error showing the failing title, the pattern, all valid types, and 5 concrete examples.

Consumer usage (call from any PR validation workflow):

```yaml
- uses: projectbluefin/actions/.github/actions/validate-pr-title@v1
  with:
    pr-title: ${{ github.event.pull_request.title }}
```

---

## When to Use

Use this skill when:
- Integrating or updating any specific action from the `bootc-build/` catalog in a consumer workflow.
- Looking up specific inputs, outputs, defaults, or side effects of actions like `setup-runner`, `push-image`, `sign-and-publish`, or `chunka`.
- Debugging execution quirks in a specific action (e.g. runner disk exhaustion, native overlay mounting, or SBOM size limits in `create-release`).
- Extending or modifying the behavior or interface of an existing composite action.

## When NOT to Use

Do not use this skill to:
- Learn broad authoring conventions or SHA-pinning guidelines (use parent `composite-actions.md`).
- Implement top-level reusable workflows (use `reusable-workflow.md`).
- Bypass consumer validation for changes to any of these actions (use `consumer-validation.md`).

## Core Process

1. **Locate target action**: Identify the action in `bootc-build/<name>/action.yml` and review its documentation section.
2. **Review input/output contracts**: Check required vs optional inputs, default values, and outputs needed by downstream steps.
3. **Verify caller environment**: Ensure prerequisites are met (e.g. `setup-runner` executed first, necessary permissions granted such as `packages: write` or `id-token: write`).
4. **Wire and test**: Invoke the action via `@v1` (or relative/self-repo syntax within this repository).
5. **Update docs on changes**: When inputs, outputs, or internal behaviors change, update this reference and `docs/consumer-contract.yml`.

## Common Rationalizations

| Rationalization | Reality |
|---|---|
| "The action worked in local testing without `setup-runner`." | GitHub runners lack necessary storage configuration (BTRFS/overlay) and updated Podman required for chunking and annotations. |
| "I can omit `github-token` if GITHUB_TOKEN is available in caller environment." | Composite actions do not automatically inherit `secrets.GITHUB_TOKEN`; it must be explicitly passed. |
| "A large release body is fine since GitHub allows extensive markdown." | GitHub releases hard-fail above 125,000 characters; `create-release` handles chunking/summarization to avoid failure. |

## Red Flags

- Missing `native-overlay: "true"` when running nested Podman-in-container builds that walk directories.
- Calling `push-image` without verifying that image tags or digests were properly generated.
- Hardcoding repository-specific identity regular expressions in `sign-and-publish` or `create-release`.
- Skipping `scan-image` or ignoring CVE scan failures before publishing.

## Verification

- [ ] Target action inputs and outputs match caller workflow expectations.
- [ ] Required runner prerequisites (tools, storage backend) are satisfied.
- [ ] Caller provides sufficient permissions (`id-token: write`, `packages: write`, `contents: write` as needed).
- [ ] `docs/consumer-contract.yml` remains consistent with any changed inputs/outputs.
