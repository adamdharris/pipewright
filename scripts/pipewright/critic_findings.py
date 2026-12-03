"""The lifecycle of a Critic finding, and what it means for the plan.

All Critic finding state changes are here, so the precedence rules apply the same way on every path:

| Event | Function | Rule |
|---|---|---|
| Probes run again | `refresh` | A known ID keeps status, severity, refuter, decision and tracked_by. A finding that the probes no longer give stays. |
| Finder adds findings | `add` | A new ID is a candidate. A known ID is not changed: the first one wins. |
| Refuter gives verdicts | `judge` | Only blocker or high findings with no human decision. Real: kept. Not real with an item: tracked, but split when the item is its own ready item. Not real: split. No verdict: unverified, and only for a candidate of this round. |
| A person decides | `decide` | Final: keep, drop, park or tracked (with an item). A later refresh or refuter round does not change it. |
| TARGET lists the finding | `refresh`, `add`, `judge` | `critic: [CF-...]` on a TARGET item makes the finding tracked by that item. This wins over the refuter and over a human decision. |

What the plan reads (`blockers`, `is_hard`, `to_decide`):

- A kept finding of severity blocker, high or medium is a critic blocker of each of its items, except an item that lists it in `critic:`. Blocker and high block the item; medium needs agreement; low does not change readiness.
- A split or unverified finding is for a person to decide. It does not change readiness.

The functions return new lists and do not change their inputs. They do no IO: the Run reads and writes CRITIC.json.
"""
from __future__ import annotations

import copy
import hashlib

SEVERITY_ORDER = {"blocker": 0, "high": 1, "medium": 2, "low": 3}
STATUS_GROUPS = ("kept", "split", "unverified", "candidate", "tracked", "parked", "dropped", "refuted")
VERDICTS = {"keep": "kept", "drop": "dropped", "park": "parked", "tracked": "tracked"}

REFUTED_SEVERITIES = ("blocker", "high")
BLOCKING_SEVERITIES = ("blocker", "high", "medium")
HARD_SEVERITIES = ("blocker", "high")
TO_DECIDE = ("split", "unverified")


class LifecycleError(ValueError):
    """A request that the lifecycle rules reject. The message is for a person."""


def finding_id(f: dict) -> str:
    """The stable ID of a finding: the same lens, first item and probe (or title) give the same ID."""
    items = f.get("items") or []
    key = f"{f.get('lens', '')}::{items[0] if items else '-'}::{f.get('probe') or f.get('title') or f.get('what') or ''}"
    return f"CF-{f.get('lens', '')}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:6]}"


def _entry(f: dict, fid: str, severity: str) -> dict:
    return {"id": fid, "lens": f.get("lens"), "probe": f.get("probe"), "severity": severity,
            "items": f.get("items", []), "what": f.get("what", ""), "where": f.get("where", ""),
            "why": f.get("why", ""), "change": f.get("change", ""), "evidence": f.get("evidence", []),
            "status": "candidate", "refuter": None, "decision": None}


def _sorted(findings: list[dict]) -> list[dict]:
    return sorted(findings, key=lambda f: (SEVERITY_ORDER.get(f.get("severity", "low"), 4), f.get("id", "")))


def _track(findings: list[dict], target: dict | None) -> None:
    links = {cid: it.get("id") for it in ((target or {}).get("items") or []) for cid in (it.get("critic") or [])}
    for f in findings:
        if f.get("id") in links:
            f["status"] = "tracked"
            f["tracked_by"] = links[f["id"]]


def refresh(prior: list[dict], probed: list[dict], target: dict | None) -> list[dict]:
    """The findings after the probes ran again."""
    old = {f["id"]: copy.deepcopy(f) for f in prior}
    merged, seen = [], set()
    for f in probed:
        fid = finding_id(f)
        seen.add(fid)
        e = _entry(f, fid, f.get("severity", "high"))
        if fid in old:
            p = old[fid]
            e.update(status=p.get("status", "candidate"), severity=p.get("severity", e["severity"]),
                     refuter=p.get("refuter"), decision=p.get("decision"))
            if "tracked_by" in p:
                e["tracked_by"] = p["tracked_by"]
        merged.append(e)
    merged += [p for fid, p in old.items() if fid not in seen]
    _track(merged, target)
    return _sorted(merged)


