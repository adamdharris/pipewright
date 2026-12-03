"""Question 1 and its follow-up: an existing source gets its repository from the evidence, and preflight.py prefill
proposes the answers that the code of that repository shows. A person confirms each one."""
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preflight  # noqa: E402
from pipewright.core import Workspace, layout_path  # noqa: E402
from test_target_infra import git  # noqa: E402
from test_target_repo import repo, write  # noqa: E402

POC_FILES = {
    "macros/load.sql": "-- copy into raw.x from @nothing: a comment does not count\ncopy into raw.acme_dobj from @acme_landing\n"
                       "  (select metadata$filename, $1 from @acme_landing);\n",
    "scripts/to_graph.py": "# loads acme into the graph\nfrom neo4j import GraphDatabase\ndriver = GraphDatabase.driver(uri)\n",
    "scripts/jira_tool.py": "import urllib.request\nurllib.request.urlopen(jira)\n",        # names no seed: it does not count
    "profiles.yml": "acme:\n  outputs:\n    dev:\n      database: DEV_DB\n    test:\n      database: TEST_DB\n",
    "models/a.sql": "{{ config(materialized='incremental') }}\nselect * from acme_x {% if is_incremental() %} where 1 {% endif %}\n",
    "models/b.sql": "select batch_id from acme_y\n",
}


def group(path: Path, code: int, in_scope: bool, git_repo: bool = True) -> dict:
    return {"name": path.name, "path": path.as_posix(), "git": git_repo, "in_scope": in_scope,
            "files": {"code": code, "infra": 0, "doc": 0, "data": 0}, "locations": []}


def setup(tmp_path, cited: bool = True):
    """A target repository (the workspace) and two current repositories: the PoC and a smaller one."""
    ws_root = repo(tmp_path / "acme-dbt", {})
    poc = repo(tmp_path / "acme-poc", POC_FILES)
    other = repo(tmp_path / "manual-sql", {"x.sql": "select 1;\n"})
    d = ws_root / ".modernise" / "analysis" / "acme"
    scope = {"system": "acme", "seeds": {"keywords": ["acme"]}, "search_roots": [],
             "repositories": [{"name": "acme-poc", "path": poc.as_posix()}, {"name": "manual-sql", "path": other.as_posix()}],
             "target": {"file": "TARGET.yml", "repository": {"name": "acme-dbt", "path": ws_root.as_posix()}}}
    write(d / "SCOPE.yml", yaml.safe_dump(scope))
    write(d / "TARGET.yml", "items:\n  - current: [file:acme-poc:macros/load.sql]\n" if cited else "items: []\n")
    pf = {"system": "acme", "title": "Permits", "checked_at": "2026-10-26T10:00:00", "has_databases": False, "checks": [], "database": [],
          "prior_work": {"searched": True, "roots": [], "terms": {"keywords": ["acme"], "hints": []}, "files_read": 9, "worktrees_skipped": [],
                         "data_files": [], "groups": [
        group(other, 30, True), group(poc, 12, True), group(tmp_path / "notes", 99, False, git_repo=False), group(ws_root, 50, True)]}}
    write(d / layout_path("preflight.json"), json.dumps(pf))
    return Workspace(ws_root, "acme"), poc


def test_the_follow_up_is_asked_only_when_the_source_exists_and_names_the_best_repository_first(tmp_path):
    ws, _ = setup(tmp_path)
    pf, scope = json.loads((ws.path("preflight.json")).read_text(encoding="utf-8")), ws.scope()
    assert preflight.follow_up_popup(pf, ws, scope, "New source")["ask"] is False
    other = preflight.follow_up_popup(pf, ws, scope, "from existing PoC")        # not an option: the person says which one
    assert other["ask"] is False and "Ask the person which option they mean" in other["reason"]
    out = preflight.follow_up_popup(pf, ws, scope, "PoC. from existing PoC")     # "PoC" is another label of the option
    labels = [o["label"] for o in out["popup"][0]["options"]]
    assert out["ask"] and labels == ["acme-poc (Recommended)", "manual-sql", "Not in a repository"]
    assert "cited 1 times in TARGET.yml as current" in out["popup"][0]["options"][0]["description"]


def test_with_no_citation_the_repository_with_more_code_is_first(tmp_path):
    ws, _ = setup(tmp_path, cited=False)
    pf = json.loads((ws.path("preflight.json")).read_text(encoding="utf-8"))
    labels = [o["label"] for o in preflight.follow_up_popup(pf, ws, ws.scope(), "Proof of concept")["popup"][0]["options"]]
    assert labels[:2] == ["manual-sql (Recommended)", "acme-poc"]          # never the workspace, never a folder that is not git


