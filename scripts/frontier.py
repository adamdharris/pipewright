#!/usr/bin/env python3
"""The decision frontier of a plan: the open questions to put to people next, for grill-me.

usage: frontier.py <system> [--workspace <dir>] [scope] [--json]

Scope (one of):
  (none)            the lowest phase that still has an open question
  --item T-RAW-4    one item, or several: --item T-RAW-4,T-RAW-6
  --phase 2         one phase
  --all             every item that is not ready, in all phases
  --discuss         only the items parked as "discuss" in DECISION_REVIEWS.json
  --confirm         only the items answered as "proposed", for a session with the accountable people

Items parked as "discuss" stay out, except with --discuss.
Answered items stay out, except when an item has a critic blocker or a finding to decide.
For that item, the frontier gives only the critic questions.
A fact verdict does not answer a decision or conflict on an open item or an item with a conflict.
Items with the verdict "skip" come first in their phase, so that the next session asks them again.
For each item it lists what blocks it:
  decision   a person must choose (an open item, a conflict between sources)
  fact       a fact that someone must find (an UNKNOWN); the interviewer looks it up first
  agreement  a proposal that the team must agree
Questions come in rounds of 4 ("round" in each entry), facts first. Read-only.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import phase_label, phase_name, workspace_from_args  # noqa: E402
from pipewright.run import READY, Run, addresses  # noqa: E402


QREF = re.compile(r"\bQ#[\w-]+")
ROUND = 4
ORDER = {"fact": 0, "decision": 1, "agreement": 2}


def frontier(plan: dict, target: dict, reviews: dict | None = None, *, phase: int | None = None, everything: bool = False,
             items: list[str] | None = None, parked_only: bool = False, confirm_only: bool = False) -> dict:
    reviews = (reviews or {}).get("reviews", {})
    parked = {k for k, e in reviews.items() if e.get("verdict") == "discuss"}
    answered = {k for k, e in reviews.items() if e.get("verdict") in ("proposed", "decided", "fact")}
    all_items = plan.get("items", [])
    titems = {t["id"]: t for t in target.get("items") or []}
    critic_to_decide = plan.get("critic_to_decide", [])
    decide_items = {it for f in critic_to_decide for it in f.get("items", [])}
    open_items = [i for i in all_items if i["readiness"] != READY or i["id"] in decide_items]
    if items:
        chosen = [i for i in all_items if i["id"] in items]
        scope = "items " + ", ".join(items)
    elif parked_only:
        chosen = [i for i in open_items if i["id"] in parked]
        scope = "parked items"
    elif confirm_only:
        chosen = [i for i in open_items if reviews.get(i["id"], {}).get("verdict") == "proposed"]
        scope = "answers to confirm"
    else:
        def in_pool(i: dict) -> bool:
            iid = i["id"]
            if iid in parked:
                return False
            if iid not in answered:
                return True
            bl = i.get("blockers") or []
            has_critic = any(b.get("kind") == "critic" for b in bl) or (iid in decide_items)
            if has_critic:
                return True
            r = reviews.get(iid, {})
            if r.get("verdict") == "fact":
                t = titems.get(iid, {})
                st = i.get("target_status") or t.get("status")
                has_conflict = bool(t.get("conflict")) or any(b.get("kind") == "conflict" for b in bl)
                has_decision = any(b.get("kind") in ("decision", "conflict") for b in bl)
                if (st == "open" or has_conflict) and has_decision:
                    return True
            return False

        pool = [i for i in open_items if in_pool(i)]
        if everything:
            chosen, scope = pool, "all phases"
        else:
            if phase is None:
                # the lowest phase that still has an open question: a phase stays in scope until it is done
                phase = min((i["phase"] for i in pool), default=0)
            title = next((p["title"] for p in plan.get("phases", []) if p["phase"] == phase), None)
            chosen, scope = [i for i in pool if i["phase"] == phase], phase_name(phase, title)
    out = []
    for i in chosen:
        t = titems.get(i["id"], {})
        text = " ".join(str(t.get(k) or "") for k in ("question", "conflict"))
        bl = i["blockers"] or [{"kind": "agreement", "text": "no blocker"}]
        facts = [x for x in bl if x["kind"] == "unknown"]
        choose = [x for x in bl if x["kind"] in ("decision", "conflict")]
        critic_kept = [x for x in bl if x["kind"] == "critic"]
        critic_dec = [f for f in critic_to_decide if i["id"] in f.get("items", [])]
        critic_asks = [{"kind": "decision", "blocker": "critic", "text": b["text"], "finding": b.get("finding"),
                        "recommendation": b.get("change") or b.get("recommendation")} for b in critic_kept]
        critic_asks += [{"kind": "decision", "blocker": "critic", "text": f"Keep or drop finding {f['id']}?",
                         "finding": f["id"], "recommendation": f.get("change")} for f in critic_dec]
        rev_v = reviews.get(i["id"], {}).get("verdict")
        if confirm_only:
            asks = facts[:]
            if choose:
                asks.append({"kind": "decision", "blocker": "decision", "text": " ".join(dict.fromkeys(x["text"] for x in choose))})
            asks += critic_asks
            if not (choose or critic_kept or critic_dec):
                asks.extend([x for x in bl if x["kind"] == "agreement"][:1])
        elif rev_v in ("proposed", "decided"):
            asks = critic_asks
        elif rev_v == "fact":
            asks = []
            st = i.get("target_status") or t.get("status")
            has_conflict = bool(t.get("conflict")) or any(b.get("kind") == "conflict" for b in bl)
            if (st == "open" or has_conflict) and choose:
                asks.append({"kind": "decision", "blocker": "decision", "text": " ".join(dict.fromkeys(x["text"] for x in choose))})
            asks += critic_asks
        else:
            asks = facts[:]
            if choose:
                asks.append({"kind": "decision", "blocker": "decision", "text": " ".join(dict.fromkeys(x["text"] for x in choose))})
            asks += critic_asks
            if not (choose or critic_kept or critic_dec):
                asks.extend([x for x in bl if x["kind"] == "agreement"][:1])
        for b in asks:
            kind = {"decision": "decision", "unknown": "fact", "agreement": "agreement"}[b["kind"]]
            entry = {"item": i["id"], "phase": i["phase"], "phase_title": i.get("phase_title"), "kind": kind,
                     "blocker": b.get("blocker", b["kind"]), "text": b["text"], "claim": b.get("claim"),
                     "target": i["target"], "status": i["target_status"], "readiness": i["readiness"], "sources": i["source"],
                     "questions": sorted(set(QREF.findall(text))), "conflict": t.get("conflict"),
                     "scope": f"{len(i['current'])} current objects, {len(i['downstream'])} downstream",
                     "addresses": sorted({f["claim"] for f in addresses(i)}),
                     "review": reviews.get(i["id"])}
            if b.get("finding"):
                entry["finding"] = b["finding"]
            if b.get("recommendation"):
                entry["recommendation"] = b["recommendation"]
            out.append(entry)
    skipped = {k for k, e in reviews.items() if e.get("verdict") == "skip"}
    for x in out:
        x["skipped"] = x["item"] in skipped
    out.sort(key=lambda x: (x["phase"], ORDER[x["kind"]], not x["skipped"], x["item"]))
    asks = [x for x in out if x["kind"] != "fact"]
    for n, x in enumerate(asks):
        x["round"] = n // ROUND + 1
    return {"scope": scope, "parked": sorted(parked), "answered": sorted(answered), "skipped": sorted(skipped & {x["item"] for x in out}), "counts": {k: sum(1 for x in out if x["kind"] == k) for k in ORDER},
            "rounds": (len(asks) + ROUND - 1) // ROUND, "entries": out, "sources": target.get("sources") or {}}


def main(argv: list[str]) -> int:
    flags = {"--all", "--json", "--discuss", "--confirm"}
    ws = workspace_from_args([a for i, a in enumerate(argv) if a not in flags and not (i and argv[i - 1] in ("--phase", "--item"))
                              and a not in ("--phase", "--item")])
    rn = Run(ws)
    plan = rn.plan
    if not plan:
        raise SystemExit("plan.json not found: run PLAN first")
    target = rn.target
    reviews = rn.read("DECISION_REVIEWS.json")
    items = argv[argv.index("--item") + 1].upper().split(",") if "--item" in argv else None
    phase = int(argv[argv.index("--phase") + 1]) if "--phase" in argv else None
    f = frontier(plan, target, reviews, phase=phase, everything="--all" in argv, items=items, parked_only="--discuss" in argv, confirm_only="--confirm" in argv)
    if "--json" in argv:
        print(json.dumps(f, indent=1, default=str))
        return 0
    c = f["counts"]
    print(f"Frontier: {f['scope']}. {c['fact']} facts to find, {c['decision']} decisions, {c['agreement']} proposals to agree, "
          f"in {f['rounds']} rounds of up to {ROUND}. Skipped before: {len(f['skipped'])}. Parked: {len(f['parked'])}. Answered, to confirm or done: {len(f['answered'])}.")
    for x in f["entries"]:
        r = (f"round {x['round']}" if "round" in x else "find first") + (", skipped before" if x["skipped"] else "")
        print(f"\n[{x['kind']}, {r}] {x['item']} (phase {phase_label(x)}, {x['status']}, {x['readiness']}): {x['target']}")
        print(f"  blocker: {x['blocker']}: {x['text']}")
        if x.get("finding"):
            print(f"  finding: {x['finding']}")
        if x.get("recommendation"):
            print(f"  recommendation: {x['recommendation']}")
        if x["conflict"] and x["conflict"] not in x["text"]:
            print(f"  conflict: {x['conflict']}")
        print(f"  sources: {', '.join(x['sources'])}" + (f"; questions: {', '.join(x['questions'])}" if x["questions"] else ""))
        print(f"  scope: {x['scope']}" + (f"; addresses {', '.join(x['addresses'])}" if x["addresses"] else ""))
        if x["review"]:
            print(f"  last review: {x['review']['verdict']} at {x['review']['at']}: {x['review'].get('note') or x['review'].get('answer') or ''}")
    print("\nSources: " + "; ".join(f"{k} = {v['doc']}" for k, v in f["sources"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
