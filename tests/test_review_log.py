"""The candidate log of the architecture reviews: one ID for each candidate, no candidate raised twice, and no Bolt on a provisional answer."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import review_log  # noqa: E402
import status as st  # noqa: E402
from pipewright.core import Workspace, layout_path  # noqa: E402
from runfolder import runfile  # noqa: E402
from pipewright import reviews as R  # noqa: E402
from pipewright.gitread import GitResult  # noqa: E402
from pipewright.run import Run  # noqa: E402

DAY = "2026-10-30"


def test_merge_gives_new_ids_and_does_not_add_a_logged_title_again():
    log, added, again = R.merge({}, [{"title": "Load plan module"}, {"title": "Raw location", "status": "provisional"}], "r1.html", DAY)
    assert added == ["R-001", "R-002"] and again == []
    assert [c["status"] for c in log["candidates"]] == ["proposed", "provisional"]
    log, added, again = R.merge(log, [{"title": "load plan  MODULE."}, {"title": "File outcome", "finding": "F2"}], "r2.html", DAY)
    assert added == ["R-003"] and again == ["R-001"]
    assert log["candidates"][0]["reviews"] == ["r1.html", "r2.html"]
    assert log["candidates"][2]["finding"] == "F2"


def test_a_review_cannot_add_a_candidate_as_decided_or_built():
    with pytest.raises(ValueError, match="proposed or provisional"):
        R.merge({}, [{"title": "x", "status": "built"}], "r.html", DAY)
    with pytest.raises(ValueError, match="no title"):
        R.merge({}, [{"title": " "}], "r.html", DAY)


def test_set_status_needs_a_bolt_for_built_and_a_person_for_decided():
    log, _, _ = R.merge({}, [{"title": "Load plan module"}], "r.html", DAY)
    with pytest.raises(ValueError, match="no Bolt"):
        R.set_status(log, "R-001", "built", DAY)
    with pytest.raises(ValueError, match="no person"):
        R.set_status(log, "R-001", "decided", DAY)
    assert log["candidates"][0]["status"] == "proposed"          # a refused change leaves the log as it was
    log = R.set_status(log, "R-001", "built", DAY, bolt="B-2026-10-30-a")
    assert log["candidates"][0] == {**log["candidates"][0], "status": "built", "bolt": "B-2026-10-30-a"}
    with pytest.raises(KeyError):
        R.set_status(log, "R-009", "built", DAY, bolt="B-1")


def test_problems_finds_bad_ids_statuses_and_repeats():
    log = {"candidates": [{"id": "R-1", "title": "a", "status": "proposed"}, {"id": "R-002", "title": "b", "status": "done"},
                          {"id": "R-002", "title": "c", "status": "built"}]}
    out = R.problems(log)
    assert "R-1: the ID is not R-NNN" in out
    assert any(p.startswith("R-002: the status 'done'") for p in out)
    assert "R-002: the ID occurs more than once" in out and "R-002: built, but no Bolt is named" in out
    assert R.counts(log) == {"proposed": 1, "done": 1, "built": 1}


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / ".modernise" / "analysis" / "t"
    (d / "decisions").mkdir(parents=True)
    (d / "SCOPE.yml").write_text("system: t\nrepositories: [{name: repo, path: ../repo}]\n", encoding="utf-8")
    (d / "decisions" / "D-001-quarantine.md").write_text("# D-001: Quarantine each failed file\n\nText.\n", encoding="utf-8")
    runfile(d, "conformance.json").write_text(json.dumps({"results": [
        {"check": "raw-names-in-one-place", "status": "fired", "rules": ["TP-C1"], "detail": "4 files", "items": []},
        {"check": "load-macro-has-tests", "status": "pass", "rules": [], "detail": "", "items": []}]}), encoding="utf-8")
    return Workspace(tmp_path, "t")


def test_add_copies_the_report_to_the_run_and_logs_the_candidates(ws, tmp_path, capsys):
    report, tree, cands = tmp_path / "architecture-review.html", tmp_path / "design-tree.md", tmp_path / "c.json"
    report.write_text("<h1>Review</h1>", encoding="utf-8")
    tree.write_text("# Tree\n", encoding="utf-8")
    cands.write_text(json.dumps([{"title": "Load plan module", "status": "provisional"}]), encoding="utf-8")
    args = ["t", "--workspace", str(ws.root), "--report", str(report), "--with", str(tree), "--candidates", str(cands)]
    assert review_log.main(["add", *args]) == 0
    files = sorted(p.name for p in (ws.dir / "reviews").iterdir())
    assert files == sorted(["candidates.json", *(f"{x}-{y}" for x, y in [(review_log.date.today().isoformat(), "architecture-review.html"),
                                                                         (review_log.date.today().isoformat(), "design-tree.md")])])
    assert "Added: R-001." in capsys.readouterr().out
    assert review_log.main(["add", *args]) == 0                     # the same review again adds nothing
    assert "Added: none. Already in the log: R-001." in capsys.readouterr().out


def test_inputs_lists_the_decisions_the_closed_candidates_and_the_fired_checks(ws, capsys):
    log, _, _ = R.merge({}, [{"title": "Load plan module"}, {"title": "Raw location"}], "r.html", DAY)
    Run(ws).write(R.LOG, R.set_status(log, "R-001", "built", DAY, bolt="B-1"))
    assert review_log.main(["inputs", "t", "--workspace", str(ws.root)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["decisions"] == [{"id": "D-001", "title": "D-001: Quarantine each failed file", "record": "decisions/D-001-quarantine.md"}]
    assert [c["id"] for c in out["closed"]] == ["R-001"] and [c["id"] for c in out["open"]] == ["R-002"]
    assert [c["check"] for c in out["conformance"]] == ["raw-names-in-one-place"]
    assert out["repositories"] == [{"name": "repo", "path": "../repo"}] and out["log_problems"] == []


def test_set_and_check_through_the_script(ws, capsys):
    Run(ws).write(R.LOG, R.merge({}, [{"title": "Load plan module"}], "r.html", DAY)[0])
    with pytest.raises(SystemExit, match="no person"):
        review_log.main(["set", "t", "R-001", "--status", "decided", "--workspace", str(ws.root)])
    assert review_log.main(["set", "t", "R-001", "--status", "decided", "--by", "A. Person", "--workspace", str(ws.root)]) == 0
    assert review_log.main(["check", "t", "--workspace", str(ws.root)]) == 0
    assert "1 candidates: 1 decided." in capsys.readouterr().out
    Run(ws).write(R.LOG, {"candidates": [{"id": "R-001", "title": "x", "status": "built"}]})
    assert review_log.main(["check", "t", "--workspace", str(ws.root)]) == 1


def test_status_shows_the_review_counts_and_names_a_provisional_candidate(ws, monkeypatch):
    monkeypatch.setattr(st, "git", lambda repo, *a: "p1")
    monkeypatch.setattr(st, "git_run", lambda repo, *a: GitResult(True, "", ""))
    log, _, _ = R.merge({}, [{"title": "Load plan module", "status": "provisional"}, {"title": "Raw location"}], "r.html", DAY)
    Run(ws).write(R.LOG, log)
    out = st.status(ws)
    assert out["reviews"] == {"provisional": 1, "proposed": 1}
    assert "Reviews: 1 proposed, 1 provisional." in st.text_of(out)
    assert any(n.startswith("Review candidates rest on provisional answers: R-001.") for n in out["notes"])
