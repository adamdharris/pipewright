"""Run must give one answer for each rule: fired, addresses, valid, the first blocked phase and the Stale step."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runfolder import make_run_folder, toy_artefacts  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.run import BLOCKED, NEEDS_AGREEMENT, READY, TARGET, Run, fired, input_hashes, record_report  # noqa: E402

VALID = {"run.json": {"ok": True}, "claims.validation.json": {"valid": True}, "plan.validation.json": {"valid": True},
         "topology.target.json": {"nodes": [], "errors": []}, "coverage.json": {"summary": {"unaccounted": 0}}}


def finding(i, *checks):
    return {"id": i, "class": "FINDING", "statement": f"{i} is true.", "checks": list(checks)}


def test_a_finding_fires_when_any_check_fired_not_only_the_first():
    checks = {"c1": {"status": "pass"}, "c2": {"status": "fired"}}
    assert fired(finding("F-1", "c1", "c2"), checks)
    assert not fired(finding("F-2", "c1"), checks) and not fired(finding("F-3"), checks)


def test_only_a_finding_fires():
    checks = {"c1": {"status": "fired"}}
    assert not fired({"id": "A-1", "class": "ASSUMPTION", "checks": ["c1"]}, checks)
    assert not fired({"id": "U-1", "class": "UNKNOWN", "checks": ["c1"]}, checks)


def test_run_fired_reads_checks_json(tmp_path):
    a = toy_artefacts()
    a["claims.json"] = {"claims": [finding("F-1", "c1", "c2")]}
    a["checks.json"] = {"results": [{"check": "c1", "status": "pass"}, {"check": "c2", "status": "fired"}]}
    r = Run(make_run_folder(tmp_path, a))
    assert r.fired(r.claims["F-1"])


def test_addresses_and_touches_use_the_result_that_plan_recorded(tmp_path):
    a = toy_artefacts()
    item = a["plan.json"]["items"][0]
    item["findings"] = [{"claim": "F-1", "basis": ["stated", "entity"], "check_result": "fired"},
                        {"claim": "F-2", "basis": ["entity"], "check_result": "fired"},
                        {"claim": "F-3", "basis": ["stated"], "check_result": "pass"}]
    r = Run(make_run_folder(tmp_path, a))
    assert [f["claim"] for f in r.addresses(item)] == ["F-1"]
    assert [f["claim"] for f in r.touches(item)] == ["F-2"]
    assert r.addressed_by("F-1") == ["T-RAW-1"] and r.addressed_by("F-2") == [] and r.addressed_by("F-3") == []


def test_a_valid_run_has_no_problems(tmp_path):
    r = Run(make_run_folder(tmp_path, {**toy_artefacts(), **VALID}))
    assert r.problems == [] and r.valid


def test_a_failed_assess_is_not_valid_even_when_the_validations_pass(tmp_path):
    r = Run(make_run_folder(tmp_path, {**toy_artefacts(), **VALID, "run.json": {"ok": False}}))
    assert r.problems == ["ASSESS failed: see run.json"] and not r.valid


def test_each_problem_is_listed(tmp_path):
    r = Run(make_run_folder(tmp_path, {**toy_artefacts(), **VALID, "plan.validation.json": {"valid": False},
                                       "topology.target.json": {"errors": ["e1", "e2"]}, "coverage.json": {"summary": {"unaccounted": 3}}}))
    assert r.problems == ["plan.validation.json: not valid", "topology.target.json: 2 target errors", "coverage.json: 3 evidence records unaccounted"]


def test_a_missing_file_that_the_valid_rule_needs_is_a_problem(tmp_path):
    a = {**toy_artefacts(), **VALID}
    del a["plan.validation.json"], a["run.json"]
    r = Run(make_run_folder(tmp_path, a))
    assert r.problems == ["missing: run.json", "missing: plan.validation.json"]
    assert {"run.json", "plan.validation.json"} <= set(r.missing)


def test_a_missing_file_gives_an_empty_value_and_is_recorded(tmp_path):
    r = Run(make_run_folder(tmp_path, {}))
    assert r.claims == {} and r.items == {} and r.model["entities"] == [] and r.target == {}
    assert r.missing == ["claims.json", "plan.json", "model.json", "SCOPE.yml", "TARGET.yml"]   # in the order of first use


def test_the_target_file_is_the_one_that_scope_names(tmp_path):
    a = toy_artefacts()
    a["SCOPE.yml"] = "system: toy\ntarget:\n  file: TARGET.legislation.yml\n"
    a["TARGET.legislation.yml"] = "constraints:\n  - id: C-1\n    rule: Keep the keys.\n"
    r = Run(make_run_folder(tmp_path, a))
    assert r.target["constraints"][0]["id"] == "C-1"


def test_each_file_is_read_once(tmp_path):
    ws = make_run_folder(tmp_path)
    r = Run(ws)
    first = r.claims
    (ws.path("claims.json")).unlink()
    assert r.claims is first


def test_the_first_blocked_phase_has_its_decisions_in_item_order(tmp_path):
    a = toy_artefacts()
    a["plan.json"]["phases"] = [{"phase": 2, "title": "Raw layer"}, {"phase": 3, "title": "Serve"}]
    a["plan.json"]["decisions"] = [{"item": "T-RAW-2", "phase": 2, "phase_title": "Raw layer", "kind": "unknown", "text": "b"},
                                   {"item": "T-SRV-1", "phase": 3, "phase_title": "Serve", "kind": "decision", "text": "c"},
                                   {"item": "T-RAW-1", "phase": 2, "phase_title": "Raw layer", "kind": "conflict", "text": "a"}]
    b = Run(make_run_folder(tmp_path, a)).first_blocked
    assert (b.phase, b.title, [d["item"] for d in b.decisions]) == (2, "Raw layer", ["T-RAW-1", "T-RAW-2"])


def test_no_decisions_means_no_blocked_phase(tmp_path):
    assert Run(make_run_folder(tmp_path)).first_blocked is None


def test_fired_findings_and_their_counts(tmp_path):
    a = toy_artefacts()
    a["claims.json"] = {"claims": [finding("F-1", "c1"), finding("F-2", "c2"), finding("F-3", "c3"), finding("F-4", "c4")]}
    a["checks.json"] = {"results": [{"check": f"c{n}", "status": "fired"} for n in (1, 2, 3)] + [{"check": "c4", "status": "pass"}]}
    a["plan.json"]["items"][0]["findings"] = [{"claim": "F-1", "basis": ["stated"], "check_result": "fired"}]
    a["plan.json"]["findings_dispositioned"] = [{"claim": "F-2", "status": "accepted"}]
    a["plan.json"]["counts"] = {"findings_fired": 99}   # the record of PLAN; Run does not read it
    r = Run(make_run_folder(tmp_path, a))
    assert [c["id"] for c in r.fired_findings] == ["F-1", "F-2", "F-3"]
    assert r.finding_counts == {"fired": 3, "addressed": 1, "dispositioned": 1, "unaddressed": 1}
    assert r.disposition("F-2")["status"] == "accepted" and r.disposition("F-3") is None


def test_blocked_items_and_readiness_counts_read_what_plan_set(tmp_path):
    a = toy_artefacts()
    a["plan.json"]["items"].append({**a["plan.json"]["items"][0], "id": "T-RAW-2", "readiness": READY})
    r = Run(make_run_folder(tmp_path, a))
    assert [i["id"] for i in r.blocked_items] == ["T-RAW-1"]
    assert r.readiness_counts == {READY: 1, NEEDS_AGREEMENT: 0, BLOCKED: 1}


def test_plan_is_stale_when_assess_ran_again_or_the_target_changed(tmp_path):
    a = {**toy_artefacts(), "run.json": {"ok": True, "finished_at": "t2"}, "TARGET.yml": "items: []\n"}
    a["plan.json"]["inputs"] = {"assess_finished_at": "t1", "target_sha256": "old"}
    assert Run(make_run_folder(tmp_path, a)).plan_stale == ["TARGET.yml changed after PLAN", "ASSESS ran again after PLAN"]


def test_a_current_plan_is_not_stale(tmp_path):
    a = {**toy_artefacts(), "run.json": {"ok": True, "finished_at": "t1"}}
    a["plan.json"]["inputs"] = {"assess_finished_at": "t1"}
    assert Run(make_run_folder(tmp_path, a)).plan_stale == []


# ---------------------------------------------------------------- the artefacts: Run is the only reader and writer


def test_a_missing_artefact_gives_its_default_and_is_recorded(tmp_path):
    r = Run(make_run_folder(tmp_path, {}))
    assert r.read("repo_inventory.json") == [] and r.read("CRITIC.json") == {}
    assert r.missing == ["repo_inventory.json", "CRITIC.json"]
    r.read("CRITIC.json")["findings"] = ["x"]                            # a default is a new value for each run, not shared
    assert Run(make_run_folder(tmp_path / "b", {})).read("CRITIC.json") == {}


def test_require_names_the_missing_artefacts_and_the_steps_that_write_them(tmp_path):
    r = Run(make_run_folder(tmp_path, {"model.json": {}, "plan.json": {"items": []}}))
    with pytest.raises(SystemExit, match=r"missing artefacts: model.json, topology.current.json. Run ASSESS and MAP first."):
        r.require("model.json", "plan.json", "topology.current.json")   # an empty model.json counts as missing


def test_write_writes_the_file_and_the_readers_of_the_run_see_it(tmp_path):
    ws = make_run_folder(tmp_path, {})
    r = Run(ws)
    assert r.plan == {} and r.items == {} and "plan.json" in r.missing
    r.write("plan.json", {"items": [{"id": "T-1", "readiness": READY}]})
    assert list(r.items) == ["T-1"] and "plan.json" not in r.missing
    assert json.loads((ws.path("plan.json")).read_text(encoding="utf-8")) == {"items": [{"id": "T-1", "readiness": READY}]}
    assert list(Run(ws).items) == ["T-1"]


def test_an_artefact_that_is_not_in_the_table_is_refused(tmp_path):
    r = Run(make_run_folder(tmp_path, {}))
    with pytest.raises(KeyError):
        r.read("modle.json")
    with pytest.raises(KeyError):
        r.write("notes.json", {})
    assert not (r.dir / "notes.json").exists()


@pytest.mark.parametrize("name", ["preflight.json", "DECISION_REVIEWS.json", "conformance.json",
                                  "policy.lock.json", "shadow.json", "reviews/candidates.json", "debates/S-001/T-RAW-1.json",
                                  "debates/S-001/briefs/T-RAW-1.json"])
def test_command_artefacts_share_the_run_reader_and_writer(tmp_path, name):
    r = Run(make_run_folder(tmp_path, {}))
    assert r.read(name) == {} and name in r.missing
    r.write(name, {"value": 1})
    assert r.read(r.ws.file(name)) == {"value": 1} and name not in r.missing
    assert Run(r.ws).read(name) == {"value": 1}


def test_debate_lists_are_independent_and_removal_drops_the_kept_value(tmp_path):
    r = Run(make_run_folder(tmp_path, {}))
    name = "debates/S-001/constraints.json"
    assert r.read(name) == [] and r.read("debates/S-001/round.json") == []
    r.write(name, [{"item": "T-RAW-1"}])
    r.remove(name)
    assert r.read(name) == [] and name in r.missing
    assert not (r.ws.file(name)).exists()


def test_judged_debates_exclude_cases_briefs_and_other_session_files(tmp_path):
    r = Run(make_run_folder(tmp_path, {}))
    for name in ("T-RAW-2.json", "T-RAW-1.json", "T-RAW-1.checked.json",
                 "briefs/T-RAW-1.json", "T-RAW-1.A.json", "constraints.json"):
        r.write(f"debates/S-001/{name}", [] if name == "constraints.json" else {"file": name})
    r.write("debates/S-002/T-RAW-3.json", {"item": "T-RAW-3"})
    assert list(r.judged_debates("S-001")) == ["debates/S-001/T-RAW-1.json", "debates/S-001/T-RAW-2.json"]
    assert len(r.judged_debates()) == 3
    with pytest.raises(SystemExit, match="S-NNN"):
        r.judged_debates("../S-001")
    with pytest.raises(ValueError):
        r.write("../preflight.json", {})
    with pytest.raises(KeyError):
        r.write("debates/unknown/T-RAW-1.json", {})


def test_cardrun_writes_invalidate_both_inherited_and_own_properties(tmp_path):
    from explain import CardRun

    r = CardRun(make_run_folder(tmp_path))
    assert r.items["T-RAW-1"]["readiness"] == BLOCKED and r.cov == {}
    plan = {"items": [{"id": "T-RAW-2"}], "coverage": {"rows": [{"id": "obj:T", "status": "listed"}]}}
    r.write("plan.json", plan)
    assert list(r.items) == ["T-RAW-2"] and r.plan == plan
    assert r.cov == {"obj:T": {"id": "obj:T", "status": "listed"}}


def test_definition_writes_refresh_scope_target_path_and_target_on_the_same_run(tmp_path):
    r = Run(make_run_folder(tmp_path, {}))
    assert r.scope == {} and r.target == {}
    assert "SCOPE.yml" in r.missing and "TARGET.yml" in r.missing
    r.write_text("SCOPE.yml", "system: toy\ntarget: {file: proposal.yml}\n")
    r.write_text(TARGET, "# keep this comment\r\nitems: [{id: T-RAW-1}]\r\n")
    assert r.scope["system"] == "toy" and r.target_file.name == "proposal.yml"
    assert r.target["items"] == [{"id": "T-RAW-1"}]
    assert r.read_text(TARGET) == "# keep this comment\r\nitems: [{id: T-RAW-1}]\r\n"
    assert "SCOPE.yml" not in r.missing
    r.write_text(TARGET, "items: [{id: T-RAW-2}]\n")
    assert r.target["items"] == [{"id": "T-RAW-2"}]
    r.write_text("SCOPE.yml", "system: toy\ntarget: {file: other.yml}\n")
    assert r.target_file.name == "other.yml" and r.target == {}
    r.write_text(TARGET, "items: []\n")
    assert "other.yml" not in r.missing and r.target == {"items": []}


def test_text_and_parsed_target_readers_both_reject_duplicate_keys(tmp_path):
    r = Run(make_run_folder(tmp_path, {"TARGET.yml": "items: []\nitems: []\n"}))
    with pytest.raises(SystemExit, match="duplicate key"):
        r.target
    with pytest.raises(SystemExit, match="duplicate key"):
        r.read_text(TARGET)


def test_required_scope_keeps_the_preflight_error(tmp_path):
    r = Run(make_run_folder(tmp_path, {}))
    with pytest.raises(SystemExit, match="No scope file.*preflight"):
        r.require_scope()


# ---------------------------------------------------------------- Stale step: the hashes that each step recorded


def recorded(tmp_path, step, outputs):
    """A run where the step ran and recorded the hashes of its inputs, as the step writes them."""
    a = {**toy_artefacts(), "run.json": {"ok": True, "finished_at": "t1"}, "TARGET.yml": "items: []\n",
         "topology.current.json": {"nodes": [NODE], "edges": []}}
    ws = make_run_folder(tmp_path, a)
    for o in outputs:
        ws.path(o).parent.mkdir(parents=True, exist_ok=True)
        ws.path(o).write_text("{}", encoding="utf-8")
    if step == "report":
        for o in outputs:
            record_report(ws, o)
    else:
        f = {"map": "topology.target.json", "plan": "plan.json", "critic": "CRITIC.json"}[step]
        value = json.loads(ws.path(f).read_text(encoding="utf-8"))
        value["inputs"] = {"files": input_hashes(ws, step)}
        ws.path(f).write_text(json.dumps(value), encoding="utf-8")
    return ws


def test_a_step_that_did_not_run_is_not_stale(tmp_path):
    r = Run(make_run_folder(tmp_path, {"model.json": {}}))
    assert not r.ran("map") and r.stale("map") == [] and r.stale("report") == [] and r.stale("critic") == []


def test_new_file_times_do_not_make_a_step_stale_when_the_content_is_the_same(tmp_path):
    ws = recorded(tmp_path, "map", ["topology.target.json"])
    later = time.time() + 3600
    for f in ("model.json", "claims.json", "TARGET.yml"):            # a git checkout gives the inputs new times
        os.utime(ws.path(f), (later, later))
    r = Run(ws)
    assert r.ran("map") and r.stale("map") == []


def crlf(f):
    f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))


def test_new_line_ends_do_not_make_a_step_stale_when_the_content_is_the_same(tmp_path):
    # Catches: a git checkout with core.autocrlf that writes CRLF line ends and makes REPORT stale with no change.
    ws = make_run_folder(tmp_path, {**toy_artefacts(), "run.json": {"ok": True}})
    ws.file("TARGET.yml").write_bytes(b"items: []\n")                  # LF bytes, as the step read them
    ws.path("descriptions.generated.yml").write_bytes(b"a: 1\nb: 2\n")
    for o in ("REPORT.md", "html/index.html", "html/pipeline-map.html"):
        ws.path(o).write_text("x", encoding="utf-8")
        record_report(ws, o)
    for f in ("descriptions.generated.yml", "TARGET.yml"):
        crlf(ws.file(f))
    r = Run(ws)
    assert r.ran("report") and r.stale("report") == []


def test_a_changed_line_is_still_a_change_with_crlf_line_ends(tmp_path):
    # Catches: a hash that ignores more than the line ends, so a real change in a CRLF file is missed.
    ws = recorded(tmp_path, "map", ["topology.target.json"])
    crlf(ws.file("TARGET.yml"))
    ws.file("TARGET.yml").write_bytes(ws.file("TARGET.yml").read_bytes() + b"x: 1\r\n")
    assert Run(ws).stale("map") == ["TARGET.yml changed after MAP"]


def test_a_hash_recorded_from_the_bytes_before_this_rule_still_matches(tmp_path):
    # Catches: a hash change that makes every step stale once, for an input that was CRLF when the step recorded it.
    ws = recorded(tmp_path, "map", ["topology.target.json"])
    crlf(ws.file("TARGET.yml"))
    top = json.loads(ws.file("topology.target.json").read_text(encoding="utf-8"))
    top["inputs"] = {"files": input_hashes(ws, "map", raw=True)}   # as MAP recorded it before content_hash
    ws.file("topology.target.json").write_text(json.dumps(top), encoding="utf-8")
    assert Run(ws).stale("map") == []


def test_a_changed_input_makes_the_step_stale_even_with_an_older_file_time(tmp_path):
    ws = recorded(tmp_path, "map", ["topology.target.json"])
    (ws.path("claims.json")).write_text('{"claims": []}', encoding="utf-8")
    os.utime(ws.path("claims.json"), (1, 1))
    assert Run(ws).stale("map") == ["claims.json changed after MAP"]


def test_plan_names_each_input_that_changed(tmp_path):
    ws = recorded(tmp_path, "plan", [])
    assert Run(ws).stale("plan") == []
    (ws.path("run.json")).write_text('{"ok": true, "finished_at": "t2"}', encoding="utf-8")
    (ws.dir / "TARGET.yml").write_text("items: [x]\n", encoding="utf-8")
    assert Run(ws).plan_stale == ["run.json, TARGET.yml changed after PLAN"]


def test_critic_is_stale_after_plan_changes_but_plan_is_not_stale_after_critic(tmp_path):
    ws = recorded(tmp_path, "plan", [])
    (ws.path("CRITIC.json")).write_text(json.dumps({"inputs": {"files": input_hashes(ws, "critic")}, "findings": []}), encoding="utf-8")
    assert Run(ws).stale("critic") == []
    (ws.path("CRITIC.json")).write_text(json.dumps({"inputs": {"files": {"plan.json": "old"}}, "findings": [{"status": "kept"}]}), encoding="utf-8")
    r = Run(ws)
    assert r.stale("plan") == []                                         # CRITIC.json is not an input of PLAN: no cycle
    assert r.stale("critic") == ["plan.json, TARGET.yml changed after CRITIC"]


def test_each_report_output_has_its_own_record(tmp_path):
    outs = ["REPORT.md", "html/index.html", "html/pipeline-map.html"]
    ws = recorded(tmp_path, "report", outs)
    assert Run(ws).stale("report") == []
    (ws.path("plan.json")).write_text('{"items": []}', encoding="utf-8")
    record_report(ws, "REPORT.md")                                       # REPORT.md ran again; the two pages did not
    assert Run(ws).stale("report") == ["plan.json changed after REPORT"]
    record_report(ws, "html/index.html")
    record_report(ws, "html/pipeline-map.html")
    assert Run(ws).stale("report") == []


def test_review_writes_make_report_stale_and_target_edits_make_plan_and_critic_stale(tmp_path):
    ws = recorded(tmp_path, "report", ["REPORT.md", "html/index.html", "html/pipeline-map.html"])
    r = Run(ws)
    assert r.stale("report") == []
    r.write("DECISION_REVIEWS.json", {"reviews": {"T-RAW-1": {"verdict": "proposed"}}})
    assert r.stale("report") == ["DECISION_REVIEWS.json changed after REPORT"]
    r.write("plan.json", {"inputs": {"files": input_hashes(ws, "plan")}})
    r.write("CRITIC.json", {"inputs": {"files": input_hashes(ws, "critic")}, "findings": []})
    assert r.stale("plan") == [] and r.stale("critic") == []
    r.write_text(TARGET, "items: [{id: T-RAW-1, status: decided}]\n")
    assert r.stale("plan") == ["TARGET.yml changed after PLAN"]
    assert r.stale("critic") == ["TARGET.yml changed after CRITIC"]


def test_an_output_without_a_record_falls_back_to_file_times(tmp_path):
    ws = recorded(tmp_path, "map", ["topology.target.json"])
    tv = json.loads((ws.path("topology.target.json")).read_text(encoding="utf-8"))
    tv.pop("inputs")
    (ws.path("topology.target.json")).write_text(json.dumps(tv), encoding="utf-8")
    for f in ("topology.current.json", "topology.target.json"):
        os.utime(ws.path(f), (1000, 1000))
    for f in ("claims.json", "TARGET.yml"):
        os.utime(ws.path(f), (500, 500))
    os.utime(ws.path("model.json"), (2000, 2000))
    assert Run(ws).stale("map") == ["model.json changed after MAP (file times: this MAP recorded no hashes)"]


NODE = {"id": "obj:DB.RAW.T", "type": "table", "layer": "raw", "layer_basis": "written by a load operation", "group": "DB.RAW"}


def test_the_lineage_view_is_read_and_a_missing_one_is_recorded(tmp_path):
    view = {"layers": ["raw", "other"], "nodes": [NODE], "edges": []}
    assert Run(make_run_folder(tmp_path / "a", {"topology.current.json": view})).lineage == view
    r = Run(make_run_folder(tmp_path / "b", {}))
    assert r.lineage == {"nodes": [], "edges": [], "layers": []} and "topology.current.json" in r.missing
    assert r.map_stale == []                                             # MAP did not run: status says "not run"


def test_a_lineage_view_from_an_older_map_makes_map_stale_but_the_run_stays_valid(tmp_path):
    old = {**NODE, "group": None}
    r = Run(make_run_folder(tmp_path / "old", {**toy_artefacts(), **VALID, "topology.current.json": {"nodes": [old], "edges": []}}))
    assert r.map_stale == ["topology.current.json is from an older MAP: run MAP again"]
    assert r.valid                                                       # a stale step is not an invalid run (GLOSSARY.md)
    no_layer = {k: v for k, v in NODE.items() if k != "layer"}
    assert Run(make_run_folder(tmp_path / "nl", {"topology.current.json": {"nodes": [no_layer]}})).map_stale
    assert Run(make_run_folder(tmp_path / "ok", {"topology.current.json": {"nodes": [NODE]}})).map_stale == []
