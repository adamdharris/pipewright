#!/usr/bin/env python3
"""PLAN: compare the current-state model with the target, and write the work items.

usage: build_plan.py <system> [--workspace <dir>]

Reads   model.json, claims.json, claims.validation.json, checks.json, run.json,
        the target file named in SCOPE.yml (default TARGET.yml), and plan/phases.yml in the plugin
Writes  plan.json              one work item for each target item, the phases, the decisions,
                               the open questions (one card for each, pipewright/questions.py),
                               the findings that no item addresses, and the coverage of the current state
        plan.validation.json   the result of the validation; exit 1 if not valid

PLAN reads no evidence file. Each link states its basis:
  listed     the target item names the entity in "current"
  contained  an entity that the item names contains this entity
  code       a code file that the item names implements this operation or defines this object
  stated     the target item names the check in "addresses"
  entity     the claim is about an entity in the scope of the item
A finding is "addressed" only by a stated link. An entity link means that the item
touches the objects of the finding, not that it resolves the finding.
PLAN invents no work. The work of an item is the difference between its "current"
entities and its "target" text. A person or a later step writes the method.
"""
from __future__ import annotations

import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import packs  # noqa: E402
from pipewright.core import PLUGIN_ROOT, load_yaml_checked, sha16, workspace_from_args  # noqa: E402
from pipewright import critic_findings as cf  # noqa: E402
from pipewright import questions as qs  # noqa: E402
from pipewright.run import Run, BLOCKED, NEEDS_AGREEMENT, READINESS, READY, input_hashes, fired as fired_rule  # noqa: E402

STATUSES = {"proposed", "decided", "open"}
from pipewright.graph import Graph  # noqa: E402


def claim_entities(c: dict, g: Graph) -> set[str]:
    ents = set(c.get("entities", []))
    for rid in c.get("relations", []):
        r = g.R.get(rid)
        if r:
            ents |= {r["from"], r["to"]}
    return ents


def brief(g: Graph, eid: str, **extra) -> dict:
    e = g.E[eid]
    return {"id": eid, "type": e["type"], "name": e["name"], "status": e["status"],
            "layer": (e.get("layer") or {}).get("value"), **extra}


def validate_target(target: dict, g: Graph, check_ids: set[str], area_phase: dict[str, int],
                    critic_ids: set[str] | None = None) -> list[str]:
    errs = []
    sources = target.get("sources") or {}
    seen = set()
    critic_valid = critic_ids or set()
    for t in target.get("items") or []:
        tid = t.get("id", "?")
        if tid in seen:
            errs.append(f"{tid}: duplicate id")
        seen.add(tid)
        for f in ("id", "area", "target", "status", "source"):
            if not t.get(f):
                errs.append(f"{tid}: '{f}' is required")
        if t.get("status") not in STATUSES:
            errs.append(f"{tid}: status '{t.get('status')}' is not one of {sorted(STATUSES)}")
        for s in t.get("source") or []:
            if s.split("#", 1)[0] not in sources:
                errs.append(f"{tid}: source {s} names no entry in 'sources'")
        for c in t.get("current") or []:
            if c not in g.E:
                errs.append(f"{tid}: current entity {c} is not in model.json")
        for c in t.get("addresses") or []:
            if c not in check_ids:
                errs.append(f"{tid}: addresses check {c}, which is not in checks.json")
        for c in t.get("critic") or []:
            if c not in critic_valid:
                errs.append(f"{tid}: critic {c} is not in CRITIC.json")
        if t.get("status") == "open" and not (t.get("question") or t.get("conflict")):
            errs.append(f"{tid}: an open item needs a 'question' or a 'conflict'")
        cb = t.get("confirm_by", "-")
        if "confirm_by" in t and not (cb and isinstance(cb, (str, list)) and all(isinstance(x, str) and x.strip() for x in ([cb] if isinstance(cb, str) else cb))):
            errs.append(f"{tid}: 'confirm_by' must name the role (or a list of the roles) that confirms the item")
        if "options" in t:
            errs += [f"{tid}: {e}" for e in qs.options_errors(t["options"])]
        if t.get("status") == "decided" and not t.get("record"):
            errs.append(f"{tid}: a decided item needs a 'record' that says where the decision is recorded")
        if t.get("conflict") and t.get("status") == "decided":
            errs.append(f"{tid}: a decided item cannot have an open conflict")
        if "phase" not in t and t.get("area") not in area_phase:
            errs.append(f"{tid}: area '{t.get('area')}' has no phase in plan/phases.yml, and the item sets no 'phase'")
    for c in target.get("constraints") or []:
        for f in ("id", "rule", "source"):
            if not c.get(f):
                errs.append(f"constraint {c.get('id', '?')}: '{f}' is required")
    for d in target.get("dispositions") or []:
        if d.get("check") not in check_ids:
            errs.append(f"disposition: check {d.get('check')} is not in checks.json")
        if d.get("disposition") != "no_action" or not d.get("reason") or d.get("status") not in STATUSES:
            errs.append(f"disposition {d.get('check')}: needs disposition 'no_action', a 'reason' and a 'status'")
    for t in target.get("items") or []:
        pt = t.get("pattern")
        if pt and (not pt.get("name") or pt.get("status") not in ("established", "first_use")):
            errs.append(f"{t.get('id')}: a pattern needs a 'name' and status 'established' or 'first_use'")
    return errs


