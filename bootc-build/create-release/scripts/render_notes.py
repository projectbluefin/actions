#!/usr/bin/env python3
# GITHUB_RELEASE_BODY_LIMIT — GitHub enforces a hard 125 000-character cap on
# release bodies (HTTP 422 "body is too long").  render_notes.py stays well
# under that by checking the assembled text against --max-chars (default
# 120 000).  When the limit would be exceeded the full notes are written to a
# separate overflow file (default release-notes-full.md) so they can be
# attached as a release asset, and a trimmed body is written to --output.
"""
render_notes.py — Generate release notes markdown.

Section order:
  1. Release card image
  2. Variants promoted table (optional, multi-image releases)
  3. Key components (notable packages from SBOM + extra-components)
  4. Package diff summary and details (collapsible)
  5. Contributors (human only, linked, no @ping)
  6. PR changelog (non-bot, grouped by type, collapsible)
  7. Desktop screenshot
  8. Supply chain verification (collapsible)
  9. Changelog link
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime


# ── Helpers ───────────────────────────────────────────────────────────────────

def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    sep = " | ".join("---" for _ in headers)
    head = " | ".join(headers)
    body = "\n".join(" | ".join(r) for r in rows)
    return f"| {head} |\n| {sep} |\n" + "\n".join(f"| {r} |" for r in
           [" | ".join(row) for row in rows])


def _load_extra_components(path: str | None) -> list[dict]:
    """Load extra key-component rows from a JSON file.

    File format: [{"label": "Kernel (Base)", "version": "6.12.0"}]
    Returns rows in the same shape as notable package dicts so they can be
    appended directly to the notable list and rendered by _section_notable().
    Returns [] when path is None or file does not exist.
    """
    if not path or not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return [
        {"name": item["label"], "version": item["version"], "prev": None, "changed": False}
        for item in data
    ]


def _load_variants(path: str | None) -> list[dict] | None:
    """Load variants JSON from disk. Returns None when path is absent."""
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ── Section builders ──────────────────────────────────────────────────────────

def _section_card(tag: str, repo: str, skip: bool = False) -> str:
    """Render the release card image line. Returns '' when skip is True."""
    if skip:
        return ""
    url = f"https://github.com/{repo}/releases/download/{tag}/release-card.png"
    return f"![Release card]({url})\n"


def _section_variants(variants: list[dict] | None) -> str:
    """Render promoted variants table. Returns '' when variants is None or empty."""
    if not variants:
        return ""
    rows = []
    notes = []
    for v in variants:
        rows.append(f"| `{v['name']}` | `{v['tag']}` | `{v['digest']}` |")
        if v.get("note"):
            notes.append(v["note"])
    table = (
        "## Variants promoted\n\n"
        "| Variant | Tag | Digest |\n"
        "|---|---|---|\n"
        + "\n".join(rows)
    )
    if notes:
        table += "\n\n" + "\n\n".join(f"> {n}" for n in notes)
    return table + "\n"


def _screenshot_slug(image: str) -> str:
    """Derive testsuite screenshot family slug from an image ref.

    Screenshots live at: {slug}-testing-smoke-latest.png
    One screenshot per image family — strip registry, tag, and variant suffixes.

    Examples:
        ghcr.io/projectbluefin/bluefin-lts-hwe  → bluefin-lts
        ghcr.io/projectbluefin/bluefin:stable    → bluefin
        ghcr.io/projectbluefin/dakota            → dakota
    """
    slug = re.sub(r"^[^/]+/[^/]+/", "", image)               # strip registry/org prefix
    slug = re.sub(r":.*$", "", slug)                           # strip tag
    slug = re.sub(r"-(hwe-nvidia|hwe|nvidia)$", "", slug)     # strip variant suffix
    return slug


def _section_screenshot(
    image: str,
    tag: str,
    project_name: str,
    *,
    repo: str = "",
    screenshot_asset: str = "",
    skip: bool = False,
) -> str:
    """Render desktop screenshot section with HTML img tag and caption."""
    if skip:
        return ""
    if screenshot_asset and repo:
        url = f"https://github.com/{repo}/releases/download/{tag}/{screenshot_asset}"
    else:
        slug = _screenshot_slug(image)
        url = (
            f"https://projectbluefin.github.io/testsuite/screenshots/"
            f"{slug}-testing-smoke-latest.png"
        )
    base_image = re.sub(r"^[^/]+/[^/]+/", "", image)
    return (
        "## Desktop Screenshot\n\n"
        f'<img src="{url}" alt="{project_name} desktop — {tag}" width="100%">\n\n'
        f"*Captured from `{base_image}:testing` during automated e2e validation — "
        f"[testsuite](https://github.com/projectbluefin/testsuite)*\n"
    )


def _section_notable(notable: list[dict]) -> str:
    if not notable:
        return ""
    rows = []
    for p in notable:
        change = ""
        if p.get("changed") and p.get("prev"):
            change = f"`{p['prev']}` → `{p['version']}`"
        rows.append(
            f"| **{p['name']}** | `{p['version']}` | {change} |"
        )
    return (
        "## Key components\n\n"
        "| Component | Version | Change |\n"
        "|---|---|---|\n"
        + "\n".join(rows)
        + "\n"
    )


def _section_diff_summary(diff: dict, has_prev: bool, total: int) -> str:
    if not total:
        return "> The package list for this release is not available.\n"
    if not has_prev:
        return (
            f"> **{total} packages** in this image. "
            "No previous release baseline.\n"
        )
    parts = []
    if diff["changed_count"]:
        parts.append(f"**{diff['changed_count']} updated**")
    if diff["added_count"]:
        parts.append(f"**{diff['added_count']} added**")
    if diff["removed_count"]:
        parts.append(f"**{diff['removed_count']} removed**")
    summary = ", ".join(parts) if parts else "no package changes"
    return (
        f"> {summary} since the previous release. "
        f"**{total} packages** total.\n"
    )


def _section_diff_details(diff: dict, has_prev: bool) -> str:
    if not has_prev:
        return ""
    blocks: list[str] = []

    if diff["changed"]:
        rows = "\n".join(
            f"| `{c['name']}` | `{c['prev']}` | `{c['curr']}` |"
            for c in diff["changed"]
        )
        blocks.append(
            f"<details>\n"
            f"<summary>↑ {diff['changed_count']} updated packages</summary>\n\n"
            f"| Package | From | To |\n"
            f"|---|---|---|\n"
            f"{rows}\n\n"
            f"</details>"
        )

    if diff["added"]:
        rows = "\n".join(
            f"| `{a['name']}` | `{a['version']}` |"
            for a in diff["added"]
        )
        blocks.append(
            f"<details>\n"
            f"<summary>+ {diff['added_count']} added packages</summary>\n\n"
            f"| Package | Version |\n"
            f"|---|---|\n"
            f"{rows}\n\n"
            f"</details>"
        )

    if diff["removed"]:
        rows = "\n".join(
            f"| `{r['name']}` | `{r['version']}` |"
            for r in diff["removed"]
        )
        blocks.append(
            f"<details>\n"
            f"<summary>− {diff['removed_count']} removed packages</summary>\n\n"
            f"| Package | Last version |\n"
            f"|---|---|\n"
            f"{rows}\n\n"
            f"</details>"
        )

    if not blocks:
        return ""
    return "## Package changes\n\n" + "\n\n".join(blocks) + "\n"


# ── GitHub generate-notes parsing ─────────────────────────────────────────────

_BOT_PATTERN = re.compile(r"\[bot\]$|^github-actions$|^renovate$|^dependabot$")


def _parse_github_notes(body: str) -> dict:
    """Parse GitHub generate-notes API response body.

    Returns {"contributors": list[str], "prs": list[dict]}
    where prs are non-bot entries with keys: title, number, author, type.
    type is one of: "feat", "fix", "other".
    """
    contributors: list[str] = []
    prs: list[dict] = []

    # ── Extract contributors from ## New Contributors section ─────────────
    contrib_section = re.search(
        r"## New Contributors\n(.*?)(?:\n## |\n\*\*Full Changelog|$)",
        body, re.DOTALL
    )
    if contrib_section:
        for m in re.finditer(r"@([A-Za-z0-9_-]+(?:\[bot\])?)", contrib_section.group(1)):
            username = m.group(1)
            if not _BOT_PATTERN.search(username):
                contributors.append(username)

    # ── Extract PRs from ## What's Changed section ────────────────────────
    changed_section = re.search(
        r"## What's Changed\n(.*?)(?:\n## |\n\*\*Full Changelog|$)",
        body, re.DOTALL
    )
    if changed_section:
        # Each line: "* {title} by @{author} in https://.../{number}"
        pr_pattern = re.compile(
            r"^\* (.+?) by @([A-Za-z0-9_-]+(?:\[bot\])?) in https://[^\s]+/(\d+)\s*$",
            re.MULTILINE,
        )
        for m in pr_pattern.finditer(changed_section.group(1)):
            title, author, number = m.group(1), m.group(2), m.group(3)
            if _BOT_PATTERN.search(author):
                continue
            pr_type = "other"
            if title.startswith("feat"):
                pr_type = "feat"
            elif title.startswith("fix"):
                pr_type = "fix"
            prs.append({"title": title, "number": number, "author": author, "type": pr_type})

    return {"contributors": contributors, "prs": prs}


def _section_contributors(contributors: list[str]) -> str:
    """Render human contributors as linked names (no @-ping)."""
    if not contributors:
        return ""
    links = " · ".join(
        f"[{u}](https://github.com/{u})" for u in contributors
    )
    return f"## Contributors\n\n{links}\n"


def _section_pr_changelog(prs: list[dict]) -> str:
    """Render non-bot PRs grouped by type in a collapsible details block."""
    if not prs:
        return ""

    groups: dict[str, list[dict]] = {"feat": [], "fix": [], "other": []}
    for pr in prs:
        groups.setdefault(pr.get("type", "other"), []).append(pr)

    group_titles = {"feat": "Features", "fix": "Fixes", "other": "Other Changes"}
    blocks: list[str] = []
    for key in ("feat", "fix", "other"):
        if not groups[key]:
            continue
        lines = "\n".join(f"- {pr['title']} (#{pr['number']})" for pr in groups[key])
        blocks.append(f"**{group_titles[key]}**\n\n{lines}")

    body = "\n\n".join(blocks)
    return (
        "<details>\n"
        "<summary>Merged since last release</summary>\n\n"
        f"{body}\n\n"
        "</details>\n"
    )


def _section_supply_chain(
    *,
    image: str,
    digest: str,
    repo: str,
    tag: str,
    cert_regexp: str,
    sbom_filename: str,
    docs_url: str,
    total: int,
) -> str:
    """
    Supply chain verification section using CNCF / OpenSSF tools:
      - cosign   (Sigstore, CNCF ecosystem) — image signature & attestations
      - oras     (CNCF graduated)           — SBOM OCI referrer
      - slsa-verifier (OpenSSF)             — SLSA Build L2 provenance

    Install all three via Homebrew:
        brew install cosign oras slsa-verifier
    Or see:
        https://github.com/sigstore/cosign
        https://oras.land
        https://github.com/slsa-framework/slsa-verifier
    """
    image_at_digest = f"{image}@{digest}"
    asset_link = (
        f"[`{sbom_filename}`](https://github.com/{repo}/releases/download/{tag}/{sbom_filename})"
    )

    # With no packages, the release asset is a stand-in and we cannot tell
    # whether the image itself carries an SBOM, so promise neither.
    if total:
        intro = "This image is signed, attested, and ships a full SPDX-JSON SBOM."
        referrer = "The SBOM ([SPDX 2.3 JSON](https://spdx.dev/)) is attached to the image as an"
        asset_note = f"The SBOM is also attached to this release as\n{asset_link}."
        attestation = "The SBOM is also stored as a signed"
    else:
        intro = (
            "This image is signed and attested. The package list (SBOM) for this release\n"
            "is not available, so the SBOM steps below may find nothing."
        )
        referrer = "If an SBOM ([SPDX 2.3 JSON](https://spdx.dev/)) was published, it is attached to the image as an"
        asset_note = f"The {asset_link}\nfile attached to this release lists no packages."
        attestation = "If an SBOM was published, it is also stored as a signed"

    body = f"""\
