"""What an agent may do with the answer of a frontier item: close it, propose it, or escalate it to a person.

close     a fact that the agent found and cited. The review log records it as a fact.
propose   the debate answer goes to the pull request. The approval of the accountable reviewer decides it.
escalate  a person decides. The agent writes the options and a recommendation only. The item stays blocked.

An agent never decides. The rules are in policy/autonomy.yml, and SCOPE.yml can make them stricter.
"""
from __future__ import annotations

import re

CLOSE, PROPOSE, ESCALATE = "close", "propose", "escalate"


def _words(text: str, words: list[str]) -> list[str]:
    low = text.lower()
    return [w for w in words if re.search(rf"(?<![\w-]){re.escape(w.lower())}(?![\w-])", low)]


def current_objects(entry: dict) -> int:
    m = re.match(r"(\d+) current objects", entry.get("scope") or "")
    return int(m.group(1)) if m else 0


def decider(item: str, area: str | None, scope: dict | None, autonomy: dict) -> dict:
    """The accountable role of an item, and its GitHub reviewers, from "deciders:" in SCOPE.yml.

    deciders:
      - role: data engineering lead
        github: ["@org/data-engineering"]
        areas: [transform, controls]       # optional
        items: [T-TRN-2]                   # optional
    The first entry that names the item wins, then the first that names its area, then an entry with neither."""
    rows = (scope or {}).get("deciders") or []
    pick = (next((d for d in rows if item in (d.get("items") or [])), None)
            or next((d for d in rows if area and area in (d.get("areas") or [])), None)
            or next((d for d in rows if not d.get("items") and not d.get("areas")), None))
    if pick:
        return {"role": pick.get("role") or autonomy.get("default_decider"), "github": list(pick.get("github") or [])}
    return {"role": autonomy.get("default_decider") or "data engineering team", "github": []}


def classify(entry: dict, titem: dict | None, autonomy: dict, scope: dict | None = None) -> dict:
    """The action for one frontier entry. entry is from frontier.py; titem is the item of TARGET.yml."""
    titem = titem or {}
    esc = autonomy.get("escalate") or {}
    area = titem.get("area")
    text = " ".join(str(x or "") for x in (entry.get("target"), entry.get("text"), titem.get("question"), titem.get("conflict")))
    reasons = []
    if entry["item"] in (esc.get("items") or []):
        reasons.append("SCOPE.yml escalates this item")
    if area in (esc.get("areas") or []):
        reasons.append(f"the area {area} is always for a person")
    hard = _words(text, esc.get("words") or [])
    if hard:
        reasons.append("hard to reverse, or a security or cost matter: " + ", ".join(hard))
    n = current_objects(entry)
    if n > int(esc.get("max_current_objects", 10**9)):
        reasons.append(f"it changes {n} current objects")
    owners = _words(text, esc.get("owner_words") or [])
    if owners:
        reasons.append("an owner outside the data engineering team: " + ", ".join(owners))
    who = decider(entry["item"], area, scope, autonomy)
    if entry.get("kind") == "fact":
        if owners and esc.get("person_facts", True):
            return {"action": ESCALATE, "reasons": ["only a person knows this fact: " + ", ".join(owners)], "decider": who, "area": area}
        return {"action": CLOSE, "reasons": ["a fact: the agent finds and cites it"], "decider": who, "area": area}
    if reasons:
        return {"action": ESCALATE, "reasons": reasons, "decider": who, "area": area}
    why = ("a proposal that a source document already makes" if entry.get("kind") == "agreement"
           else "a decision that the debate can answer, if the judge gives a clear verdict")
    return {"action": PROPOSE, "reasons": [why], "decider": who, "area": area}
