"""compare_runs must propose only what the runs show, and --apply must write only the IDs that a person names."""
import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.core import layout_path  # noqa: E402
from runfolder import runfile  # noqa: E402
from compare_runs import apply, check_rows, load_runs, plan_file_rows, report  # noqa: E402

CATALOGUE = """# Assessment checks. A comment that --apply must keep.

checks:
  - id: both
    title: Fires in both systems
    status: candidate
    observed_in: [a]
    basis: b

  - id: passes
    title: Passes in b
    status: candidate
    observed_in: [a]
    basis: b

  - id: new
    title: Fires in b only
    status: candidate
    observed_in: []
    basis: b
"""
APPROACH = "# Candidate: observed in one system only.\nstatus: candidate\nobserved_in: [a]\nquestions: []\n"


def run(tmp_path, system, results, items):
    d = tmp_path / ".modernise" / "analysis" / system
    d.mkdir(parents=True)
    runfile(d, "checks.json").write_text(json.dumps({"results": [{"check": c, "status": s, "subjects": ["x"] * n} for c, s, n in results]}), encoding="utf-8")
    runfile(d, "claims.json").write_text(json.dumps({"claims": [{"id": f"F-{c}", "class": "FINDING", "checks": [c]} for c, s, _ in results if s == "fired"]}), encoding="utf-8")
    runfile(d, "plan.json").write_text(json.dumps({"items": items}), encoding="utf-8")


def item(i, findings=(), answers=1, phase=1):
    return {"id": i, "phase": phase, "approach": {"label": "x", "answers": [{"question": "Q1"}] * answers},
            "findings": [{"claim": f"F-{c}", "check_result": "fired"} for c in findings]}


@pytest.fixture
def ws(tmp_path):
    run(tmp_path, "a", [("both", "fired", 2), ("passes", "fired", 1), ("new", "pass", 0)], [item("T-1", ["both", "passes"])])
    run(tmp_path, "b", [("both", "fired", 3), ("passes", "pass", 0), ("new", "fired", 4)], [item("T-2", ["new"]), item("T-3", answers=0)])
    (tmp_path / "catalogue.yml").write_text(CATALOGUE, encoding="utf-8")
    (tmp_path / "approach.yml").write_text(APPROACH, encoding="utf-8")
    return tmp_path


def rows_of(ws):
    runs = load_runs(ws, [])
    files = {"approach": ws / "approach.yml"}
    return runs, check_rows(yaml.safe_load((ws / "catalogue.yml").read_text(encoding="utf-8")), runs), plan_file_rows(runs, files), files


def test_only_fired_checks_are_proposed(ws):
    runs, rows, plan_rows, _ = rows_of(ws)
    r = {x["id"]: x for x in rows}
    assert r["both"]["proposal"] == {"status": "confirmed", "observed_in": ["a", "b"]}
    assert r["passes"]["proposal"] is None and r["passes"]["judge"] == ["b"]
    assert r["new"]["proposal"] == {"status": "candidate", "observed_in": ["b"]}      # one system: still a candidate
    assert r["both"]["result"]["b"] == {"result": "fired", "subjects": 3, "items": 0}
    assert r["both"]["fired_no_items"] == ["b"]
    assert plan_rows[0]["used"] == {"a": 1, "b": 1} and plan_rows[0]["proposal"]["status"] == "confirmed"
    text = report(runs, rows, plan_rows)
    assert "`passes` passed in b" in text and "`both` fired in b, but no plan item acts on its finding" in text


def test_apply_writes_only_the_named_ids_and_keeps_comments(ws):
    _, rows, plan_rows, files = rows_of(ws)
    out = apply(["both", "approach"], rows, plan_rows, catalogue=ws / "catalogue.yml", files=files)
    assert out == ["both: status confirmed, observed_in [a, b]", "approach: status confirmed, observed_in [a, b]"]
    text = (ws / "catalogue.yml").read_text(encoding="utf-8")
    assert "A comment that --apply must keep." in text
    cat = {c["id"]: c for c in yaml.safe_load(text)["checks"]}
    assert cat["both"]["status"] == "confirmed" and cat["both"]["observed_in"] == ["a", "b"]
    assert cat["new"]["observed_in"] == [] and cat["passes"]["status"] == "candidate"      # not named: not changed
    app = (ws / "approach.yml").read_text(encoding="utf-8")
    assert app.startswith("# Candidate") and yaml.safe_load(app)["observed_in"] == ["a", "b"]


def test_apply_refuses_an_id_without_a_proposal(ws):
    _, rows, plan_rows, files = rows_of(ws)
    before = (ws / "catalogue.yml").read_text(encoding="utf-8")
    with pytest.raises(SystemExit, match="passes"):
        apply(["both", "passes"], rows, plan_rows, catalogue=ws / "catalogue.yml", files=files)
    assert (ws / "catalogue.yml").read_text(encoding="utf-8") == before


def test_runs_with_different_roles_are_flagged(ws):
    from compare_runs import roles_line
    assert roles_line(load_runs(ws, [])) == "All runs used the role unknown."
    for s, role in (("a", "DEV_ETL_ROLE"), ("b", "ACCOUNT_VIEWER_ROLE")):
        runfile(ws / ".modernise" / "analysis" / s, "run.json").write_text(json.dumps({"database": {"role": role}}), encoding="utf-8")
    line = roles_line(load_runs(ws, []))
    assert line.startswith("The runs used different roles: a DEV_ETL_ROLE, b ACCOUNT_VIEWER_ROLE") and "not fully comparable" in line


def test_with_no_workspace_the_runs_come_from_the_run_index(tmp_path):
    from pipewright import runs
    for system, results in (("a", [("both", "fired", 1)]), ("b", [("both", "fired", 2)])):
        repo = tmp_path / f"{system}-dbt"                     # each run lives in its own target repository
        run(repo, system, results, [])
        runs.register(system, repo / ".modernise" / "analysis" / system)
    assert sorted(load_runs(None, [])) == ["a", "b"]
    with pytest.raises(SystemExit, match="no run in the run index"):
        load_runs(None, ["c"])
