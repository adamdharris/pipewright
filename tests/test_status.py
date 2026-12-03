"""status must find each stale step from what the steps recorded, and must not call a step stale on a guess."""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import status as st  # noqa: E402
from pipewright.core import Workspace, layout_path  # noqa: E402
from pipewright.gitread import GitResult  # noqa: E402
from pipewright.run import input_hashes, record_report  # noqa: E402
from modernise import stale_steps  # noqa: E402

SCOPE = "system: t\ntitle: Toy\nseeds: {keywords: [x]}\n"


def h(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def write(p, text, t):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))       # bytes: on Windows, write_text adds CR, and the hash would differ
    os.utime(p, (t, t))


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "git", lambda repo, *a: "p1")                       # the plugin commit
    monkeypatch.setattr(st, "git_run", lambda repo, *a: GitResult(True, "", ""))
    d = tmp_path / ".modernise" / "analysis" / "t"
    write(d / "SCOPE.yml", SCOPE, 1000)
    write(d / "TARGET.yml", "items: []\n", 1000)
    run = {"ok": True, "finished_at": "2026-10-23T10:00:00", "scope_sha256": h(SCOPE), "seeds": {"keywords": ["x"]},
           "search_roots": [], "repositories": [], "database": {"connections": [], "databases": []}, "tools": {"plugin_git": "p1"},
           "scripts": [{"script": "discover_repos", "status": "ok"}]}
    write(d / layout_path("run.json"), json.dumps(run), 2000)
    write(d / layout_path("model.json"), "{}", 2000)
    for f in ("topology.current.json", "topology.target.json"):
        write(d / layout_path(f), "{}", 3000)
    plan = {"inputs": {"target_sha256": h("items: []\n"), "assess_finished_at": "2026-10-23T10:00:00", "plan_plugin_git": "p1"},
            "decisions": [], "phases": []}
    write(d / layout_path("plan.json"), json.dumps(plan), 4000)
    write(d / layout_path("plan.validation.json"), json.dumps({"valid": True}), 4000)
    for f in ("REPORT.md", "html/index.html", "html/pipeline-map.html"):
        write(d / layout_path(f), "x", 5000)
    return Workspace(tmp_path, "t")


def states(ws):
    return {s["step"]: s["state"] for s in st.status(ws)["steps"]}


def test_a_fresh_run_is_ok(ws):
    out = st.status(ws)
    assert states(ws) == {"assess": "ok", "map": "ok", "plan": "ok", "report": "ok"}
    assert out["notes"] == [] and out["next"].startswith("No decision blocks the plan")


def test_a_lineage_view_from_an_older_map_makes_map_and_the_steps_after_it_stale(ws):
    old = {"nodes": [{"id": "op:load", "type": "operation", "layer": None}], "edges": []}
    write(ws.path("topology.current.json"), json.dumps(old), 3000)       # the same time: only the content is older
    out = st.status(ws)
    assert states(ws) == {"assess": "ok", "map": "stale", "plan": "stale", "report": "stale"}
    assert out["steps"][1]["why"] == ["topology.current.json is from an older MAP: run MAP again"]


def test_a_changed_target_makes_map_plan_and_report_stale(ws):
    write(ws.dir / "TARGET.yml", "items: [x]\n", 6000)
    out = st.status(ws)
    assert states(ws) == {"assess": "ok", "map": "stale", "plan": "stale", "report": "stale"}
    assert "TARGET.yml changed after PLAN" in out["steps"][2]["why"]
    assert "from MAP" in out["next"] and "--stale" in out["next"]
    assert [s for s, _ in stale_steps(out)][:2] == ["MAP", "PLAN"]


def record_hashes(ws):
    """The steps record the hash of each input, as MAP, PLAN and REPORT write them now."""
    for f, step in (("topology.target.json", "map"), ("plan.json", "plan")):
        value = json.loads(ws.path(f).read_text(encoding="utf-8"))
        value.setdefault("inputs", {})["files"] = input_hashes(ws, step)
        write(ws.path(f), json.dumps(value), {"map": 3000, "plan": 4000}[step])
    for o in ("REPORT.md", "html/index.html", "html/pipeline-map.html"):
        record_report(ws, o)


def test_a_git_checkout_does_not_make_a_step_stale_when_the_steps_recorded_hashes(ws):
    record_hashes(ws)
    for f in ("model.json", "TARGET.yml", "plan.json", "SCOPE.yml", "run.json"):   # a checkout: new times, the same content
        os.utime(ws.path(f), (9000, 9000))
    assert states(ws) == {"assess": "ok", "map": "ok", "plan": "ok", "report": "ok"}
    write(ws.dir / "TARGET.yml", "items: [x]\n", 100)                              # a change, with an old time
    out = st.status(ws)
    assert states(ws) == {"assess": "ok", "map": "stale", "plan": "stale", "report": "stale"}
    assert out["steps"][1]["why"] == ["TARGET.yml changed after MAP"]


def test_a_scope_change_outside_the_recorded_keys_is_for_a_person(ws):
    write(ws.dir / "SCOPE.yml", SCOPE + "report_limitations: []\n", 500)
    out = st.status(ws)
    assert states(ws) == {"assess": "check", "map": "ok", "plan": "ok", "report": "ok"}
    assert out["next"].startswith("A person decides") and stale_steps(out) == []


