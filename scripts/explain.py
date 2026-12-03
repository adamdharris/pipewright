#!/usr/bin/env python3
"""Explain one ID or name from a run: everything the artefacts hold about it, as a card.

usage: explain.py <system> [--workspace <dir>] <query> [--json] [--impact]

<query> is a plan item (T-LOAD-1), a claim (F-..., A-..., U-...), a check (stale-raw-layer),
a target component (tn-raw), a constraint (C-2), a model entity ID (obj:DB.S.T), or a name
(ACTS, LANDING_STAGE). A name with more than one match lists the matches.
--impact  adds what is downstream of the object, from the model.
--json    prints the card as JSON (the topology page uses the same cards).

Read-only. The card states only what the artefacts hold, with the ID of each source.
It does not query a database.
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from functools import cached_property
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import phase_label, workspace_from_args  # noqa: E402
from pipewright.run import Run  # noqa: E402


class CardRun(Run):
    """A run with the lookups that the cards use. The status rules stay in Run."""

    @cached_property
    def comps(self) -> dict[str, dict]:
        return {n["id"]: n for n in self.target_topology.get("nodes", [])}

    @cached_property
    def constraints(self) -> dict[str, dict]:
        return {c["id"]: c for c in self.target.get("constraints") or []}

    @cached_property
    def cov(self) -> dict[str, dict]:
        return {r["id"]: r for r in self.plan.get("coverage", {}).get("rows", [])}

    @cached_property
    def moves(self) -> dict[str, list[str]]:
        return {t["current"]: t["target"] for t in self.target_topology.get("transition", [])}

    def name(self, eid: str) -> str:
        return self.graph.E.get(eid, {}).get("name", eid)

    def evidence_lines(self, ids: list[str], n: int = 5) -> list[str]:
        return [f"{self.evidence[i]['location']}: {self.evidence[i]['excerpt'][:120]}" for i in ids[:n] if i in self.evidence]


def card_item(r: CardRun, i: dict) -> dict:
    comp = [n["name"] for n in r.comps.values() if i["id"] in n["items"]]
    return {"id": i["id"], "kind": "plan item", "title": i["target"],
            "facts": [("Status", i["target_status"]), ("Readiness", i["readiness"]), ("Gap", i["gap"]), ("Phase", phase_label(i)),
                      ("Area", i["area"]), ("Sources", ", ".join(i["source"])), ("Record", i.get("record")), ("Note", i.get("note")),
                      ("Pattern", f"{i['pattern']['name']} ({i['pattern']['status']})" if i.get("pattern") else None),
                      ("Target component", ", ".join(comp) or None),
                      ("Scope", f"{len(i['current'])} current objects listed, {i['contained']} contained, {len(i['downstream'])} downstream"),
                      ("Code to review", ", ".join(f"{v} files in {k}" for k, v in Counter(c["repo"] for c in i["code_to_review"]).most_common()) or None)],
            "lists": [("Blockers", [f"{b['kind']}: {b['text']}" for b in i["blockers"]]),
                      ("Approach: " + i["approach"]["label"], [f"{h['question']} {h['ask']} Yes: {h['because']}. {h['action']}" for h in i["approach"]["answers"]]),
                      ("Current objects", [f"{x['name']} ({x['type']}, {x['status']})" for x in i["current"]]),
                      ("Consumers outside the scope", [f"{c['repo']}: {c['path']}" for c in i["consumers"]]),
                      ("Findings it addresses (stated)", [f"{f['claim']}: {f['statement']}" for f in r.addresses(i)]),
                      ("Findings it touches, not resolves", [f"{f['claim']}: {f['statement']}" for f in r.touches(i)]),
                      ("Assumptions", [f"{a['claim']}: {a['statement']} If wrong: {a.get('if_wrong')}" for a in i["assumptions"]]),
                      ("Unknowns", [f"{u['claim']}: {u['statement']} Resolve by: {u.get('resolve_by')}" for u in i["unknowns"]])],
            "links": [x["id"] for x in i["current"]] + [f["claim"] for f in i["findings"]] + [a["claim"] for a in i["assumptions"]] + [u["claim"] for u in i["unknowns"]]}


def card_claim(r: CardRun, c: dict) -> dict:
    items = [i["id"] for i in r.items.values() if any(x["claim"] == c["id"] for x in i["findings"] + i["assumptions"] + i["unknowns"])]
    return {"id": c["id"], "kind": f"claim ({c['class']})", "title": c["statement"],
            "facts": [("Class", c["class"]), ("Basis", c.get("basis")), ("If wrong", c.get("if_wrong")), ("Resolve by", c.get("resolve_by")),
                      ("Checks", ", ".join(f"{k} ({r.checks.get(k, {}).get('status')})" for k in c.get("checks", [])) or None),
                      ("Evidence records", len(c.get("evidence", []))), ("Plan items", ", ".join(items) or None)],
            "lists": [("Objects", [f"{r.name(x)} ({r.graph.E.get(x, {}).get('type')})" for x in c.get("entities", [])[:25]]),
                      ("Evidence (first 5)", r.evidence_lines(c.get("evidence", [])))],
            "links": list(c.get("entities", [])) + items}


def card_check(r: CardRun, k: str, res: dict) -> dict:
    fid = next((c["id"] for c in r.claims.values() if k in c.get("checks", [])), None)
    by = r.addressed_by(fid) if fid else []
    disp = next((d for d in r.plan.get("findings_dispositioned", []) if d["claim"] == fid), None)
    return {"id": k, "kind": "check", "title": res["title"],
            "facts": [("Question", r.check_questions.get(k)), ("Result", res["status"]), ("Severity", res.get("severity")), ("Check status", res.get("check_status")),
                      ("Detail", res.get("detail")), ("Finding", fid), ("Addressed by", ", ".join(by) or None),
                      ("No action", f"{disp['status']}: {disp['reason']}" if disp else None)],
            "lists": [("Objects", [r.name(x) for x in (res.get("subjects") or [])[:30]])],
            "links": list(res.get("subjects") or []) + by + ([fid] if fid else [])}


def card_component(r: CardRun, n: dict) -> dict:
    flows_in = [r.comps[f["from"]]["name"] for f in r.target_topology.get("flows", []) if f["to"] == n["id"]]
    flows_out = [r.comps[f["to"]]["name"] for f in r.target_topology.get("flows", []) if f["from"] == n["id"]]
    return {"id": n["id"], "kind": "target component", "title": n["name"],
            "facts": [("Label", n.get("label")), ("Layer", n["layer"]), ("Status", n["status"]), ("Open items", ", ".join(n["open_items"]) or None),
                      ("Replaces", f"{len(n['replaces'])} current objects")],
            "lists": [("Plan items", [f"{x}: {r.items[x]['target']} ({r.items[x]['readiness']})" for x in n["items"] if x in r.items]),
                      ("Flows in", flows_in), ("Flows out", flows_out), ("Replaces", [f"{x['name']} ({x['type']})" for x in n["replaces"][:25]])],
            "links": list(n["items"]) + [x["id"] for x in n["replaces"]]}


def card_constraint(r: CardRun, c: dict) -> dict:
    return {"id": c["id"], "kind": "constraint", "title": c["rule"], "facts": [("Source", ", ".join(c.get("source") or []))], "lists": [], "links": []}


def card_entity(r: CardRun, eid: str, impact: bool = False) -> dict:
    e = r.graph.E[eid]
    a = e["attrs"]
    rels = defaultdict(list)
    for x in r.model["relations"]:
        if x["from"] == eid:
            rels[f"{x['type']} (out)"].append(f"{r.name(x['to'])} [{x['confidence']}]")
        elif x["to"] == eid:
            rels[f"{x['type']} (in)"].append(f"{r.name(x['from'])} [{x['confidence']}]")
    claims = [c for c in r.claims.values() if eid in c.get("entities", [])]
    cov = r.cov.get(eid, {})
    lists = [(f"Relation: {k}", v[:20]) for k, v in sorted(rels.items())]
    lists += [("Claims", [f"{c['id']} ({c['class']}{', fired' if r.fired(c) else ''}): {c['statement']}" for c in claims]),
              ("Evidence (first 5)", r.evidence_lines(e.get("evidence", [])))]
    if impact:
        down = r.graph.downstream({eid})
        kinds = Counter(r.graph.E[x]["type"] for x in down)
        lists.append((f"Downstream ({len(down)}: " + ", ".join(f"{v} {k}" for k, v in kinds.most_common()) + ")",
                      [f"{r.name(x)} ({r.graph.E[x]['type']}, weakest link {c})" for x, c in sorted(down.items(), key=lambda kv: r.graph.E[kv[0]]["type"])][:60]))
    return {"id": eid, "kind": e["type"], "title": e["name"],
            "facts": [("Status", e["status"]), ("Full name", a.get("fq")), ("Layer", (e.get("layer") or {}).get("value")),
                      ("Layer basis", (e.get("layer") or {}).get("basis")), ("In the pipeline lineage", e["in_pipeline"]),
                      ("Operation kind", a.get("op_kind")), ("Load mode", a.get("mode")), ("Rows", a.get("row_count")),
                      ("Reads in 90 days", a.get("reads_90d")), ("Created", a.get("created")), ("Repository", a.get("repo")), ("Path", a.get("path")),
                      ("Plan items", f"{', '.join(cov.get('items', []))} ({cov.get('status')})" if cov else None),
                      ("Moves to", ", ".join(r.comps[t]["name"] for t in r.moves.get(eid, []) if t in r.comps) or None)],
            "lists": lists, "links": [c["id"] for c in claims] + cov.get("items", [])}


def resolve(r: CardRun, q: str) -> list[tuple[str, str]]:
    """The matches for a query: (kind, id). An exact ID wins; else names that contain the query."""
    for kind, table in (("item", r.items), ("claim", r.claims), ("check", r.checks), ("component", r.comps), ("constraint", r.constraints)):
        if q in table:
            return [(kind, q)]
        up = {k.upper(): k for k in table}
        if q.upper() in up:
            return [(kind, up[q.upper()])]
    if q in r.graph.E:
        return [("entity", q)]
    ql = q.lower()
    hits = [e for e in r.model["entities"] if ql == e["name"].lower() or ql == str(e["attrs"].get("fq") or "").lower()]
    if not hits:
        hits = [e for e in r.model["entities"] if ql in (e["name"] + " " + str(e["attrs"].get("fq") or "") + " " + e["id"]).lower()]
    hits.sort(key=lambda e: (not e["in_pipeline"], e["type"] == "code_file", e["name"]))
    return [("entity", e["id"]) for e in hits]


def card(r: CardRun, kind: str, i: str, impact: bool = False) -> dict:
    if kind == "item":
        return card_item(r, r.items[i])
    if kind == "claim":
        return card_claim(r, r.claims[i])
    if kind == "check":
        return card_check(r, i, r.checks[i])
    if kind == "component":
        return card_component(r, r.comps[i])
    if kind == "constraint":
        return card_constraint(r, r.constraints[i])
    return card_entity(r, i, impact)


def clean(c: dict) -> dict:
    """Drop empty facts and lists, so that a card shows only what is known."""
    return {**c, "facts": [(k, v) for k, v in c["facts"] if v not in (None, "", [])], "lists": [(k, v) for k, v in c["lists"] if v]}


def page_cards(r: CardRun) -> dict[str, dict]:
    """Cards for the topology page: plan items, claims, checks, target components and constraints."""
    out = {}
    for kind, table in (("item", r.items), ("claim", r.claims), ("check", r.checks), ("component", r.comps), ("constraint", r.constraints)):
        for i in table:
            out[i] = clean(card(r, kind, i))
    return out


def markdown(c: dict) -> str:
    lines = [f"## {c['id']} ({c['kind']})", "", c["title"], ""]
    lines += [f"- **{k}:** {v}" for k, v in c["facts"]]
    for k, v in c["lists"]:
        lines += ["", f"**{k}**", ""] + [f"- {x}" for x in v]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    flags = {a for a in argv if a in ("--json", "--impact")}
    rest = [a for a in argv if a not in flags]
    ws = workspace_from_args(rest)
    pos = [a for i, a in enumerate(rest) if not a.startswith("--") and (i == 0 or rest[i - 1] != "--workspace")]
    if len(pos) < 2:
        raise SystemExit(__doc__)
    q = " ".join(pos[1:])
    r = CardRun(ws)
    hits = resolve(r, q)
    if not hits:
        print(f"Nothing in the artefacts of {ws.system} matches '{q}'.")
        return 1
    if len(hits) > 1:
        print(f"{len(hits)} matches for '{q}'. Ask again with one of these IDs:")
        for kind, i in hits[:30]:
            e = r.graph.E[i]
            print(f"- {i}  ({e['type']}{', in the lineage' if e['in_pipeline'] else ''})")
        return 0
    c = clean(card(r, *hits[0], impact="--impact" in flags))
    print(json.dumps(c, indent=1, default=str) if "--json" in flags else markdown(c))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
