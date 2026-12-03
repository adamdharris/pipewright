"""Deterministic critic probes for the plan and target (Ticket 2, slice 2a).

Pure functions. No network and no file access.
Each finding contains: lens, probe, severity, items, what, where, why, change, evidence.
"""
from __future__ import annotations

UNKNOWN_TERMS = ("to find", "to confirm", "not known", "is not checked")
RECURRING_TERMS = ("next run", "later load", "each day", "daily", "schedule")


def _sections(text: str) -> dict[str, str]:
    """Extract markdown sections by level 2 headings."""
    res: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            res[current] = []
        elif line.startswith("# ") and current:
            current = None
        elif current:
            res[current].append(line)
    return {k: "\n".join(v) for k, v in res.items()}


def probe_land_unrouted(plan: dict, target: dict, routes: list[dict]) -> list[dict]:
    """Find traces where landing paths have unrouted or ambiguous results."""
    findings = []
    nodes = {n.get("id"): n for n in target.get("topology", {}).get("nodes", [])}
    plan_items = {it.get("id"): it for it in plan.get("items", [])}
    target_items = {it.get("id"): it for it in target.get("items", [])}
    for t in routes:
        bad = [r for r in t.get("routes", []) if r.get("result") in ("unrouted", "ambiguous")]
        if not bad:
            continue
        comp_id = t.get("component") or (t.get("dry_run") or {}).get("component")
        node_items = nodes.get(comp_id, {}).get("items", [])
        items = [i for i in node_items if (plan_items.get(i) or target_items.get(i) or {}).get("area") == "load"]
        paths = [r.get("path", "") for r in bad]
        findings.append({
            "lens": "late-files", "probe": "P-LAND-UNROUTED", "severity": "high", "items": items,
            "what": f"Landing paths reach no raw table: {', '.join(paths)}",
            "where": f"TARGET.yml#{comp_id}" if comp_id else "TARGET.yml",
            "why": "Landing files that reach no raw table do not load into the pipeline.",
            "change": "Add raw table routing for unrouted landing paths.",
            "evidence": [f"{r.get('path')} ({r.get('result')})" for r in bad],
        })
    return findings


def probe_ready_with_unknown(plan: dict, target: dict, records: dict[str, str]) -> list[dict]:
    """Find ready items whose note or record contains unknown facts."""
    findings = []
    for it in plan.get("items", []):
        if it.get("readiness") != "ready":
            continue
        iid, note = it.get("id", ""), str(it.get("note") or "")
        rec_path = it.get("record")
        rec_text = records.get(rec_path, "") if rec_path else ""
        found = [t for t in UNKNOWN_TERMS if t in note.lower() or t in rec_text.lower()]
        if not found:
            continue
        findings.append({
            "lens": "cut-over", "probe": "P-READY-WITH-UNKNOWN", "severity": "high", "items": [iid],
            "what": f"Item {iid} is ready but contains unknown facts: {', '.join(found)}",
            "where": f"TARGET.yml#{iid}",
            "why": "Cutting over with unknown facts risks pipeline failure or data loss.",
            "change": f"Resolve unknown facts for {iid} before marking ready.",
            "evidence": found,
        })
    return findings


def probe_relies_on_open(plan: dict, target: dict, records: dict[str, str]) -> list[dict]:
    """Find ready items whose decision relies on recurring runs while orchestration is not ready."""
    if any(it.get("readiness") == "ready" for it in plan.get("items", []) if it.get("area") == "orchestration"):
        return []
    findings = []
    for it in plan.get("items", []):
        if it.get("readiness") != "ready":
            continue
        iid, rec_path = it.get("id", ""), it.get("record")
        if not rec_path or rec_path not in records:
            continue
        sections = _sections(records[rec_path])
        m_dec = [t for t in RECURRING_TERMS if t in sections.get("Decision", "").lower()]
        m_con = [t for t in RECURRING_TERMS if t in sections.get("Consequences", "").lower()]
        if not m_dec and not m_con:
            continue
        sec_name = "Decision" if m_dec else "Consequences"
        findings.append({
            "lens": "orchestration", "probe": "P-RELIES-ON-OPEN", "severity": "high", "items": [iid],
            "what": f"Ready item {iid} decision relies on recurring run, but orchestration is not ready.",
            "where": f"{rec_path}#{sec_name}",
            "why": "A deferred or recurring load will not run without ready orchestration.",
            "change": "Complete orchestration items or remove dependency on recurring run.",
            "evidence": m_dec or m_con,
        })
    return findings


def probe_no_recon(plan: dict, target: dict) -> list[dict]:
    """Find items that replace raw or transform tables without a planned reconciliation check."""
    texts = [str(it.get("target") or "") for it in plan.get("items", [])]
    texts += [str(it.get("note") or "") for it in plan.get("items", [])]
    texts += [str(it.get("target") or "") for it in target.get("items", [])]
    texts += [str(c.get("rule") or "") for c in target.get("constraints", [])]
    if any("reconcil" in t.lower() for t in texts):
        return []
    findings = []
    for it in plan.get("items", []):
        iid = it.get("id", "")
        tables = [e for e in it.get("current", []) if e.get("type") in ("table", "view") and e.get("layer") in ("raw", "transform")]
        if not tables:
            continue
        findings.append({
            "lens": "reconciliation", "probe": "P-NO-RECON", "severity": "high", "items": [iid],
            "what": f"Item {iid} replaces current tables or views with no reconciliation check planned.",
            "where": f"TARGET.yml#{iid}",
            "why": "Retiring tables without reconciliation can cause silent data loss or drift.",
            "change": f"Add reconciliation check comparing current tables of {iid} with replacements.",
            "evidence": [e.get("name") or e.get("id") for e in tables],
        })
    return findings


def run(plan: dict, target: dict, records: dict[str, str], routes: list[dict]) -> list[dict]:
    """Run all four slice 2a critic probes and return findings."""
    return (
        probe_land_unrouted(plan, target, routes)
        + probe_ready_with_unknown(plan, target, records)
        + probe_relies_on_open(plan, target, records)
        + probe_no_recon(plan, target)
    )
