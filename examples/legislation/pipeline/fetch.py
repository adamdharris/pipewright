#!/usr/bin/env python3
"""Fetch the legislation of the case study into a folder, and record the sha256 of each file.

usage: fetch.py [--manifest <manifest.yml>] [--out <folder>] [--only <id>] [--check]

--manifest  the sources to fetch (default: ../sample/manifest.yml). The files go next to it, or to --out.
--only      fetch one source of the manifest, by its id.
--check     fetch nothing: check that each file exists and has the sha256 of the manifest. Exit 1 if not.

The legislation websites ask for polite use: one request a second at most, and a User-Agent that says who you are.
Set PIPEWRIGHT_FETCH_CONTACT to an e-mail address or URL to add it to the User-Agent.
UK content: Open Government Licence v3.0. Queensland content: CC BY 4.0. See ../ATTRIBUTION.md.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import sys
import time
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE.parent / "sample" / "manifest.yml"
DELAY = 1.0          # seconds between requests
SAMPLE_LIMIT = 1_000_000   # bytes: the committed sample stays small


def opt(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def user_agent() -> str:
    contact = os.environ.get("PIPEWRIGHT_FETCH_CONTACT", "https://github.com/adamdharris/pipewright")
    return f"pipewright-legislation-case-study/0.1 (+{contact})"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(), "Accept": "application/xml, application/atom+xml"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def check(manifest: dict, folder: Path) -> list[str]:
    """The problems of the files against the manifest: missing, or another sha256."""
    out = []
    for s in manifest["sources"]:
        f = folder / s["file"]
        if not f.is_file():
            out.append(f"{s['id']}: no file {s['file']}")
        elif sha256(f.read_bytes()) != s.get("sha256"):
            out.append(f"{s['id']}: {s['file']} does not have the sha256 of the manifest")
    return out


def main(argv: list[str]) -> int:
    mpath = Path(opt(argv, "--manifest") or DEFAULT_MANIFEST)
    folder = Path(opt(argv, "--out") or mpath.parent)
    manifest = yaml.safe_load(mpath.read_text(encoding="utf-8"))
    if "--check" in argv:
        problems = check(manifest, folder)
        print("\n".join(problems) or f"{len(manifest['sources'])} files match {mpath.name}")
        return 1 if problems else 0
    only = opt(argv, "--only")
    todo = [s for s in manifest["sources"] if not only or s["id"] == only]
    if only and not todo:
        raise SystemExit(f"No source {only} in {mpath}")
    for n, s in enumerate(todo):
        if n:
            time.sleep(DELAY)
        data = fetch(s["url"])
        f = folder / s["file"]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        s["sha256"], s["bytes"] = sha256(data), len(data)
        s["fetched"] = dt.date.today().isoformat()
        print(f"{len(data):>9}  {s['id']}  {s['url']}")
    if folder == mpath.parent:
        mpath.write_text(_with_header(mpath.read_text(encoding="utf-8"), manifest), encoding="utf-8")
        total = sum(s.get("bytes") or 0 for s in manifest["sources"])
        if total > SAMPLE_LIMIT:
            print(f"warning: the sample is {total} bytes, more than {SAMPLE_LIMIT}: keep the committed sample small")
    return 0


def _with_header(old: str, manifest: dict) -> str:
    """The manifest text: its comment lines first, then the data."""
    head = "".join(line + "\n" for line in old.splitlines() if line.startswith("#"))
    return head + yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True, width=120)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