def approach_for(t: dict, scope: dict[str, str], down: dict[str, str], blockers: list[dict], code: list[str],
                 consumers: list[str], g: Graph, cfg: dict) -> dict:
    """Apply the decision tree in plan/approach.yml. Each answer cites the facts that gave it."""
    infra, logic, load = set(cfg["infrastructure_types"]), set(cfg["logic_op_kinds"]), set(cfg["load_op_kinds"])
    listed = [x for x, b in scope.items() if b == "listed"]

    def kinds(ids):
        return {g.E[x]["attrs"].get("op_kind") for x in ids if g.E[x]["type"] == "operation"}

    repos = sorted({g.E[x]["attrs"].get("repo") for x in code + consumers if g.E[x]["attrs"].get("repo")})
    hard = sorted({b["kind"] for b in blockers if b["kind"] in ("decision", "conflict", "unknown")})
    logic_hit = sorted(kinds(list(scope)) & logic)

    def is_infra(x):
        e = g.E[x]
        if e["type"] == "repository":   # infrastructure only if it holds infrastructure resources or deployment targets
            return any(g.E[c]["type"] in infra - {"repository"} for c in g.contains.get(x, []))
        return e["type"] in infra

    only_infra = bool(listed) and all(is_infra(x) for x in listed)
    served = sorted({g.E[x]["name"] for x in listed if (g.E[x].get("layer") or {}).get("value") in ("serve", "consume")})
    facts = {
        "Q2": (bool(hard), "blocked by: " + ", ".join(hard)),
        "Q3": (len(repos) >= 2, f"code and consumers in {len(repos)} repositories: {', '.join(repos)}"),
        "Q1": (bool(listed) and bool(down or consumers or served),
               f"changes {len(listed)} current objects with {len(down)} downstream objects and {len(consumers)} consumers"
               + (f"; serves {', '.join(served)}" if served else "")),
        "Q4": (bool(logic_hit), "operations of kind " + ", ".join(logic_hit)),
        "Q5": (bool(t.get("pattern")), f"{(t.get('pattern') or {}).get('name')} ({(t.get('pattern') or {}).get('status')})"),
        "Q6": (only_infra, "lists only infrastructure: " + ", ".join(sorted({g.E[x]["type"] for x in listed}))),
        "Q7": (bool(kinds(list(scope)) & load), "the scope has load operations"),
    }
    q = {x["id"]: x for x in cfg["questions"]}
    hits = [{"question": k, "ask": q[k]["ask"], "approach": q[k]["approach"], "action": q[k]["action"], "because": facts[k][1]}
            for k in cfg["sequence"] if facts[k][0]]
    if not hits:
        label = "none indicated"
    elif len(hits) == 1:
        label = hits[0]["approach"]
    else:
        label = "hybrid: " + " then ".join(h["approach"] for h in hits)
    return {"label": label, "answers": hits}


