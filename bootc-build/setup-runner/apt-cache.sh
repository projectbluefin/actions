#!/usr/bin/env bash
# Shared .deb cache mechanics for native Ubuntu packages and the resolute Podman stack.
set -euo pipefail

read -r -a packages <<< "${APT_PACKAGES:-}"
for package in "${packages[@]}"; do
  # Package names only: no apt options, release selectors, or shell syntax.
  if [[ ! "$package" =~ ^[a-z0-9][a-z0-9+.-]*(:[a-z0-9]+)?$ ]]; then
    echo "::error::apt-packages must contain space-separated Ubuntu package names: '$package'"
    exit 1
  fi
done
package_hash=$(printf '%s\n' "${packages[@]}" | LC_ALL=C sort -u | sha256sum | cut -d' ' -f1)

case "${1:?expected key or install}" in
  key)
    # Dependencies vary with the hosted runner image's preinstalled packages.
    # Do not restore across image versions (or native package lists for Podman).
    # v2: entries saved before APT::Keep-Downloaded-Packages took effect lack
    # the downloaded packages, so they must never be restored.
    image="${ImageOS:-${RUNNER_OS}}-${RUNNER_ARCH}-${ImageVersion:-unknown}"
    week=$(date +%Y-W%V)
    if [[ "$APT_MODE" == resolute ]]; then
      key="apt-resolute-podman-v2-${RUNNER_OS}-${image}-${package_hash}-${week}"
    else
      key="apt-pkgs-v2-${image}-${package_hash}-${week}"
    fi
    echo "key=$key" >> "$GITHUB_OUTPUT"
    ;;
  install)
    if [[ "$APT_MODE" == resolute ]]; then
      packages=(crun/resolute buildah/resolute podman/resolute skopeo/resolute)
      install_opts=(--allow-downgrades)
      # Keep rsyslog running with its old mapped library during noble→resolute
      # upgrades. Restarting it can kill runner log connectivity mid-build.
      sudo mkdir -p /etc/needrestart/conf.d
      # shellcheck disable=SC2016 # Literal Perl configuration, not shell expansion.
      echo '$nrconf{restart} = "l";' | sudo tee /etc/needrestart/conf.d/99-no-restarts.conf
      trap 'sudo rm -f /etc/needrestart/conf.d/99-no-restarts.conf' EXIT
    else
      install_opts=(--no-install-recommends)
    fi
    # Keep the existing mirror retries/timeouts: Azure can drop connections
    # mid-download, and a stalled mirror must not consume the whole job.
    # apt (unlike apt-get) normally deletes downloaded packages after install,
    # which left the saved cache without them. The option must be top-level:
    # apt folds its Binary::apt:: settings into the configuration before it
    # parses -o, so `-o Binary::apt::APT::Keep-Downloaded-Packages` was never
    # read (apt-private/private-cmndline.cc, ParseCommandLine).
    APT_OPTS=(-o Acquire::Retries=5 -o Acquire::http::Timeout=60 -o Acquire::https::Timeout=60
      -o APT::Keep-Downloaded-Packages=true)

    # Offline hit path. The Actions cache is never a trust root: cached .deb
    # files only install against package lists whose InRelease signature
    # verifies with the runner's apt keyrings and whose index hashes match.
    # The .deb files are hashed here too: apt compares only the size of a file
    # that is already in its archive folder (pkgAcqArchive in acquire-item.cc).
    # Anything unverifiable falls back to the retry-protected online path.
    #
    # apt may keep an index recompressed locally (for example
    # `…_Packages.lz4`). Its name and compressed hash are not in InRelease,
    # which signs the uncompressed `…/Packages`, so such a file is checked by
    # hashing its decompressed content against that entry.
    decompress() {
      local file=$1
      if [[ -x /usr/lib/apt/apt-helper ]]; then
        /usr/lib/apt/apt-helper cat-file "$file"
        return
      fi
      case "$file" in
        *.gz) gzip -dc -- "$file" ;;
        *.xz) xz -dc -- "$file" ;;
        *.lz4) lz4 -dc -- "$file" ;;
        *.zst) zstd -dc -- "$file" ;;
        *.bz2) bzip2 -dc -- "$file" ;;
        *) cat -- "$file" ;;
      esac
    }
    index_verified() {
      local file=$1 base
      if [[ -n "${expected[$file]:-}" ]]; then
        [[ "$(sha256sum "$file" | cut -d' ' -f1)" == "${expected[$file]}" ]]
        return
      fi
      case "$file" in
        *.gz|*.xz|*.lz4|*.zst|*.bz2) base=${file%.*} ;;
        *) return 1 ;;
      esac
      [[ -n "${expected[$base]:-}" ]] || return 1
      [[ "$(decompress "$file" | sha256sum | cut -d' ' -f1)" == "${expected[$base]}" ]]
    }
    verify_lists() {
      local keyrings=() keyring release prefix plain file hash entry
      local -A expected
      verified_lists=()
      # shellcheck disable=SC2086 # Intentional glob expansion of keyring paths.
      for keyring in ${APT_KEYRINGS:-/usr/share/keyrings/ubuntu-archive-keyring.gpg /etc/apt/trusted.gpg.d/*.gpg}; do
        [[ -f "$keyring" ]] && keyrings+=(--keyring "$keyring")
      done
      ((${#keyrings[@]})) || return 1
      plain=$(mktemp)
      for release in "$APT_CACHE_DIR"/lists/*_InRelease; do
        [[ -f "$release" ]] || continue
        prefix=${release%InRelease}
        if ! gpgv "${keyrings[@]}" --output "$plain" "$release" 2>/dev/null; then
          echo "apt cache: ${release##*/}: signature not verified; group skipped"
          continue
        fi
        expected=()
        while read -r hash _ entry; do
          [[ -n "$entry" ]] && expected["${prefix}${entry//\//_}"]=$hash
        done < <(awk '/^SHA256:/{f=1;next} /^[^ ]/{f=0} f' "$plain")
        local group=("$release") ok=true
        for file in "$prefix"*; do
          [[ -f "$file" && "$file" != "$release" ]] || continue
          if index_verified "$file"; then
            group+=("$file")
          else
            [[ "$ok" == true ]] && echo "apt cache: ${release##*/}: ${file##*/} not verified; group skipped"
            ok=false
          fi
        done
        if [[ "$ok" == true && ${#group[@]} -gt 1 ]]; then
          verified_lists+=("${group[@]}")
          echo "apt cache: ${release##*/}: verified ($(( ${#group[@]} - 1 )) index files)"
        fi
      done
      rm -f "$plain"
      ((${#verified_lists[@]}))
    }
    # Sets verified_debs to the cached packages whose SHA256 is in a verified list.
    verify_debs() {
      local file hash hashes
      verified_debs=()
      hashes=$(mktemp)
      for file in "${verified_lists[@]}"; do
        [[ "$file" == *_Packages || "$file" == *_Packages.* ]] || continue
        decompress "$file" | awk '/^SHA256: /{print $2}' >> "$hashes"
      done
      for file in "$APT_CACHE_DIR"/archives/*.deb; do
        [[ -f "$file" && ! -L "$file" ]] || continue
        hash=$(sha256sum < "$file" | cut -d' ' -f1)
        if grep -qxF -- "$hash" "$hashes"; then
          verified_debs+=("$file")
        else
          echo "apt cache: ${file##*/}: not in the verified package lists; skipped"
        fi
      done
      rm -f "$hashes"
    }
    restore_cache() {
      sudo mkdir -p /var/cache/apt/archives /var/lib/apt/lists || return
      # Verify before copying: the online fallback also reuses what is in the
      # archive folder.
      verify_lists || return
      verify_debs
      # None is fine when the runner image already has every package.
      if ((${#verified_debs[@]})); then
        sudo cp -t /var/cache/apt/archives/ -- "${verified_debs[@]}" || return
      fi
      sudo cp -t /var/lib/apt/lists/ -- "${verified_lists[@]}"
    }
    cached_install=false
    if [[ "${APT_CACHE_HIT:-false}" == true ]]; then
      # No update and no downloads when the authenticated cache is usable.
      if restore_cache && sudo apt "${APT_OPTS[@]}" install -y --no-download "${install_opts[@]}" "${packages[@]}"; then
        cached_install=true
      else
        echo '::warning::Cached apt install unusable; refreshing from Ubuntu mirrors.'
        # Say why, so a fallback is diagnosable from the log: the packages
        # apt still wanted to download (none needs the network to list).
        missing=$(sudo apt-get install --print-uris -qq -y "${install_opts[@]}" "${packages[@]}" 2>/dev/null \
          | grep "^'" | awk '{print $2}' || true)  # lines: 'URL' file size hash
        if [[ -n "$missing" ]]; then
          echo "::group::apt cache: $(wc -l <<<"$missing") package(s) not in the cache"
          head -n 50 <<<"$missing"
          echo '::endgroup::'
        fi
      fi
    fi
    if [[ "$cached_install" != true ]]; then
      time sudo apt "${APT_OPTS[@]}" update
      time sudo apt "${APT_OPTS[@]}" install -y "${install_opts[@]}" "${packages[@]}"
    fi

    if [[ "${APT_CACHE_HIT:-false}" != true ]]; then
      # The system folders are root-owned. Caching them directly failed to
      # save, so stage only regular files (never lock/partial/auxfiles).
      mkdir -p "$APT_CACHE_DIR/archives" "$APT_CACHE_DIR/lists"
      sudo find /var/cache/apt/archives -maxdepth 1 -type f -name '*.deb' \
        -exec cp -t "$APT_CACHE_DIR/archives/" -- {} +
      sudo find /var/lib/apt/lists -maxdepth 1 -type f ! -name lock \
        -exec cp -t "$APT_CACHE_DIR/lists/" -- {} +
      sudo chown -R "$(id -u):$(id -g)" "$APT_CACHE_DIR"
    fi
    if [[ "$APT_MODE" == resolute ]]; then
      podman --version
      buildah --version
      crun --version
      skopeo --version
    fi
    ;;
  *) echo '::error::expected key or install'; exit 1 ;;
esac
