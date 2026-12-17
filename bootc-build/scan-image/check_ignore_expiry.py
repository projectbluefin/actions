#!/usr/bin/env python3
"""Refuse a Trivy ignore file that has an entry with no expiry.

scan-image lets a caller silence reviewed findings through a Trivy ignore file
(projectbluefin/utah#1852). A suppression must lapse unless someone reviews it
again, so every entry has to carry a valid expiry date:

- plain `.trivyignore`: `CVE-ID exp:YYYY-MM-DD`
- `.trivyignore.yaml`: `expired_at: YYYY-MM-DD` on each list entry

Usage: check_ignore_expiry.py <file>[,<file>...]  (comma or space separated,
as trivy-action's `trivyignores` input accepts). Exits 1 on any entry without
a valid expiry, on a missing file, or on a YAML file it cannot parse.
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _valid_date(value: object) -> bool:
    # PyYAML already turns an unquoted YYYY-MM-DD into a date.
    if isinstance(value, dt.date):
        return True
    # Only the exact YYYY-MM-DD form Trivy reads (Go layout 2006-01-02).
    # date.fromisoformat would also take 20270131 or 2027-W05-1 (Python 3.11+)
    # and strptime takes 2027-1-31; Trivy may not read those as an expiry,
    # leaving the entry to never lapse.
    text = str(value).strip()
    if not _DATE.fullmatch(text):
        return False
    try:
        dt.date(int(text[:4]), int(text[5:7]), int(text[8:]))
    except ValueError:
        return False
    return True


def check_plain(path: Path) -> list[str]:
    errors = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        exp = [f[len("exp:"):] for f in fields[1:] if f.startswith("exp:")]
        if not exp:
            errors.append(f"{path}:{lineno}: '{fields[0]}' has no exp:YYYY-MM-DD")
        elif not _valid_date(exp[0]):
            errors.append(f"{path}:{lineno}: '{fields[0]}' has an invalid expiry 'exp:{exp[0]}'")
    return errors


def check_yaml(path: Path) -> list[str]:
    try:
        import yaml
    except ImportError:
        return [f"{path}: PyYAML is not available to check expiries in a YAML ignore file"]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [f"{path}: not valid YAML: {exc}"]
    if data is None:
        return []
    if not isinstance(data, dict):
        return [f"{path}: expected a mapping of sections (vulnerabilities, secrets, ...)"]
    errors = []
    for section, entries in data.items():
        if entries is None:
            continue
        if not isinstance(entries, list):
            errors.append(f"{path}: section '{section}' is not a list")
            continue
        for index, entry in enumerate(entries):
            ident = entry.get("id", f"#{index}") if isinstance(entry, dict) else f"#{index}"
            if not isinstance(entry, dict) or "expired_at" not in entry:
                errors.append(f"{path}: {section}[{index}] '{ident}' has no expired_at")
            elif not _valid_date(entry["expired_at"]):
                errors.append(
                    f"{path}: {section}[{index}] '{ident}' has an invalid expired_at "
                    f"'{entry['expired_at']}'"
                )
    return errors


def check(spec: str) -> list[str]:
    errors = []
    for name in spec.replace(",", " ").split():
        path = Path(name)
        if not path.is_file():
            errors.append(f"{path}: ignore file not found")
        elif path.suffix in (".yaml", ".yml"):
            errors.extend(check_yaml(path))
        else:
            errors.extend(check_plain(path))
    return errors


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_ignore_expiry.py <file>[,<file>...]", file=sys.stderr)
        return 2
    errors = check(argv[1])
    for error in errors:
        print(f"::error::{error}")
    if errors:
        print(
            "::error::Every ignore entry needs an expiry so the suppression lapses unless "
            "re-reviewed (`CVE-ID exp:YYYY-MM-DD` in .trivyignore, `expired_at: YYYY-MM-DD` "
            "in .trivyignore.yaml)."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
