"""explain.py must find an ID exactly, list a name with many matches, and show only known facts."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runfolder import make_run_folder, toy_artefacts  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from explain import CardRun, card, clean, resolve  # noqa: E402


def make_run(tmp: Path) -> CardRun:
    return CardRun(make_run_folder(tmp))


def test_an_id_matches_exactly_and_ignores_case(tmp_path):
    r = make_run(tmp_path)
    assert resolve(r, "T-RAW-1") == [("item", "T-RAW-1")] and resolve(r, "t-raw-1") == [("item", "T-RAW-1")]
    assert resolve(r, "U-1") == [("claim", "U-1")]


def test_a_name_with_two_matches_lists_both(tmp_path):
    assert {i for _, i in resolve(make_run(tmp_path), "T")} >= {"obj:DB.RAW.T", "obj:DB.OLD.T"}


def test_card_keeps_the_unknown_and_drops_empty_facts(tmp_path):
    r = make_run(tmp_path)
    c = clean(card(r, "item", "T-RAW-1"))
    assert dict(c["facts"])["Readiness"] == "blocked" and "Record" not in dict(c["facts"])
    assert any("U-1" in x for k, v in c["lists"] if k == "Unknowns" for x in v)
    e = clean(card(r, "entity", "obj:DB.RAW.T"))
    assert any(k.startswith("Relation: writes") for k, _ in e["lists"]) and any(k == "Claims" for k, _ in e["lists"])


def test_a_run_with_evidence_reads_the_evidence_of_its_analysis_directory(tmp_path):
    r = make_run(tmp_path)
    (r.ws.path("evidence")).mkdir()
    (r.ws.path("evidence") / "db.jsonl").write_text(json.dumps({"id": "ev-1", "kind": "db_table", "subject": "DB.RAW.T"}) + "\n", encoding="utf-8")
    assert list(r.evidence) == ["ev-1"]


def test_a_check_card_lists_only_the_items_that_address_its_fired_finding(tmp_path):
    a = toy_artefacts()
    a["claims.json"]["claims"].append({"id": "F-1", "class": "FINDING", "statement": "T is stale.", "checks": ["stale"]})
    a["checks.json"] = {"results": [{"check": "stale", "status": "pass", "title": "Stale raw layer"}]}
    a["plan.json"]["items"][0]["findings"] = [{"claim": "F-1", "basis": ["stated"], "statement": "T is stale.", "check_result": "pass"}]
    r = CardRun(make_run_folder(tmp_path, a))
    assert "Addressed by" not in dict(clean(card(r, "check", "stale"))["facts"])   # the finding did not fire