def plan(model: dict, claims: list[dict], checks: dict, target: dict, phases: dict,
         approach: dict | None = None, critic: dict | None = None) -> tuple[dict, list[str]]:
    g = Graph(model)
    if approach is None:
        approach = packs.load("plan/approach.yml")
    results = {r["check"]: r for r in checks["results"]}
    area_phase = {a: w["phase"] for w in phases["phases"] for a in w["areas"]}
    phase_title = {w["phase"]: w["title"] for w in phases["phases"]}   # a phase number is always shown with its title
    critic_findings = (critic.get("findings") or []) if critic else []
    critic_ids = {f["id"] for f in critic_findings if "id" in f}
    errs = validate_target(target, g, set(results), area_phase, critic_ids)

    def fired(c: dict) -> bool:
        return fired_rule(c, results)

    items, addressed, touched = [], set(), defaultdict(set)
    affected_by: dict[str, set[str]] = defaultdict(set)
    scope_of: dict[str, dict[str, str]] = {}
    for t in target.get("items") or []:
        scope = g.scope(t.get("current") or [])
        scope_of[t["id"]] = scope
        down = g.downstream(set(scope))
        for d in down:
            affected_by[d].add(t["id"])
        ops = [x for x in list(scope) + list(down) if g.E[x]["type"] == "operation"]
        code = sorted({f for o in ops for f in g.implementers.get(o, [])})
        consumers = sorted(d for d in down if g.E[d]["type"] == "code_file" and g.E[d]["attrs"].get("outside_scope"))
        links = {"FINDING": [], "ASSUMPTION": [], "UNKNOWN": []}
        for c in claims:
            via = []
            if claim_entities(c, g) & set(scope):
                via.append("entity")
            if set(c.get("checks", [])) & set(t.get("addresses") or []):
                via.append("stated")
            if not via:
                continue
            rec = {"claim": c["id"], "basis": via, "statement": c["statement"]}
            if c["class"] == "FINDING":
                rec["check_result"] = "fired" if fired(c) else "pass"
                if fired(c):
                    touched[c["id"]].add(t["id"])
                    if "stated" in via:
                        addressed.add(c["id"])
            if c["class"] == "ASSUMPTION":
                rec["if_wrong"] = c.get("if_wrong")
            if c["class"] == "UNKNOWN":
                rec["resolve_by"] = c.get("resolve_by")
            links[c["class"]].append(rec)
        blockers = []
        if t.get("status") == "open":
            blockers.append({"kind": "decision", "text": t.get("question") or t.get("conflict")})
        if t.get("conflict"):
            blockers.append({"kind": "conflict", "text": t["conflict"]})
        for u in links["UNKNOWN"]:
            blockers.append({"kind": "unknown", "claim": u["claim"], "text": u["statement"]})
        if t.get("status") == "proposed":
            blockers.append({"kind": "agreement", "text": "proposed in a source document; the team has not agreed it"
                             + (f". Related question: {t['question']}" if t.get("question") else "")})
        blockers += cf.blockers(critic_findings, t)
        hard = [b for b in blockers if b["kind"] in ("decision", "conflict", "unknown") or cf.is_hard(b)]
        readiness = BLOCKED if hard else (NEEDS_AGREEMENT if blockers else READY)
        gap = "decide" if t.get("status") == "open" or t.get("conflict") else ("change" if t.get("current") else "create")
        how = approach_for(t, scope, down, blockers, code, consumers, g, approach)
        ph = t.get("phase", area_phase.get(t["area"]))
        items.append({
            "id": t["id"], "area": t["area"], "phase": ph, "phase_title": phase_title.get(ph),
            "target": t["target"], "target_status": t["status"], "source": t.get("source", []),
            "record": t.get("record"), "question": t.get("question"), "confirm_by": t.get("confirm_by"), "options": t.get("options"), "note": t.get("note"), "pattern": t.get("pattern"), "gap": gap, "readiness": readiness,
            "blockers": blockers, "approach": how,
            "current": [brief(g, x, basis=b) for x, b in scope.items() if b == "listed"],
            "contained": len([1 for b in scope.values() if b in ("contained", "code")]),
            "downstream": [brief(g, x, confidence=c) for x, c in sorted(down.items())
                           if g.E[x]["type"] in ("table", "view", "procedure", "external_system", "declared_object", "operation")],
            "code_to_review": [{"id": f, "repo": g.E[f]["attrs"].get("repo"), "path": g.E[f]["attrs"].get("path")} for f in code],
            "consumers": [{"id": f, "repo": g.E[f]["attrs"].get("repo"), "path": g.E[f]["attrs"].get("path")} for f in consumers],
            "findings": links["FINDING"], "assumptions": links["ASSUMPTION"], "unknowns": links["UNKNOWN"],
        })

    # coverage of the current state by the target
    rows, counts = [], defaultdict(int)
    for e in model["entities"]:
        if not e["in_pipeline"]:
            continue
        listed = sorted(i for i, s in scope_of.items() if s.get(e["id"]) == "listed")
        contained = sorted(i for i, s in scope_of.items() if s.get(e["id"]) in ("contained", "code"))
        status = "listed" if listed else "contained" if contained else "affected" if affected_by.get(e["id"]) else "untargeted"
        counts[status] += 1
        rows.append({"id": e["id"], "type": e["type"], "name": e["name"], "status": status,
                     "items": listed or contained or sorted(affected_by.get(e["id"], []))})

    disp = {d.get("check"): d for d in target.get("dispositions") or []}
    dispositioned, unaddressed = [], []
    for c in claims:
        if c["class"] != "FINDING" or not fired(c) or c["id"] in addressed:
            continue
        rec = {"claim": c["id"], "statement": c["statement"], "checks": c.get("checks", []),
               "touched_by": sorted(touched.get(c["id"], []))}
        d = next((disp[k] for k in c.get("checks", []) if k in disp), None)
        if d:
            dispositioned.append({**rec, "disposition": d["disposition"], "status": d["status"], "reason": " ".join(d["reason"].split())})
        else:
            unaddressed.append(rec)
    phase_list = []
    for w in phases["phases"]:
        its = [i["id"] for i in items if i["phase"] == w["phase"]]
        phase_list.append({"phase": w["phase"], "title": w["title"], "basis": w["basis"], "items": its,
                          "decisions_first": [i["id"] for i in items if i["phase"] == w["phase"] and i["readiness"] == BLOCKED]})
    to_decide = cf.to_decide(critic_findings)
    cards = qs.questions(items, claims)
    out = {
        "system": model["system"], "view": "plan",
        "items": items, "phases": phase_list,
        "decisions": [{"item": i["id"], "phase": i["phase"], "phase_title": i["phase_title"], "kind": b["kind"], "text": b["text"], "claim": b.get("claim"),
                       **({"finding": b["finding"], "severity": b["severity"]} if b["kind"] == "critic" else {})}
                      for i in items for b in i["blockers"] if b["kind"] in ("decision", "conflict", "unknown", "critic")],
        "questions": cards,
        "critic_to_decide": to_decide,
        "findings_unaddressed": unaddressed, "findings_dispositioned": dispositioned,
        "approach": {"status": approach.get("status"), "observed_in": approach.get("observed_in"),
                     "by_label": dict(sorted(Counter(i["approach"]["label"] for i in items).items())),
                     "by_area": by_area(items, approach)},
        "coverage": {"summary": {"in_pipeline": len(rows), **{k: counts[k] for k in ("listed", "contained", "affected", "untargeted")}},
                     "rows": rows},
        "constraints": target.get("constraints") or [], "out_of_scope": target.get("out_of_scope") or [],
        "counts": {"items": len(items),
                   "by_gap": {k: sum(1 for i in items if i["gap"] == k) for k in ("create", "change", "decide")},
                   "by_readiness": {k: sum(1 for i in items if i["readiness"] == k) for k in READINESS},
                   "findings_fired": sum(1 for c in claims if c["class"] == "FINDING" and fired(c)),
                   "findings_addressed": len(addressed), "findings_dispositioned": len(dispositioned),
                   "findings_unaddressed": len(unaddressed), "questions": qs.counts(cards)},
    }
    return out, errs


