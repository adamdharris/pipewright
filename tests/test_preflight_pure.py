"""The preflight module (pipewright/preflight.py) on plain facts: no run folder, no git, no database.

The last tests run the database checks of preflight.py through an offline database session."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import preflight as pre  # noqa: E402
from pipewright import scopeedit, session  # noqa: E402
from pipewright.roles import CONTEXT_SQL  # noqa: E402

ROOT = Path("C:/work/target")


def scope(**kw) -> dict:
    s = {"system": "demo", "seeds": {"keywords": ["acme"], "hints": []}, "repositories": [], "databases": [],
         "search_roots": [], "source": {"samples": []}}
    s.update(kw)
    return s


def pw(groups=(), searched=True) -> dict:
    return {"searched": searched, "groups": list(groups), "files_read": 10, "data_files": [], "data_files_total": 0, "worktrees_skipped": []}


def group(name, code=1, git=True, in_scope=False) -> dict:
    return {"name": name, "path": f"C:/repos/{name}", "git": git, "in_scope": in_scope,
            "files": {"code": code, "infra": 0, "doc": 0}}


def facts(**kw) -> dict:
    f = {"root": ROOT, "system": "demo", "tools": {"python": (3, 11, 4), "git": "C:/git.exe", "hcl2": "4.3.0", "clients": []},
         "workspace_top": str(ROOT), "repositories": [], "search_roots": [], "target": None, "infra": None, "clone_error": None,
         "prior_work": pw(), "db_skipped": False, "databases": [], "samples": [], "target_file": "TARGET.md", "target_exists": True}
    f.update(kw)
    return f


def by_id(checks) -> dict:
    return {c["id"]: c for c in checks}


# ---------------------------------------------------------------- checks


def test_checks_keep_their_order_and_skip_the_database_on_request():
    s = scope(databases=[{"connection": "dev", "databases": ["RAW"]}])
    out, conns = pre.checks(s, True, facts(db_skipped=True, tools={"python": (3, 11, 4), "git": None, "hcl2": None,
                                                                   "clients": [("dev", "connector", None)]}))
    ids = [c["id"] for c in out]
    assert ids[:4] == ["python", "git", "hcl2", "db_client"]
    assert ids[-3:] == ["db", "samples", "target"]
    c = by_id(out)
    assert c["git"]["status"] == "fail" and c["hcl2"]["status"] == "warn"
    assert c["db"]["status"] == "warn" and "--skip-db" in c["db"]["found"]
    assert c["scope"]["found"].startswith("drafted now")
    assert conns == []


def test_a_missing_target_file_and_a_repository_out_of_scope_are_gaps():
    out, _ = pre.checks(scope(search_roots=["C:/repos"]), False,
                        facts(search_roots=["C:/repos"], prior_work=pw([group("legacy")]), target_exists=False))
    c = by_id(out)
    assert c["target"]["status"] == "warn" and c["target"]["found"] == "no TARGET.md"
    assert c["scope_gaps"]["status"] == "warn" and "legacy" in c["scope_gaps"]["found"]


def test_target_check_reads_the_repository_facts():
    t = {"target": {"repository": {"name": "target", "path": str(ROOT), "ref": "ABC-1-demo-modernisation-run"}}}
    s = scope(**t)
    assert pre.target_check(s, ROOT, "demo", {"exists": False})["status"] == "fail"
    assert pre.target_check(s, ROOT, "demo", {"exists": True, "git": False})["status"] == "warn"
    no_ref = {"exists": True, "git": True, "head": "main", "refs": {"ABC-1-demo-modernisation-run": False}, "files": []}
    assert "branch ABC-1-demo-modernisation-run not found" in pre.target_check(s, ROOT, "demo", no_ref)["found"]
    green = {**no_ref, "refs": {"ABC-1-demo-modernisation-run": True}, "files": ["README.md", ".gitignore"]}
    assert pre.target_check(s, ROOT, "demo", green)["found"].endswith("green field: no files yet")
    held = scope(target={"repository": {"status": "undecided"}})
    assert pre.target_check(held, ROOT, "demo", None)["status"] == "warn"


def test_a_repository_cannot_be_current_and_target():
    s = scope(repositories=[{"name": "target", "path": str(ROOT)}])
    assert pre.target_check(s, ROOT, "demo", None)["status"] == "fail"


def test_infra_check_on_a_checked_out_run_branch_of_a_current_repository():
    infra = {"name": "platform", "path": "C:/repos/platform", "ref": "run"}
    s = scope(repositories=[{"name": "platform", "path": "C:/repos/platform"}], target={"infrastructure": infra})
    f = {"exists": True, "git": True, "head": "run", "refs": {"run": True}, "files": ["main.tf"]}
    assert pre.infra_check(s, f)["status"] == "warn"
    assert pre.infra_check(s, {**f, "head": "main"})["found"].endswith("ASSESS reads its branch main as the current state")
    assert pre.infra_check(s, None, "fatal: repository not found")["status"] == "fail"
    assert pre.infra_check(scope(target={"infrastructure": {"status": "none"}}), None)["status"] == "ok"


# ---------------------------------------------------------------- the database, from probe results


def test_database_checks_from_probes():
    s = scope(databases=[{"connection": "a", "databases": ["RAW"]}, {"connection": "b"}, {"connection": "c"}, {"connection": "d"}])
    found = {"context": {"account": "ACC", "role": "viewer"}, "notes": [], "grants": ([], None),
             "sources": [{"source": "account_usage", "readable": True, "database": None}],
             "searches": [("object", "show objects", [{"name": "ACME_LOAD", "database_name": "RAW", "schema_name": "S", "kind": "TABLE"},
                                                      {"name": "OTHER", "database_name": "RAW"}], None),
                          ("stage", "show stages", [], "denied")]}
    conns, out = pre.database_checks(s, [found, {"refused": "role SYSADMIN refused"}, {"error": "timeout"}, {"context": None}])
    assert [c["ok"] for c in conns] == [True, False, False, False]
    assert conns[0]["objects"] == [{"kind": "table", "name": "RAW.S.ACME_LOAD", "rows": None, "created_on": "", "in_scope_db": True, "url": ""}]
    assert conns[0]["errors"] == ["show stages: denied"]
    c = by_id(out)
    assert c["db:a"]["status"] == "warn" and "1 objects name the seeds" in c["db:a"]["found"]
    assert c["role:a"]["status"] == "ok" and "role VIEWER" in c["role:a"]["found"]
    assert c["role:b"]["status"] == "fail"
    assert c["db:c"]["found"] == "timeout" and c["db:d"]["found"] == "no result"


def test_a_role_with_write_grants_fails():
    rows = [{"privilege": "OWNERSHIP", "granted_on": "TABLE", "name": "RAW.S.T"}]
    assert pre.role_check("a", "LOADER", rows, None, [])["status"] == "fail"
    assert pre.role_check("a", "LOADER", [], "denied", [])["status"] == "warn"


def offline_inventory(role="VIEWER") -> dict:
    inv = {CONTEXT_SQL: ([{"account": "ACC", "role": role}], None), pre.role_statement(role): ([], None)}
    for _, sql in pre.database_statements(["acme"]):
        inv[sql] = ([{"name": "ACME_STAGE", "database_name": "RAW", "schema_name": "S", "kind": "TABLE"}], None)
    return {" ".join(k.split()).lower(): v for k, v in inv.items()}


def test_db_checks_go_through_the_database_session():
    import preflight
    sent = []

    def connect(cfg, log):
        sess = session.open(cfg, log, offline=offline_inventory())
        real = sess.query
        sess.query = lambda sql: sent.append(sql) or real(sql)
        return sess
    s = scope(databases=[{"connection": "dev", "databases": ["RAW"]}])
    conns, out = preflight.db_checks(s, None, connect=connect)
    assert sent[0] == pre.role_statement("VIEWER")
    assert sent[-3:] == [sql for _, sql in pre.database_statements(["acme"])]
    assert conns[0]["ok"] and conns[0]["account"] == "ACC"
    assert [o["name"] for o in conns[0]["objects"]] == ["RAW.S.ACME_STAGE"]
    c = by_id(out)
    assert c["role:dev"]["status"] == "warn" and "offline" in c["role:dev"]["found"]     # an offline session is not checked
    assert c["sources:dev"]["status"] == "warn"                                           # the inventory has no source probes


def test_an_offline_session_with_no_context_is_no_result():
    import preflight
    conns, out = preflight.db_checks(scope(databases=[{"connection": "dev"}]), None,
                                     connect=lambda cfg, log: session.open(cfg, log, offline={}))
    assert conns[0]["errors"] == ["no result"] and out[0]["status"] == "fail"


# ---------------------------------------------------------------- SCOPE.yml edits


SCOPE_YML = """# The scope of the run.
system: demo
seeds:
  keywords: [acme]   # the seed words