def add(findings: list[dict], raw: list[dict], target: dict | None) -> list[dict]:
    """The findings after a finder added `raw`."""
    out = copy.deepcopy(findings)
    known = {f["id"] for f in out}
    for r in raw:
        f = dict(r, probe=r.get("probe"))
        fid = finding_id(f)
        if fid not in known:
            known.add(fid)
            out.append(_entry(f, fid, f.get("severity", "low")))
    _track(out, target)
    return _sorted(out)


def judge(findings: list[dict], verdicts: list[dict], readiness: dict[str, str] | None,
          target: dict | None) -> list[dict]:
    """The findings after a refuter round. `readiness` is the Readiness of each plan item, or None with no plan."""
    out = copy.deepcopy(findings)
    by_id = {f["id"]: f for f in out}
    for v in verdicts:
        vid = v.get("id")
        if vid not in by_id:
            raise LifecycleError(f"verdict rejected for {vid}: finding not found")
        if by_id[vid].get("severity") in ("medium", "low"):
            raise LifecycleError(f"verdict rejected for {vid}: refuter does not run on medium or low findings")
    v_map = {v["id"]: v for v in verdicts if "id" in v}
    for f in out:
        if f.get("severity") not in REFUTED_SEVERITIES or f.get("decision"):
            continue
        if f["id"] in v_map:
            v = v_map[f["id"]]
            real, trk, asev = v.get("real"), v.get("tracked_by"), v.get("severity")
            refuter = {"real": real, "reason": v.get("reason", ""), "severity": asev or f["severity"]}
            if real is True:
                f["status"] = "kept"
                if asev:
                    f["severity"] = asev
            elif real is False:
                own_ready = readiness is not None and trk and trk in (f.get("items") or []) and readiness.get(trk) == "ready"
                if own_ready:
                    f["status"] = "split"
                    refuter["note"] = "Self-tracked: a ready item does not track its own gap. A person decides."
                    f.pop("tracked_by", None)
                elif trk:
                    f["status"] = "tracked"
                    f["tracked_by"] = trk
                else:
                    f["status"] = "split"
            elif real is None:
                f["status"] = "unverified"
            f["refuter"] = refuter
        elif f.get("status", "candidate") == "candidate":
            # Only a candidate of this round lacks a verdict. A verdict of an earlier round stays.
            f["status"] = "unverified"
            if f.get("refuter") is None:
                f["refuter"] = {"real": None, "reason": "No refuter verdict.", "severity": f["severity"]}
    _track(out, target)
    return _sorted(out)


def decide(findings: list[dict], cid: str, verdict: str, by: str, date: str,
           item: str | None = None, note: str | None = None) -> list[dict]:
    """The findings after a person decided on finding `cid`."""
    if verdict not in VERDICTS:
        raise LifecycleError("verdict must be keep, drop, park or tracked")
    if not by:
        raise LifecycleError("--by is required")
    if verdict == "tracked" and not item:
        raise LifecycleError("--item is required when verdict is tracked")
    out = copy.deepcopy(findings)
    f = next((x for x in out if x.get("id") == cid), None)
    if not f:
        raise LifecycleError(f"finding not found: {cid}")
    f["status"] = VERDICTS[verdict]
    if verdict == "tracked":
        f["tracked_by"] = item
    f["decision"] = {"verdict": verdict, "by": by, "date": date, "note": note or "", "item": item or ""}
    return _sorted(out)


def blockers(findings: list[dict], item: dict) -> list[dict]:
    """The critic blockers of a TARGET item: its kept findings that it does not list in `critic:`."""
    listed = item.get("critic") or []
    return [{"kind": "critic", "finding": f["id"], "severity": f["severity"], "text": f.get("what", ""),
             "change": f.get("change", ""), "recommendation": f.get("change", "")}
            for f in findings
            if f.get("status") == "kept" and f.get("severity") in BLOCKING_SEVERITIES
            and item["id"] in (f.get("items") or []) and f["id"] not in listed]


def is_hard(blocker: dict) -> bool:
    """A critic blocker that blocks its item, not one that only needs agreement."""
    return blocker.get("kind") == "critic" and blocker.get("severity") in HARD_SEVERITIES


def to_decide(findings: list[dict]) -> list[dict]:
    """The findings that a person keeps or drops: split or unverified."""
    return [{"id": f["id"], "severity": f.get("severity"), "lens": f.get("lens"), "items": f.get("items", []),
             "what": f.get("what", ""), "change": f.get("change", ""), "status": f.get("status")}
            for f in findings if f.get("status") in TO_DECIDE]