## Supply chain

{intro}
Every artifact below is verifiable without trusting this release page.

**Tools required** — install via Homebrew or see links in each section:

```bash
brew install cosign oras slsa-verifier
```

---

### 1 — Verify the image signature

[cosign](https://github.com/sigstore/cosign) (Sigstore) verifies the keyless
OIDC signature created by GitHub Actions at build time.

```bash
cosign verify \\
  --certificate-identity-regexp '{cert_regexp}' \\
  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' \\
  {image_at_digest}
```

A valid response lists the certificate subject and OIDC issuer. Any tampered
image will produce a verification error.

---

### 2 — Fetch and inspect the SBOM

{referrer}
[OCI referrer](https://oras.land) using
[ORAS](https://github.com/oras-project/oras) (CNCF graduated project).

```bash
# Discover the attached SBOM referrer
oras discover \\
  --artifact-type application/vnd.spdx+json \\
  {image_at_digest}

# Pull the SBOM to disk (replace SBOM_DIGEST with the digest from above)
oras pull \\
  --artifact-type application/vnd.spdx+json \\
  {image}@<SBOM_DIGEST>
```

{asset_note}

---

### 3 — Verify the SBOM attestation

{attestation}
[GitHub SBOM attestation](https://docs.github.com/en/actions/security-guides/using-artifact-attestations-to-establish-provenance-for-builds)
in the Sigstore transparency log.

```bash
cosign verify-attestation \\
  --type https://spdx.dev/Document \\
  --certificate-identity-regexp '{cert_regexp}' \\
  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' \\
  {image_at_digest} \\
  | jq -r '.payload | @base64d | fromjson | .predicate.name'
```

---

### 4 — Verify SLSA Build L2 provenance

[slsa-verifier](https://github.com/slsa-framework/slsa-verifier) (OpenSSF)
checks that this image was built by the expected workflow on the expected
source repository — not on a developer's laptop or a forked CI runner.

```bash
slsa-verifier verify-image \\
  {image_at_digest} \\
  --source-uri 'github.com/{repo}' \\
  --source-versioned-tag '{tag}'
```

You can also inspect the raw provenance:

```bash
cosign verify-attestation \\
  --type slsaprovenance1 \\
  --certificate-identity-regexp '{cert_regexp}' \\
  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' \\
  {image_at_digest} \\
  | jq -r '.payload | @base64d | fromjson | .predicate'
```

---

Full changelog and verification guide → {docs_url}
"""
    return f"<details>\n<summary>Supply chain verification</summary>\n\n{body}\n</details>\n"


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description="Generate release notes markdown.")
    ap.add_argument("--versions",         required=True,
                    help="Path to versions.json (from sbom_diff.py)")
    ap.add_argument("--sbom",             required=True,
                    help="Path to current SPDX-JSON SBOM")
    ap.add_argument("--tag",              required=True)
    ap.add_argument("--title",            required=True)
    ap.add_argument("--image",            required=True,
                    help="Full image ref without tag (e.g. ghcr.io/projectbluefin/bluefin)")
    ap.add_argument("--digest",           required=True,
                    help="Image digest (sha256:...)")
    ap.add_argument("--repo",             required=True,
                    help="GitHub repo slug (org/repo)")
    ap.add_argument("--project-name",     default="Bluefin")
    ap.add_argument("--cert-regexp",      required=True,
                    help="cosign --certificate-identity-regexp value")
    ap.add_argument("--docs-url",
                    default="https://docs.projectbluefin.io/changelogs")
    ap.add_argument("--sbom-filename",    default="",
                    help="Filename of the SBOM release asset")
    ap.add_argument("--variants",         default=None,
                    help="Path to variants JSON file (optional)")
    ap.add_argument("--extra-components", default=None,
                    help="Path to extra key-component rows JSON (optional)")
    ap.add_argument("--github-notes",     default=None,
                    help="Path to GitHub generate-notes API JSON response (optional)")
    ap.add_argument("--output",           default="release-notes.md")
    ap.add_argument("--max-chars",        type=int, default=120_000,
                    help="Hard cap on release body (GitHub limit is 125 000)")
    ap.add_argument("--overflow-file",    default="release-notes-full.md",
                    help="Path to write full notes when truncation occurs")
    ap.add_argument("--skip-screenshot",  action="store_true",
                    help="Omit desktop screenshot section from release notes")
    ap.add_argument("--screenshot-asset", default="",
                    help="Filename of the desktop screenshot release asset (optional)")
    ap.add_argument("--skip-card",        action="store_true",
                    help="Omit the release card image line from release notes")
    args = ap.parse_args()

    for path, label in [(args.versions, "--versions"), (args.sbom, "--sbom")]:
        if not os.path.isfile(path):
            print(f"ERROR: {label} file not found: {path}", file=sys.stderr)
            sys.exit(1)

    with open(args.versions, encoding="utf-8") as f:
        versions = json.load(f)

    sbom_filename = args.sbom_filename or os.path.basename(args.sbom)

    # Load optional inputs
    variants       = _load_variants(args.variants)
    extra_comps    = _load_extra_components(args.extra_components)
    github_parsed  = _parse_github_notes(
        json.load(open(args.github_notes, encoding="utf-8")).get("body", "")
        if args.github_notes and os.path.isfile(args.github_notes)
        else ""
    )

    notable_all = versions["notable"] + extra_comps
    total       = versions.get("total_packages", 0)

    sections = [
        _section_card(args.tag, args.repo, skip=args.skip_card),
        "",
        _section_variants(variants),
        "",
        _section_notable(notable_all),
        "",
        _section_diff_summary(versions["diff"], versions["has_prev"], total),
        "",
        _section_diff_details(versions["diff"], versions["has_prev"]),
        "",
        _section_contributors(github_parsed["contributors"]),
        "",
        _section_pr_changelog(github_parsed["prs"]),
        "",
        _section_screenshot(
            args.image,
            args.tag,
            args.project_name,
            repo=args.repo,
            screenshot_asset=args.screenshot_asset,
            skip=args.skip_screenshot,
        ),
        "",
        _section_supply_chain(
            image=args.image,
            digest=args.digest,
            repo=args.repo,
            tag=args.tag,
            cert_regexp=args.cert_regexp,
            sbom_filename=sbom_filename,
            docs_url=args.docs_url,
            total=total,
        ),
        "",
        f"Full changelog \u2192 {args.docs_url}\n",
    ]

    notes = "\n".join(s for s in sections if s is not None)

    if len(notes) > args.max_chars:
        with open(args.overflow_file, "w", encoding="utf-8") as f:
            f.write(notes)
        print(
            f"::warning::Release notes are {len(notes):,} chars "
            f"(limit {args.max_chars:,}). Full notes written to "
            f"'{args.overflow_file}' — it will be attached as a release asset.",
            file=sys.stderr,
        )

        asset_ref = os.path.basename(args.overflow_file)
        # Absolute URL: a release page resolves a relative link against
        # /releases/tag/, where the asset does not exist.
        asset_url = f"https://github.com/{args.repo}/releases/download/{args.tag}/{asset_ref}"
        overflow_note = (
            f"_The full package diff details exceed GitHub's release-body limit. "
            f"They are attached as [`{asset_ref}`]({asset_url})._\n"
        )
        compact_sections = [
            _section_card(args.tag, args.repo, skip=args.skip_card),
            "",
            _section_variants(variants),
            "",
            _section_notable(notable_all),
            "",
            _section_diff_summary(versions["diff"], versions["has_prev"], total),
            "",
            overflow_note,
            "",
            _section_contributors(github_parsed["contributors"]),
            "",
            _section_pr_changelog(github_parsed["prs"]),
            "",
            _section_screenshot(
            args.image,
            args.tag,
            args.project_name,
            repo=args.repo,
            screenshot_asset=args.screenshot_asset,
            skip=args.skip_screenshot,
        ),
            "",
            _section_supply_chain(
                image=args.image,
                digest=args.digest,
                repo=args.repo,
                tag=args.tag,
                cert_regexp=args.cert_regexp,
                sbom_filename=sbom_filename,
                docs_url=args.docs_url,
                total=total,
            ),
            "",
            f"Full changelog \u2192 {args.docs_url}\n",
        ]
        notes = "\n".join(s for s in compact_sections if s is not None)

        if len(notes) > args.max_chars:
            notes = notes[: args.max_chars - 12] + "\n\n\u2026*(truncated)*"
            print(
                "::warning::Compact release notes still exceeded the limit \u2014 "
                "hard-truncated.",
                file=sys.stderr,
            )

    with open(args.output, "w", encoding="utf-8") as f:
        f.write(notes)
    print(f"Release notes written: {args.output} ({len(notes):,} chars)")


if __name__ == "__main__":
    main()