repositories:
  - name: target
    path: C:/work/target
  - name: legacy
    path: C:/repos/legacy
"""


def test_repair_moves_the_workspace_to_the_target_and_keeps_the_comments():
    new, target, infra, notes = pre.repair_scope(SCOPE_YML, ROOT, "demo", ticket="ABC-12", infra="none",
                                                 root_git={"branch": "feature", "url": "https://github.com/o/target"})
    assert "# The scope of the run." in new and "# the seed words" in new
    assert target == {"style": "dbt", "name": "target", "url": "https://github.com/o/target", "path": "C:/work/target", "ref": "feature"}
    assert infra == {"status": "none"}
    assert "ticket: ABC-12" in new and "name: legacy" in new
    assert notes == []


def test_repair_without_a_ticket_or_infra_gives_notes(tmp_path, monkeypatch):
    _, _, infra, notes = pre.repair_scope(SCOPE_YML, Path("C:/elsewhere"), "demo")
    assert infra is None
    assert any("target repository" in n for n in notes)
    assert not any("ticket" in n for n in notes)                    # the default conventions do not require one
    (tmp_path / "pack").mkdir()
    (tmp_path / "pack" / "conventions.yml").write_text("ticket: {required: true}\n", encoding="utf-8")
    monkeypatch.setenv("PIPEWRIGHT_PACKS", str(tmp_path / "pack"))
    _, _, _, notes = pre.repair_scope(SCOPE_YML, Path("C:/elsewhere"), "demo")
    assert any("names no ticket key" in n and "--ticket <ABC-123>" in n for n in notes)


def test_repair_refuses_a_bad_ticket():
    with pytest.raises(pre.RepairError):
        pre.repair_scope(SCOPE_YML, ROOT, "demo", ticket="not a key")


def test_repair_gives_infra_through_its_entry():
    seen = []
    _, _, infra, _ = pre.repair_scope(SCOPE_YML, ROOT, "demo", ticket="ABC-12", infra="C:/repos/tf",
                                      infra_entry=lambda ref: seen.append(ref) or {"name": "tf", "path": "C:/repos/tf", "ref": ref})
    assert seen == ["ABC-12-demo-modernisation-run"] and infra["ref"] == seen[0]


def test_an_unknown_scope_form_is_an_edit_error():
    with pytest.raises(scopeedit.EditError):
        pre.repair_scope("repositories: [{name: target, path: C:/work/target}]\n", ROOT, "demo", ticket="ABC-12")


def test_source_status_is_added_once():
    assert pre.source_status_edit("x: 1\n", {}, "new").endswith("source_status: new\n")
    assert pre.source_status_edit("x: 1\n", {"source_status": "poc"}, "new") is None
    assert pre.source_status_edit("x: 1\n", {}, "other") is None


# ---------------------------------------------------------------- answers, conflicts and readiness


QUESTIONS = [{"id": "source_status", "header": "Source", "options": [{"key": "new", "label": "New source"}, {"key": "poc", "label": "Proof of concept"}]}]


def test_answer_items_and_choices():
    items = pre.answer_items(QUESTIONS, [{"id": "source_repo"}], {"source_status": "Proof of concept (Recommended)", "source_repo": " "})
    assert items == {"source_status": {"answer": "Proof of concept (Recommended)", "choice": "poc"}}
    assert pre.answer_items(QUESTIONS, [], {"source_status": "not sure"})["source_status"]["choice"] == "unknown"


def test_cross_check_finds_a_new_source_with_prior_code():
    pf = {"prior_work": pw([group("legacy")]), "database": []}
    out = pre.cross_check({"source_status": {"choice": "new"}}, pf, QUESTIONS)
    assert [c["severity"] for c in out] == ["conflict"]


def test_cross_check_notes_a_source_repository_on_another_branch():
    s = scope(repositories=[{"name": "legacy", "path": "C:/repos/legacy"}])
    answers = {"source_status": {"choice": "poc"}, "source_repo": {"answer": "legacy (Recommended)"}}
    pf = {"prior_work": pw([group("legacy", in_scope=True)]), "database": []}
    out = pre.cross_check(answers, pf, QUESTIONS, s, ROOT, {"legacy": ("feature", "main")})
    assert len(out) == 1 and out[0]["severity"] == "note" and "feature" in out[0]["text"]
    assert pre.cross_check(answers, pf, QUESTIONS, s, ROOT, {"legacy": ("main", "main")}) == []


def ready_pf(**status) -> dict:
    ids = ["python", "scope", "repositories", "target_repo", "target_infra", "ticket", "workspace_git", "git", "samples", "target"]
    return {"checks": [{"id": i, "title": i, "status": status.get(i, "ok")} for i in ids]}


ANSWERED = {"source_status": {"choice": "poc"}, "decision_owner": {"choice": "named"}, "landing_standards": {"choice": "known"}}


def test_readiness_all_ready():
    r = pre.readiness(ready_pf(), ANSWERED, [])
    assert {k: v["verdict"] for k, v in r.items()} == dict.fromkeys(["ASSESS", "MAP", "PLAN", "grill-me", "REPORT"], "ready")


def test_readiness_a_failed_scope_stops_every_step():
    r = pre.readiness(ready_pf(scope="fail"), ANSWERED, [])
    assert r["ASSESS"] == {"verdict": "not_ready", "why": ["scope"]}
    assert r["PLAN"]["why"] == ["ASSESS is not ready"] and r["grill-me"]["verdict"] == "not_ready"


def test_readiness_gaps_from_answers_conflicts_and_the_target_file():
    conflict = {"severity": "conflict", "text": "The answer says the source is new"}
    r = pre.readiness(ready_pf(target="warn", ticket="warn"), {"source_status": {"choice": "new"}}, [conflict])
    assert r["ASSESS"]["verdict"] == "gaps" and r["ASSESS"]["why"] == ["conflict: The answer says the source is new"]
    assert r["PLAN"]["verdict"] == "not_ready" and "no target file" in r["PLAN"]["why"]
    assert "no ticket for the commits" in r["grill-me"]["why"]
    assert r["REPORT"]["verdict"] == r["PLAN"]["verdict"]


def test_prefill_proposes_from_code_lines():
    import preflight
    lines = [("models/report.sql", 3, "-- the Power BI report reads this"), ("models/load.sql", 7, "merge into raw.s.t"),
             ("dbt_project.yml", 1, "database: RAW")]
    out = pre.prefill_proposals(lines, preflight.load_questions(), "legacy")
    assert out["consumers"]["text"].endswith(": Power BI") and out["consumers"]["evidence"][0]["path"] == "models/report.sql"
    assert out["change_history"]["option"] == "incremental"
    assert out["landing_standards"]["counts"] == {"RAW": 1}
    assert "source_delivery" not in out