def test_a_scope_change_in_a_recorded_key_makes_everything_stale(ws):
    write(ws.dir / "SCOPE.yml", SCOPE.replace("[x]", "[x, y]"), 500)
    out = st.status(ws)
    assert states(ws) == {"assess": "stale", "map": "stale", "plan": "stale", "report": "stale"}
    assert out["steps"][0]["why"] == ["SCOPE.yml changed after ASSESS: seeds"]
    assert out["steps"][1]["why"] == ["ASSESS is stale"] and "ASSESS queries the database" in out["next"]


def test_a_repository_that_moved_makes_assess_stale(ws, monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    scope = SCOPE + f"repositories:\n  - {{name: r, path: '{repo.as_posix()}'}}\n"
    write(ws.dir / "SCOPE.yml", scope, 500)
    run = json.loads((ws.path("run.json")).read_text(encoding="utf-8"))
    run.update(scope_sha256=h(scope), repositories=[{"name": "r", "path": str(repo), "head": "aaa", "status": "clean"}])
    write(ws.path("run.json"), json.dumps(run), 2000)
    monkeypatch.setattr(st, "repo_now", lambda p: ("bbb", "clean"))
    assert st.status(ws)["steps"][0]["why"] == ["repository r moved from aaa to bbb"]
    monkeypatch.setattr(st, "repo_now", lambda p: ("aaa", "dirty"))
    assert st.status(ws)["steps"][0] == {"step": "assess", "state": "check", "last_run": "2026-10-23 10:00",
                                         "why": ["repository r has uncommitted changes now"]}


def test_a_missing_step_and_the_old_run_json_key(ws):
    (ws.path("plan.json")).unlink()
    run = json.loads((ws.path("run.json")).read_text(encoding="utf-8"))
    run.pop("scripts")
    run["steps"] = [{"step": "discover_repos", "status": "ok", "stderr": ["UnicodeDecodeError"]}]   # a run.json before 23 Oct 2026
    write(ws.path("run.json"), json.dumps(run), 2000)
    out = st.status(ws)
    assert states(ws) == {"assess": "check", "map": "ok", "plan": "not run", "report": "stale"}
    assert "diagnostic errors in discover_repos" in out["steps"][0]["why"][0]
    assert [s for s, _ in stale_steps(out)] == ["PLAN", "PLAN", "REPORT", "REPORT", "REPORT"]


def test_no_scope_points_to_the_preflight(tmp_path, monkeypatch):
    (tmp_path / ".modernise" / "analysis" / "new").mkdir(parents=True)
    out = st.status(Workspace(tmp_path, "new"))
    assert out["steps"] == [] and "preflight" in out["next"]


def with_database(ws, scope_role, run_role):
    scope = SCOPE + "databases:\n  - {connection: c, databases: [DB]" + (f", role: {scope_role}" if scope_role else "") + "}\n"
    write(ws.dir / "SCOPE.yml", scope, 500)
    run = json.loads((ws.path("run.json")).read_text(encoding="utf-8"))
    run.update(scope_sha256=h(scope), database={"connections": ["c"], "databases": ["DB"], "role": run_role})
    write(ws.path("run.json"), json.dumps(run), 2000)


def test_a_run_with_another_role_than_the_scope_names_is_stale(ws):
    with_database(ws, "ACCOUNT_VIEWER_ROLE", "DEV_ETL_ROLE")
    out = st.status(ws)
    assert out["steps"][0]["state"] == "stale"
    assert out["steps"][0]["why"][0].startswith("ASSESS ran with role DEV_ETL_ROLE, but SCOPE.yml names ACCOUNT_VIEWER_ROLE")
    with_database(ws, "account_viewer_role", "ACCOUNT_VIEWER_ROLE")
    assert st.status(ws)["steps"][0]["state"] == "ok"


def test_an_admin_run_is_for_a_person_and_a_missing_scope_role_is_a_note(ws):
    with_database(ws, None, "ACCOUNTADMIN")
    out = st.status(ws)
    assert out["steps"][0]["state"] == "check" and out["steps"][0]["why"] == ["ASSESS ran with the admin role ACCOUNTADMIN"]
    assert any(n.startswith("SCOPE.yml names no assessment role. ASSESS used ACCOUNTADMIN") for n in out["notes"])


def test_status_shows_critic_not_run_and_stale_after_plan_changes(ws):
    """status.py says that the critic is not run when CRITIC.json is missing, and stale after plan.json changes."""
    # 1. No CRITIC.json: not run
    out = st.status(ws)
    assert out["critic"]["state"] == "not run"
    assert "Critic: not run." in st.text_of(out)

    # 2. Matching CRITIC.json: current with counts
    psha = h((ws.path("plan.json")).read_text())
    tsha = h((ws.dir / "TARGET.yml").read_text())
    critic_content = {
        "system": "t",
        "inputs": {"plan_sha": psha, "target_sha": tsha},
        "findings": [{"status": "kept"}, {"status": "split"}]
    }
    write(ws.path("CRITIC.json"), json.dumps(critic_content), 4500)
    out = st.status(ws)
    assert out["critic"]["state"] == "current"
    assert out["critic"]["counts"] == {"kept": 1, "split": 1}
    assert "Critic: current (1 kept, 1 split)." in st.text_of(out)

    # 3. plan.json changes: stale
    write(ws.path("plan.json"), json.dumps({"inputs": {}, "decisions": [], "changed": True}), 5500)
    out = st.status(ws)
    assert out["critic"]["state"] == "stale"
    assert "plan.json changed after CRITIC" in out["critic"]["why"]
    assert "Critic: stale (plan.json changed after CRITIC)." in st.text_of(out)
