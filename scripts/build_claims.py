#!/usr/bin/env python3
"""ASSESS: make claims from checks, coverage and the model, then validate them.

usage: build_claims.py <system> [--workspace <dir>]

Reads   model.json, coverage.json, checks.json, evidence/*.jsonl, claims.manual.yml (optional)
Writes  claims.json              FINDING, ASSUMPTION and UNKNOWN records
        claims.validation.json   the result of the structural validation

Where claims come from
  FINDING     a check that fired. It cites the check, its subjects and its evidence.
  UNKNOWN     the coverage ledger (unresolved), lookups that found nothing, query errors,
              missing repositories, and places where the evidence stops (a landing location
              that nothing is seen to write).
  ASSUMPTION  relations that rest on a name match only ("inferred"), grouped by method.
  manual      claims.manual.yml, written by an analyst. They follow the same rules.

The script never turns an assumption or an unknown into a finding. The validator fails
if a finding rests only on inferred relations, or cites evidence or entities that do not exist.
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import read_evidence, workspace_from_args  # noqa: E402
from pipewright.run import Run  # noqa: E402

import yaml  # noqa: E402

CLASSES = ("FINDING", "ASSUMPTION", "UNKNOWN")


def claim(cid, cls, statement, *, evidence=(), entities=(), checks=(), relations=(), basis=None, if_wrong=None, resolve_by=None, origin="generated"):
    c = {"id": cid, "class": cls, "statement": statement, "evidence": sorted(set(evidence)), "entities": sorted(set(entities)),
         "checks": list(checks), "relations": sorted(set(relations)), "origin": origin}
    if basis:
        c["basis"] = basis
    if if_wrong:
        c["if_wrong"] = if_wrong
    if resolve_by:
        c["resolve_by"] = resolve_by
    return c


def generate(model: dict, coverage: dict, checks: dict, evidence: list[dict]) -> list[dict]:
    E = {e["id"]: e for e in model["entities"]}
    out = []
    # FINDINGs: one for each check that fired
    for r in checks["results"]:
        if r["status"] != "fired":
            continue
        out.append(claim(f"F-{r['check']}", "FINDING", f"{r['title']}: {r['detail']}.", evidence=r["evidence"],
                         entities=[s for s in r["subjects"] if s in E], checks=[r["check"]]))
    # FINDINGs from checks that passed, where the pass itself establishes a fact
    for r in checks["results"]:
        if r["status"] == "pass" and r["check"] in ("column-parity", "external-structure-vs-raw") and r.get("subjects"):
            out.append(claim(f"F-{r['check']}-match", "FINDING", f"{r['title']}: {r['detail']}.", evidence=r["evidence"],
                             entities=[s for s in r["subjects"] if s in E], checks=[r["check"]]))
    # UNKNOWNs from checks that did not run: the role could not read a source. "Not visible" is not "none found".
    for r in checks["results"]:
        if r["status"] == "not_applicable" and r.get("unreadable"):
            out.append(claim(f"U-{r['check']}-not-readable", "UNKNOWN", f"{r['title']}: not known, because {r['detail']}.",
                             evidence=r["evidence"], checks=[r["check"]],
                             resolve_by="Run ASSESS with a role that can read these sources, for example ACCOUNT_VIEWER_ROLE."))
    # UNKNOWNs from the coverage ledger
    groups = defaultdict(list)
    for row in coverage["rows"]:
        if row["status"] == "unresolved":
            groups[row["reason"]].append(row)
    for i, (reason, rows) in enumerate(sorted(groups.items()), 1):
        out.append(claim(f"U-unresolved-{i}", "UNKNOWN", f"A reference could not be resolved ({len(rows)} records): {reason}.",
                         evidence=[x["evidence"] for x in rows], resolve_by="Find the object in another database or account, or confirm that the code is obsolete."))
    ev = {e["id"]: e for e in evidence}
    for e in evidence:
        if e["kind"] == "no_reference_found":
            oid = f"obj:{e['subject'].upper()}"
            hist = [r for r in model["relations"] if r["type"] == "writes" and r["to"] == oid
                    and E.get(r["from"], {}).get("attrs", {}).get("op_kind") == "database_write"]
            if hist:
                ops = [E[r["from"]] for r in hist]
                said = "; ".join(f"{o['attrs']['queries']} statements ({', '.join(o['attrs']['query_types'])}) under role {o['attrs']['role']}, "
                                 f"{str(o['attrs']['first_write'])[:10]} to {str(o['attrs']['last_write'])[:10]}" for o in ops)
                text = (f"No code in the scoped repositories or the search roots makes {e['subject']}. "
                        f"The query history shows its writer: {said}. The code that ran these statements is not in version control.")
                ids = [e["id"]] + [x for r in hist for x in r["evidence"]]
                if all(r["confidence"] == "observed" for r in hist):
                    out.append(claim(f"F-writer-{e['subject'].lower()}", "FINDING", text, evidence=ids,
                                     entities=[oid] + [o["id"] for o in ops], relations=[r["id"] for r in hist]))
                else:
                    out.append(claim(f"A-writer-{e['subject'].lower()}", "ASSUMPTION", text, evidence=ids,
                                     entities=[oid] + [o["id"] for o in ops], relations=[r["id"] for r in hist],
                                     basis="The object name is in the text of the write statements. The access history does not name it.",
                                     if_wrong="The statements write another object with the same name, and the producer is still unknown."))
                continue
            out.append(claim(f"U-producer-{e['subject'].lower()}", "UNKNOWN",
                             f"No code in the scoped repositories or the search roots makes {e['subject']}.",
                             evidence=[e["id"]] + (E[oid]["evidence"] if oid in E else []), entities=[oid] if oid in E else [],
                             resolve_by="Ask the object owner, or read the query history for the statements that write it."))
        elif e["kind"] == "db_query_error":
            out.append(claim(f"U-query-{e['id']}", "UNKNOWN", f"Discovery could not read {e['subject']}: {e['excerpt']}.", evidence=[e["id"]],
                             resolve_by="Run discovery with a role that can read this metadata."))
        elif e["kind"] == "repo_missing":
            out.append(claim(f"U-repo-{e['subject']}", "UNKNOWN", f"The repository {e['subject']} is in the scope, but no local copy exists.",
                             evidence=[e["id"]], entities=[f"repo:{e['subject']}"], resolve_by="Clone the repository and run discovery again."))
    # UNKNOWN: where the evidence stops upstream. The stage listing gives the dates of the files, not the writer.
    writes_to = {r["to"] for r in model["relations"] if r["type"] == "writes"}
    ents = {x["id"]: x for x in model["entities"]}
    stages_of = defaultdict(list)
    for r in model["relations"]:
        if r["type"] == "points_to" and (ents.get(r["from"], {}).get("attrs") or {}).get("landing"):
            stages_of[r["to"]].append(ents[r["from"]])
    for e in model["entities"]:
        if e["type"] == "external_location" and e["in_pipeline"] and e["id"] not in writes_to:
            text, ask = f"Nothing in the evidence writes the files in {e['name']}. The export and upload process is not visible.", ""
            listed = sorted(stages_of.get(e["id"], []), key=lambda s: -(s["attrs"]["landing"].get("files") or 0))
            if listed:
                land = listed[0]["attrs"]["landing"]
                days = f" on {land['days_with_files']} days" if land.get("days_with_files") else ""
                text += (f" The stage {listed[0]['name']} lists {land.get('files')} files{days}, from {day(land.get('oldest'))}"
                         f" to {day(land.get('newest'))} (UTC).")
                # a folder is unread only if no stage on this location can read it
                marks = defaultdict(set)
                for s in listed:
                    for f in s["attrs"]["landing"].get("folders") or []:
                        marks[f["folder"]].add(f.get("read_by_code"))
                unread = sorted(k for k, v in marks.items() if v == {"no"})
                if unread:
                    text += f" No code in the evidence can read the folders {', '.join(unread)}."
                ask = f" Ask also why no file arrived after {day(land.get('newest'))}."
            out.append(claim(f"U-upstream-{len(out)}", "UNKNOWN", text, evidence=e["evidence"] + [ev for s in listed for ev in s["evidence"]],
                             entities=[e["id"]] + [s["id"] for s in listed],
                             resolve_by="Ask the people who export the source data how files reach this location." + ask))
    for e in model["entities"]:
        if e["type"] == "external_structure":
            pass  # described by the external-structure-vs-raw check; its system is an ASSUMPTION below
    ext = [e for e in model["entities"] if e["type"] == "external_structure"]
    if ext:
        defs = [r for r in model["relations"] if r["type"] == "defines" and r["to"] in {x["id"] for x in ext}]
        files = sorted({E[r["from"]]["attrs"].get("path") for r in defs})
        out.append(claim("A-external-structures-are-source", "ASSUMPTION",
                         f"The {len(ext)} structures in schema(s) {sorted({x['attrs'].get('schema') for x in ext})} describe the source system of the raw layer.",
                         evidence=[x for r in defs for x in r["evidence"]], entities=[x["id"] for x in ext], relations=[r["id"] for r in defs],
                         basis=f"They are defined in {files}; no scanned database has their schema; their columns match the raw tables of the same name.",
                         if_wrong="The source of the raw layer is not established, and the source-to-raw mapping does not apply."))
    # ASSUMPTIONs: inferred relations, grouped by the code location and method
    implemented_by = {r["to"]: r["from"] for r in model["relations"] if r["type"] == "implements"}
    inferred = defaultdict(list)
    for r in model["relations"]:
        if r["confidence"] == "inferred":
            src = E.get(implemented_by.get(r["from"], r["from"]), {})
            repo = src.get("attrs", {}).get("repo") or src.get("type")
            inferred[(repo, r["resolution"][0].split(";")[-1].strip())].append(r)
    for i, ((repo, method), rs) in enumerate(sorted(inferred.items(), key=lambda x: str(x[0])), 1):
        targets = sorted({E[r["to"]]["name"] for r in rs if r["to"] in E})
        out.append(claim(f"A-inferred-{i}", "ASSUMPTION",
                         f"{len(rs)} relations from {repo} resolve names by {method}, for example {', '.join(targets[:4])}.",
                         evidence=[x for r in rs for x in r["evidence"]], relations=[r["id"] for r in rs],
                         basis="The code gives no database (or no schema). Exactly one object in the scanned databases has the name.",
                         if_wrong="The code can refer to an object in another database or environment, and these relations would point to the wrong object."))
    return out


def day(v) -> str:
    """'2026-08-03T03:11:05+00:00' -> '3 Aug 2026'. Other text stays as it is."""
    import datetime as dt
    try:
        return dt.datetime.fromisoformat(str(v)).strftime("%d %b %Y").lstrip("0")
    except ValueError:
        return str(v)


def validate(claims: list[dict], model: dict, evidence_ids: set[str], checks: dict) -> dict:
    E = {e["id"] for e in model["entities"]}
    R = {r["id"]: r for r in model["relations"]}
    fired = {r["check"] for r in checks["results"] if r["status"] in ("fired", "pass")}
    unread = {r["check"] for r in checks["results"] if r["status"] == "not_applicable" and r.get("unreadable")}
    errors, warnings, seen = [], [], set()
    for c in claims:
        cid = c.get("id")
        if cid in seen:
            errors.append(f"{cid}: duplicate id")
        seen.add(cid)
        if c.get("class") not in CLASSES:
            errors.append(f"{cid}: class must be one of {CLASSES}")
        if not (c.get("statement") or "").strip():
            errors.append(f"{cid}: empty statement")
        for x in c.get("evidence", []):
            if x not in evidence_ids:
                errors.append(f"{cid}: evidence {x} does not exist")
        for x in c.get("entities", []):
            if x not in E:
                errors.append(f"{cid}: entity {x} does not exist")
        for x in c.get("relations", []):
            if x not in R:
                errors.append(f"{cid}: relation {x} does not exist")
        for x in c.get("checks", []):
            if x not in fired and not (c.get("class") == "UNKNOWN" and x in unread):
                errors.append(f"{cid}: check {x} has no result")
        if c.get("class") == "FINDING":
            if not c.get("evidence"):
                errors.append(f"{cid}: a FINDING must cite evidence")
            if not (c.get("entities") or c.get("checks")):
                errors.append(f"{cid}: a FINDING must cite model entities or a check")
            rels = [R[x] for x in c.get("relations", []) if x in R]
            if rels and all(r["confidence"] == "inferred" for r in rels):
                errors.append(f"{cid}: a FINDING rests only on inferred relations; it must be an ASSUMPTION")
        if c.get("class") == "ASSUMPTION" and not (c.get("basis") and c.get("if_wrong")):
            errors.append(f"{cid}: an ASSUMPTION must state its basis and what changes if it is wrong")
        if c.get("class") == "UNKNOWN" and not c.get("resolve_by"):
            errors.append(f"{cid}: an UNKNOWN must say how to resolve it")
        if c.get("origin") == "manual" and c.get("class") == "FINDING" and not c.get("checks"):
            warnings.append(f"{cid}: a manual FINDING without a check; review that its evidence establishes it")
    # the other way: each check that fired has a FINDING, so that the Fired findings and the fired checks agree
    cited = {x for c in claims if c.get("class") == "FINDING" for x in c.get("checks", [])}
    for r in checks["results"]:
        if r["status"] == "fired" and r["check"] not in cited:
            errors.append(f"check {r['check']} fired, but no FINDING cites it")
    return {"valid": not errors, "errors": errors, "warnings": warnings,
            "counts": {k: sum(1 for c in claims if c.get("class") == k) for k in CLASSES}}


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    rn = Run(ws)
    rn.require("model.json", "coverage.json", "checks.json")
    model, coverage, checks = (rn.read(f) for f in ("model.json", "coverage.json", "checks.json"))
    evidence = read_evidence(ws)
    claims = generate(model, coverage, checks, evidence)
    manual = ws.file("claims.manual.yml")
    if manual.exists():
        for c in (yaml.safe_load(manual.read_text(encoding="utf-8")) or {}).get("claims", []):
            claims.append(dict(c, origin="manual", evidence=c.get("evidence", []), entities=c.get("entities", []),
                               checks=c.get("checks", []), relations=c.get("relations", [])))
    report = validate(claims, model, {e["id"] for e in evidence}, checks)
    rn.write("claims.json", {"claims": claims})
    rn.write("claims.validation.json", report)
    print(f"claims: {report['counts']}; valid={report['valid']}")
    for x in report["errors"][:20]:
        print("  error:", x)
    for x in report["warnings"][:10]:
        print("  warning:", x)
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
