"""REPORT.md must count the Fired findings once: the headline and Key findings give the same number."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runfolder import make_run_folder, toy_artefacts  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import render_report  # noqa: E402

SCOPE = "system: toy\ntitle: Toy\nseeds: {keywords: [T]}\n"


def finding(i, check):
    return {"id": i, "class": "FINDING", "statement": f"{i} is true.", "checks": [check], "evidence": [], "entities": []}


def report_run(tmp_path, plan_inputs=None, plan_extra=None):
    """A toy run with two Fired findings (one addressed), a check that passed, and a plan that records other counts."""
    a = toy_artefacts()
    a["SCOPE.yml"], a["lineage.target.mmd"] = SCOPE, "flowchart LR\n"
    a["claims.json"] = {"claims": [finding("F-a", "a"), finding("F-b", "b"), finding("F-c", "c")]}
    a["checks.json"] = {"results": [{"check": "a", "status": "fired", "severity": "low", "title": "A", "detail": "a", "subjects": []},
                                    {"check": "b", "status": "fired", "severity": "high", "title": "B", "detail": "b", "subjects": []},
                                    {"check": "c", "status": "pass", "severity": "high", "title": "C", "detail": "c", "subjects": []}]}
    a["model.json"]["counts"] = {"entities": 3, "relations": 1, "in_pipeline": 3, "relations_by_confidence": {"observed": 1}}
    a["coverage.json"] = {"summary": {k: 0 for k in ("relevant", "used", "context", "excluded", "unresolved", "unaccounted")}, "rows": []}
    a["run.json"] = {"ok": True, "finished_at": "t1", "repositories": [], "database": {}}
    a["topology.current.json"] = {"nodes": [], "edges": [], "counts": {"nodes": 0, "edges": 0, "edges_by_confidence": {}}}
    a["topology.target.json"] = {"nodes": [], "transition": [], "errors": [], "unplaced": [],
                                 "counts": {"nodes": 0, "flows": 0, "current_placed": 0, "current_nodes": 0, "by_status": {"decided": 0, "proposed": 0, "open": 0}}}
    a["claims.validation.json"] = a["plan.validation.json"] = {"valid": True}
    plan = a["plan.json"]
    plan["items"][0]["findings"] = [{"claim": "F-a", "statement": "F-a is true.", "basis": ["stated"], "check_result": "fired"}]
    plan["items"][0]["phase_title"] = "Raw"
    plan.update({"inputs": {"sources": {}, **(plan_inputs or {"assess_finished_at": "t1"})}, "phases": [{"phase": 2, "title": "Raw", "basis": "first", "items": ["T-RAW-1"]}],
                 "decisions": [], "findings_dispositioned": [], "findings_unaddressed": [], "constraints": [], "out_of_scope": [],
                 "approach": {"status": "proposed", "by_label": {}, "by_area": {}},
                 "counts": {"items": 1, "by_gap": {"create": 0, "change": 1, "decide": 0},
                            "by_readiness": {"ready": 0, "needs agreement": 0, "blocked": 1},
                            "findings_fired": 7, "findings_addressed": 0, "findings_dispositioned": 0, "findings_unaddressed": 7}})
    plan.update(plan_extra or {})
    ws = make_run_folder(tmp_path, a)
    render_report.main(["toy", "--workspace", str(tmp_path)])
    return (ws.dir / "REPORT.md").read_text(encoding="utf-8")


def section(text, title):
    return text.split(f"## {title}", 1)[1].split("\n## ", 1)[0]


def test_the_headline_and_key_findings_count_the_same_fired_findings(tmp_path):
    text = report_run(tmp_path)
    assert "fix these problems" not in text
    assert "Fired findings: 1 of 2 addressed by an item" in text   # from the run, not the 7 that plan.json records
    rows = [l for l in section(text, "3. Key findings").splitlines() if l.startswith("| ") and "`F-" in l]
    assert [re.search(r"`(F-\w+)`", l).group(1) for l in rows] == ["F-b", "F-a"]   # high before low
    assert "T-RAW-1" in rows[1] and "not addressed" in rows[0]


def test_a_stale_plan_is_named_in_the_headline(tmp_path):
    text = report_run(tmp_path, {"assess_finished_at": "t0"})
    assert "**Stale:** PLAN is stale (ASSESS ran again after PLAN)" in section(text, "1. Executive summary")


def test_the_open_questions_section_has_a_table_for_each_column(tmp_path):
    """Fails if a column of the board is missing from REPORT.md, or a card is not in its column."""
    card = {"id": "Q#a1-prod", "kinds": ["decision"], "column": "awaiting owner", "text": "Which account?", "ask": None,
            "owners": ["the DBA"], "items": ["T-RAW-1"], "records": ["D-055"], "blocks": True, "phase": 2, "phase_title": "Raw"}
    text = section(report_run(tmp_path, plan_extra={"questions": [card]}), "13. Open questions")
    assert "1 questions: 0 open, 0 proposed, 1 awaiting owner, 0 closed. 1 block a plan item." in text
    assert [h for h in re.findall(r"^### (.+)$", text, re.M)] == ["Open (0)", "Proposed (0)", "Awaiting owner (1)", "Closed (0)"]
    owner = text.split("### Awaiting owner (1)", 1)[1].split("###", 1)[0]
    assert "`Q#a1-prod` (blocks)" in owner and "the DBA" in owner and "D-055" in owner