def by_area(items: list[dict], cfg: dict) -> dict:
    """The approaches of all items in an area, in the order of the decision tree."""
    order = {q["approach"]: i for i, q in enumerate(sorted(cfg["questions"], key=lambda q: cfg["sequence"].index(q["id"])))}
    out = {}
    for area in dict.fromkeys(i["area"] for i in items):
        its = [i for i in items if i["area"] == area]
        found = Counter(h["approach"] for i in its for h in i["approach"]["answers"])
        out[area] = {"items": len(its), "phase": its[0]["phase"], "phase_title": its[0]["phase_title"],
                     "approaches": [{"approach": k, "items": found[k]} for k in sorted(found, key=order.get)],
                     "none_indicated": sum(1 for i in its if not i["approach"]["answers"])}
    return out


def git_head(path: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:
        return ""


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    scope = ws.scope()
    rn = Run(ws)
    rn.require("model.json")
    model = rn.read("model.json")
    claims = rn.read("claims.json").get("claims", [])
    cval = rn.claims_validation
    checks = rn.read("checks.json")
    tfile = ws.target_file(scope)
    if not tfile.exists():
        raise SystemExit(f"{tfile.name} not found: write the target first")
    ttext = tfile.read_bytes()
    target, dup_errs = load_yaml_checked(ttext.decode("utf-8"), tfile.name)
    target = target or {}
    phases = packs.load("plan/phases.yml", scope, ws.root)
    critic = rn.read("CRITIC.json") or None
    out, errs = plan(model, claims, checks, target, phases, approach=packs.load("plan/approach.yml", scope, ws.root), critic=critic)
    errs = dup_errs + errs
    if not cval.get("valid"):
        errs.insert(0, "the ASSESS claims are not valid: fix ASSESS before PLAN")
    run = rn.run_record
    out["inputs"] = {"target_file": tfile.name, "target_sha256": sha16(ttext),
                     "target_status": target.get("status"), "target_as_of": str(target.get("as_of")),
                     "assess_finished_at": run.get("finished_at"), "assess_plugin_git": (run.get("tools") or {}).get("plugin_git"),
                     "plan_plugin_git": git_head(PLUGIN_ROOT) or "not a git repository", "phases_status": phases.get("status"),
                     "sources": target.get("sources") or {}, "files": input_hashes(ws, "plan")}
    rn.write("plan.json", out)
    rn.write("plan.validation.json", {"valid": not errs, "errors": errs})
    c = out["counts"]
    print(f"{c['items']} items; gap {c['by_gap']}; readiness {c['by_readiness']}; findings {c['findings_addressed']}/{c['findings_fired']} "
          f"addressed, {c['findings_dispositioned']} no action, {c['findings_unaddressed']} open; coverage {out['coverage']['summary']}")
    for e in errs:
        print("  ERROR", e)
    return 0 if not errs else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
