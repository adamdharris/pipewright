"""The candidate log of the architecture reviews of a run (reviews/candidates.json).

An architecture review reads the target repository and proposes candidates: changes that make a
module deeper or remove a second copy. The log keeps each candidate with an ID (R-NNN), a status
and the Bolt that built it, so that the next review does not raise it again, and so that status.py
can show a candidate that rests on a provisional answer (see GLOSSARY.md: Review candidate).

Status of a candidate:
  proposed     a review raised it; no person has looked at it
  provisional  the agent answered its design questions for the person; a person must confirm them
  decided      a person agreed it; "by" names the person
  built        a Bolt built it; "bolt" names the Bolt
  rejected     a person dropped it; the next review does not raise it again
"""
from __future__ import annotations

import re

LOG = "reviews/candidates.json"
STATUSES = ("proposed", "provisional", "decided", "built", "rejected")
CLOSED = ("decided", "built", "rejected")   # the next review reads these and does not raise them again
ID_RE = re.compile(r"R-\d{3}")


def _key(title: str) -> str:
    return re.sub(r"\W+", " ", title).strip().lower()


def candidates(log: dict) -> list[dict]:
    return list(log.get("candidates") or [])


def problems(log: dict) -> list[str]:
    """What is wrong in the log: a bad ID or status, a repeated ID, a built candidate with no Bolt, a decision with no person."""
    out, seen = [], set()
    for c in candidates(log):
        cid = c.get("id", "?")
        if not ID_RE.fullmatch(str(cid)):
            out.append(f"{cid}: the ID is not R-NNN")
        if cid in seen:
            out.append(f"{cid}: the ID occurs more than once")
        seen.add(cid)
        st = c.get("status")
        if st not in STATUSES:
            out.append(f"{cid}: the status {st!r} is not one of {', '.join(STATUSES)}")
        if not c.get("title"):
            out.append(f"{cid}: no title")
        if st == "built" and not c.get("bolt"):
            out.append(f"{cid}: built, but no Bolt is named")
        if st in ("decided", "rejected") and not c.get("by"):
            out.append(f"{cid}: {st}, but no person is named")
    return out


def counts(log: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in candidates(log):
        out[c.get("status", "proposed")] = out.get(c.get("status", "proposed"), 0) + 1
    return out


def provisional(log: dict) -> list[str]:
    return [c["id"] for c in candidates(log) if c.get("status") == "provisional"]


def merge(log: dict, new: list[dict], review: str, today: str) -> tuple[dict, list[str], list[str]]:
    """Add the candidates of one review. A candidate with the title of a logged one is not added again.

    Returns the new log, the IDs added and the IDs that were already in the log.
    """
    have = candidates(log)
    by_title = {_key(c.get("title", "")): c for c in have}
    nums = [int(c["id"][2:]) for c in have if ID_RE.fullmatch(str(c.get("id", "")))]
    nxt = max(nums, default=0) + 1
    added, again = [], []
    for n in new:
        title = (n.get("title") or "").strip()
        if not title:
            raise ValueError("a candidate has no title")
        st = n.get("status", "proposed")
        if st not in ("proposed", "provisional"):
            raise ValueError(f"{title}: a review adds a candidate as proposed or provisional, not {st}")
        old = by_title.get(_key(title))
        if old:
            again.append(old["id"])
            if review not in old.setdefault("reviews", []):
                old["reviews"].append(review)
            continue
        c = {"id": f"R-{nxt:03d}", "title": title, "status": st, "reviews": [review], "updated": today}
        for k in ("finding", "modules", "note"):
            if n.get(k):
                c[k] = n[k]
        nxt += 1
        have.append(c)
        by_title[_key(title)] = c
        added.append(c["id"])
    return {**log, "candidates": have}, added, again


def set_status(log: dict, cid: str, status: str, today: str, by: str | None = None, bolt: str | None = None,
               note: str | None = None) -> dict:
    """Change the status of one candidate. Built needs a Bolt; decided and rejected need a person."""
    if status not in STATUSES:
        raise ValueError(f"the status {status!r} is not one of {', '.join(STATUSES)}")
    have = candidates(log)
    for i, c in enumerate(have):
        if c.get("id") == cid:
            c = {**c, "status": status, "updated": today}
            for k, v in (("by", by), ("bolt", bolt), ("note", note)):
                if v:
                    c[k] = v
            bad = problems({"candidates": [c]})
            if bad:
                raise ValueError("; ".join(bad))
            have[i] = c
            return {**log, "candidates": have}
    raise KeyError(f"no candidate {cid} in {LOG}")
