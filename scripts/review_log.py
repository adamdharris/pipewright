#!/usr/bin/env python3
"""The architecture reviews of a run: what a review reads first, and the log of its candidates.

usage: review_log.py inputs <system> [--workspace <dir>]
       review_log.py add <system> --report <file> --candidates <file.json> [--with <file>]... [--workspace <dir>]
       review_log.py set <system> <R-id> --status <status> [--by "<name>"] [--bolt <B-id>] [--note "<text>"] [--workspace <dir>]
       review_log.py check <system> [--workspace <dir>]

Subcommands:
  inputs  print, as JSON, what a review reads before it starts: the decision records, the candidates that are
          closed (decided, built or rejected: do not raise them again), the open candidates, the conformance
          checks that fired, and the repositories of SCOPE.yml.
  add     copy the report (and each --with file, for example a design tree) to reviews/ in the run, and add
          its candidates to reviews/candidates.json. A candidate is a JSON object with "title" and, optionally,
          "status" (proposed or provisional), "finding", "modules" and "note". A candidate with the title of a
          logged candidate is not added again.
  set     change the status of one candidate. built needs --bolt; decided and rejected need --by.
  check   list the problems of the log. Exit 1 when there is one.
The rules of the log are in pipewright/reviews.py.
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import reviews as R  # noqa: E402
from pipewright.core import opt, opts, workspace_from_args  # noqa: E402
from pipewright.run import Run  # noqa: E402


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def inputs(ws, argv: list[str]) -> int:
    rn = Run(ws)
    ddir = ws.dir / "decisions"
    decisions = []
    for p in sorted(ddir.glob("D-*.md")) if ddir.is_dir() else []:
        decisions.append({"id": "-".join(p.stem.split("-")[:2]), "title": _title(rn.read_text(p), p.stem),
                          "record": f"decisions/{p.name}"})
    log = rn.read(R.LOG)
    cands = R.candidates(log)
    fired = [{k: r.get(k) for k in ("check", "rules", "detail", "items")}
             for r in rn.read("conformance.json").get("results", []) if r.get("status") == "fired"]
    scope = rn.scope if (ws.dir / "SCOPE.yml").exists() else {}
    out = {"system": ws.system, "decisions": decisions,
           "closed": [c for c in cands if c.get("status") in R.CLOSED],
           "open": [c for c in cands if c.get("status") not in R.CLOSED],
           "conformance": fired, "repositories": scope.get("repositories") or [],
           "log_problems": R.problems(log)}
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    return 0


def add(ws, argv: list[str]) -> int:
    report, cfile = opt(argv, "--report"), opt(argv, "--candidates")
    if not report or not cfile:
        raise SystemExit("add needs --report <file> and --candidates <file.json>")
    rn = Run(ws)
    today = date.today().isoformat()
    copied = []
    for f in [report, *opts(argv, "--with")]:
        p = Path(f)
        name = p.name if p.name.startswith(today) else f"{today}-{p.name}"
        rn.write_text(f"reviews/{name}", p.read_bytes().decode("utf-8"))
        copied.append(f"reviews/{name}")
    data = json.loads(Path(cfile).read_text(encoding="utf-8"))
    new = data.get("candidates", []) if isinstance(data, dict) else data
    try:
        log, added, again = R.merge(rn.read(R.LOG), new, copied[0], today)
    except ValueError as e:
        raise SystemExit(str(e))
    rn.write(R.LOG, log)
    print(f"Copied: {', '.join(copied)}.")
    print(f"Added: {', '.join(added) or 'none'}. Already in the log: {', '.join(again) or 'none'}.")
    return 0


def set_(ws, argv: list[str]) -> int:
    rest = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or not argv[i - 1].startswith("--"))]
    if len(rest) < 2 or not opt(argv, "--status"):
        raise SystemExit("usage: review_log.py set <system> <R-id> --status <status> [--by <name>] [--bolt <B-id>] [--note <text>]")
    rn = Run(ws)
    try:
        log = R.set_status(rn.read(R.LOG), rest[1], opt(argv, "--status"), date.today().isoformat(),
                           by=opt(argv, "--by"), bolt=opt(argv, "--bolt"), note=opt(argv, "--note"))
    except (KeyError, ValueError) as e:
        raise SystemExit(str(e).strip("'\""))
    rn.write(R.LOG, log)
    print(f"{rest[1]}: {opt(argv, '--status')}.")
    return 0


def check(ws, argv: list[str]) -> int:
    log = Run(ws).read(R.LOG)
    bad = R.problems(log)
    for p in bad:
        print(p)
    cnt = R.counts(log)
    print(f"{len(R.candidates(log))} candidates: " + (", ".join(f"{n} {s}" for s, n in sorted(cnt.items())) or "none") + ".")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    subs = {"inputs": inputs, "add": add, "set": set_, "check": check}
    if not argv or argv[0] not in subs:
        raise SystemExit(__doc__)
    return subs[argv[0]](workspace_from_args(argv[1:]), argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