def test_when_both_are_cited_more_code_comes_first_and_a_close_second_has_no_recommendation(tmp_path):
    ws, _ = setup(tmp_path)
    write(ws.dir / "TARGET.yml", "items:\n  - current: [file:acme-poc:a.sql, file:manual-sql:x.sql, file:manual-sql:y.sql]\n")
    pf = json.loads((ws.path("preflight.json")).read_text(encoding="utf-8"))
    labels = [o["label"] for o in preflight.follow_up_popup(pf, ws, ws.scope(), "Proof of concept")["popup"][0]["options"]]
    assert labels[:2] == ["manual-sql (Recommended)", "acme-poc"]          # 30 code files against 12: a clear first
    pf["prior_work"]["groups"][0]["files"]["code"] = 14                    # 14 against 12: not clear
    labels = [o["label"] for o in preflight.follow_up_popup(pf, ws, ws.scope(), "Proof of concept")["popup"][0]["options"]]
    assert labels[:2] == ["manual-sql", "acme-poc"]


def test_prefill_proposes_only_what_the_code_shows(tmp_path):
    _, poc = setup(tmp_path)
    p = preflight.prefill_repo(poc, "acme-poc", ["acme"])
    assert p["source_delivery"]["option"] == "file" and p["source_delivery"]["counts"]["File download or drop"] == 2   # not the comment
    assert p["source_delivery"]["counts"]["API"] == 0                   # the Jira tool names no seed
    assert preflight.prefill_repo(poc, "acme-poc")["source_delivery"]["counts"]["API"] == 2         # with no keywords, every file counts
    assert p["consumers"]["text"] == "Reads a copy now: Neo4j"
    assert p["landing_standards"]["option"] is None and "DEV_DB, TEST_DB" in p["landing_standards"]["text"]
    assert p["change_history"]["option"] is None                       # one line for each: a tie proposes no option
    assert "source_status" not in p and "sensitivity" not in p


def test_the_pop_ups_mark_a_proposal_and_never_question_1(tmp_path):
    ws, poc = setup(tmp_path)
    assert preflight.main(["prefill", "acme", "--workspace", str(ws.root), "--repo", "acme-poc"]) == 0
    pf = json.loads((ws.path("preflight.json")).read_text(encoding="utf-8"))
    pops = preflight.popups(preflight.load_questions(), pf["prefill"])
    assert [len(p) for p in pops] == [1, 4, 3]
    q = {x["id"]: x for p in pops for x in p}
    assert not any("(Recommended)" in o["label"] for o in q["source_status"]["options"])
    delivery = next(o for o in q["source_delivery"]["options"] if o["label"].startswith("File download or drop"))
    assert delivery["label"].endswith("(Recommended)") and delivery["description"].startswith("Proposed from 2 lines in acme-poc, for example macros/load.sql:2.")
    assert "Evidence: the existing pipeline uses the databases" in q["landing_standards"]["question"]


def test_the_report_checks_the_repository_of_the_follow_up(tmp_path):
    ws, poc = setup(tmp_path)
    preflight.main(["prefill", "acme", "--workspace", str(ws.root), "--repo", "acme-poc"])

    def report(answers):
        write(tmp_path / "a.json", json.dumps(answers))
        preflight.main(["report", "acme", "--workspace", str(ws.root), "--answers", str(tmp_path / "a.json")])
        pf = json.loads((ws.path("preflight.json")).read_text(encoding="utf-8"))
        return pf["conflicts"], (ws.dir / "PREFLIGHT.md").read_text(encoding="utf-8")

    c, md = report({"source_status": "Proof of concept"})
    assert any(x["severity"] == "gap" and "no repository is named" in x["text"] for x in c) and "the follow-up is not answered" in md
    c, md = report({"source_status": "Proof of concept", "source_repo": "acme-poc (Recommended)", "change_history": "Changes only",
                    "source_delivery": "API"})
    assert "> acme-poc (Recommended)" in md and "Evidence in the existing repository: File download or drop (2 lines in acme-poc" in md
    assert any("Delivery: the answer is \"API\", but the existing repository shows \"File download or drop\"" in x["text"] for x in c)
    assert not any("History:" in x["text"] for x in c)             # no proposed option, so nothing to compare
    git(poc, "switch", "-q", "-c", "docs/notes")
    c, _ = report({"source_status": "Proof of concept", "source_repo": "acme-poc"})
    assert any("acme-poc has the branch docs/notes checked out" in x["text"] for x in c)
    c, _ = report({"source_status": "Production pipeline", "source_repo": "elsewhere-repo"})
    assert any(x["severity"] == "gap" and "not in repositories" in x["text"] for x in c)
    c, _ = report({"source_status": "Proof of concept", "source_repo": "acme-dbt"})
    assert any(x["severity"] == "conflict" and "target repository" in x["text"] for x in c)
    c, md = report({"source_status": "New source"})
    assert not any("repository" in x["text"] and x["severity"] == "gap" for x in c) and "Not asked: the answer does not say" in md


def test_an_old_answer_key_still_reads_as_a_proof_of_concept():
    pf = {"prior_work": {"searched": True, "groups": []}, "database": []}
    c = preflight.cross_check({"source_status": {"choice": "prior_attempt"}}, pf)
    assert c[0]["severity"] == "conflict" and "proof of concept exists" in c[0]["text"]
