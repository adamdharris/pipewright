"""Tests for plan critic subcommands and records (Ticket 2, slice 2b).

Verifies criteria 2, 3, 4, 5, 9, decide transitions, and render closing line.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import critic  # noqa: E402
from pipewright.core import Workspace, layout_path  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "critic"


def _make_ws(tmp_path: Path, system: str = "critic") -> Workspace:
    """Create a workspace and copy fixture files into its run folder."""
    ws = Workspace(tmp_path, system)
    ws.dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(FIXTURES, ws.dir, dirs_exist_ok=True)
    rf = ws.dir / "routes.json"
    if rf.exists():
        rf.unlink()
    return ws


@pytest.fixture
def patch_routes(monkeypatch):
    """Patch critic._load_routes with fixture routes data."""
    routes_data = json.loads((FIXTURES / "routes.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(critic, "_load_routes", lambda ws, scope: (routes_data, []))


def test_acceptance_criterion_2_target_item_critic_link_marks_finding_tracked(tmp_path, capsys, patch_routes):
    """Catch when a target item critic link does not mark the finding tracked."""
    ws = _make_ws(tmp_path)
    finding_1_id = "CF-late-files-363fd4"

    # Add critic link to T-LOAD-1 in TARGET.yml
    target_path = ws.dir / "TARGET.yml"
    target = yaml.safe_load(target_path.read_text(encoding="utf-8"))
    for item in target.get("items", []):
        if item.get("id") == "T-LOAD-1":
            item["critic"] = [finding_1_id]
    target_path.write_text(yaml.safe_dump(target), encoding="utf-8")

    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()

    critic_data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f1 = next(f for f in critic_data["findings"] if f["id"] == finding_1_id)
    assert f1["status"] == "tracked"
    assert f1["tracked_by"] == "T-LOAD-1"


def test_acceptance_criterion_3_same_inputs_give_same_finding_ids(tmp_path, capsys, patch_routes):
    """Catch when finding identifiers change across runs with identical inputs."""
    ws1, ws2 = _make_ws(tmp_path / "run1"), _make_ws(tmp_path / "run2")
    critic.main(["pack", "critic", "--workspace", str(tmp_path / "run1")])
    capsys.readouterr()
    critic.main(["pack", "critic", "--workspace", str(tmp_path / "run2")])
    capsys.readouterr()
    data1 = json.loads((ws1.path("CRITIC.json")).read_text(encoding="utf-8"))
    data2 = json.loads((ws2.path("CRITIC.json")).read_text(encoding="utf-8"))
    assert [f["id"] for f in data1["findings"]] == [f["id"] for f in data2["findings"]]
    assert len(data1["findings"]) == 4


def test_acceptance_criterion_4_duplicate_dedup_keys_produce_single_finding(tmp_path):
    """Catch when findings with identical deduplication keys create duplicate entries."""
    ws = _make_ws(tmp_path)
    findings_file = tmp_path / "finder_findings.json"
    duplicates = [
        {"lens": "cost", "probe": None, "title": "Full reload", "items": ["T-SRV-1"], "severity": "medium",
         "what": "Daily reload", "where": "TARGET.yml", "why": "First finding explanation.", "change": "Use merge.", "evidence": ["TARGET.yml"]},
        {"lens": "cost", "probe": None, "title": "Full reload", "items": ["T-SRV-1"], "severity": "low",
         "what": "Duplicate key", "where": "TARGET.yml", "why": "Second finding must lose.", "change": "Alt change.", "evidence": ["TARGET.yml"]},
    ]
    findings_file.write_text(json.dumps(duplicates), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--findings", str(findings_file)])
    cost_findings = [f for f in json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))["findings"] if f["lens"] == "cost"]
    assert len(cost_findings) == 1 and cost_findings[0]["severity"] == "medium" and cost_findings[0]["why"] == "First finding explanation."


def test_acceptance_criterion_5_refuter_verdicts_applied_correctly(tmp_path, capsys, patch_routes):
    """Catch when refuter verdicts do not follow outcome rules for blocker and high findings."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    verdicts = [
        {"id": "CF-cut-over-3ddba8", "real": True, "reason": "Confirmed unknown writer", "severity": "blocker"},
        {"id": "CF-late-files-363fd4", "real": False, "reason": "Already tracked", "tracked_by": "T-LOAD-3"},
        {"id": "CF-orchestration-3cb9e1", "real": False, "reason": "Out of scope per decision"},
    ]
    verdicts_file = tmp_path / "verdicts.json"
    verdicts_file.write_text(json.dumps(verdicts), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(verdicts_file)])
    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in data["findings"]}
    assert by_id["CF-cut-over-3ddba8"]["status"] == "kept" and by_id["CF-cut-over-3ddba8"]["severity"] == "blocker"
    assert by_id["CF-late-files-363fd4"]["status"] == "tracked" and by_id["CF-late-files-363fd4"]["tracked_by"] == "T-LOAD-3"
    assert by_id["CF-orchestration-3cb9e1"]["status"] == "split"
    assert by_id["CF-reconciliation-d02ba4"]["status"] == "unverified" and by_id["CF-reconciliation-d02ba4"]["severity"] == "high"
    assert by_id["CF-reconciliation-d02ba4"]["refuter"] == {"real": None, "reason": "No refuter verdict.", "severity": "high"}


def test_a_second_round_of_verdicts_keeps_the_verdicts_of_the_first_round(tmp_path, capsys, patch_routes):
    """Catch when record --verdicts resets the findings that an earlier round settled to unverified."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    first = [{"id": "CF-cut-over-3ddba8", "real": True, "reason": "Confirmed", "severity": "blocker"},
             {"id": "CF-late-files-363fd4", "real": False, "reason": "Tracked", "tracked_by": "T-LOAD-3"},
             {"id": "CF-orchestration-3cb9e1", "real": False, "reason": "Out of scope"}]
    vf = tmp_path / "v1.json"
    vf.write_text(json.dumps(first), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(vf)])
    before = {f["id"]: f for f in json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))["findings"]}
    ff = tmp_path / "new.json"
    ff.write_text(json.dumps([{"lens": "cost", "items": ["T-SRV-1"], "severity": "high", "what": "New gap", "where": "x",
                               "why": "y", "change": "z", "evidence": ["x"]}]), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--findings", str(ff)])
    new_id = critic.finding_id({"lens": "cost", "items": ["T-SRV-1"], "what": "New gap"})
    vf.write_text(json.dumps([{"id": new_id, "real": True, "reason": "Real"}]), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(vf)])
    after = {f["id"]: f for f in json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))["findings"]}
    for fid in ("CF-cut-over-3ddba8", "CF-late-files-363fd4", "CF-orchestration-3cb9e1", "CF-reconciliation-d02ba4"):
        assert after[fid]["status"] == before[fid]["status"], fid
        assert after[fid]["refuter"] == before[fid]["refuter"], fid
    assert after["CF-late-files-363fd4"]["tracked_by"] == "T-LOAD-3"
    assert after[new_id]["status"] == "kept"


def test_acceptance_criterion_9_subcommands_write_only_critic_files(tmp_path, capsys, patch_routes):
    """Catch when critic subcommands modify or create files other than CRITIC.json and CRITIC.md."""
    ws = _make_ws(tmp_path)
    snap = lambda: {p.relative_to(ws.dir): p.read_bytes() for p in ws.dir.rglob("*") if p.is_file()}
    initial = snap()
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    ffile = tmp_path / "findings.json"
    ffile.write_text(json.dumps([{"lens": "least-privilege", "probe": None, "title": "Role grants",
                                  "items": ["T-RAW-1"], "severity": "high", "what": "Wide", "where": "TARGET.yml",
                                  "why": "Risk", "change": "Restrict"}]), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--findings", str(ffile)])
    critic.main(["decide", "critic", "CF-late-files-363fd4", "--verdict", "keep", "--by", "Tester", "--workspace", str(tmp_path)])
    assert set(snap().keys()) - set(initial.keys()) == {Path(layout_path("CRITIC.json"))}
    critic.main(["render", "critic", "--workspace", str(tmp_path)])
    assert set(snap().keys()) - set(initial.keys()) == {Path(layout_path("CRITIC.json")), Path("CRITIC.md")}
    for rel, content in initial.items():
        assert snap()[rel] == content


def test_decide_transitions(tmp_path, capsys, patch_routes):
    """Catch when human decisions do not set correct statuses or reject missing items."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()

    critic.main(["decide", "critic", "CF-late-files-363fd4", "--verdict", "keep", "--by", "Alex", "--workspace", str(tmp_path)])
    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f1 = next(f for f in data["findings"] if f["id"] == "CF-late-files-363fd4")
    assert f1["status"] == "kept" and f1["decision"]["by"] == "Alex" and f1["decision"]["verdict"] == "keep"

    critic.main(["decide", "critic", "CF-cut-over-3ddba8", "--verdict", "drop", "--by", "Alex", "--workspace", str(tmp_path)])
    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    assert next(f for f in data["findings"] if f["id"] == "CF-cut-over-3ddba8")["status"] == "dropped"

    critic.main(["decide", "critic", "CF-orchestration-3cb9e1", "--verdict", "park", "--by", "Alex", "--workspace", str(tmp_path)])
    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    assert next(f for f in data["findings"] if f["id"] == "CF-orchestration-3cb9e1")["status"] == "parked"

    critic.main(["decide", "critic", "CF-reconciliation-d02ba4", "--verdict", "tracked", "--by", "Alex", "--item", "T-RAW-1", "--workspace", str(tmp_path)])
    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f4 = next(f for f in data["findings"] if f["id"] == "CF-reconciliation-d02ba4")
    assert f4["status"] == "tracked" and f4["tracked_by"] == "T-RAW-1"

    with pytest.raises(SystemExit, match="--item is required"):
        critic.main(["decide", "critic", "CF-late-files-363fd4", "--verdict", "tracked", "--by", "Alex", "--workspace", str(tmp_path)])


def test_render_contains_closing_sentence(tmp_path, capsys, patch_routes):
    """Catch when the rendered report misses the closing sentence or summary counts."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()

    # Case A: no kept finding
    critic.main(["render", "critic", "--workspace", str(tmp_path)])
    text_none = (ws.dir / "CRITIC.md").read_text(encoding="utf-8")
    assert "## Summary" in text_none and "| kept | 0 |" in text_none and text_none.strip().endswith("No finding is kept.")

    # Case B: with a kept finding
    critic.main(["decide", "critic", "CF-late-files-363fd4", "--verdict", "keep", "--by", "Alex", "--workspace", str(tmp_path)])
    critic.main(["render", "critic", "--workspace", str(tmp_path)])
    text_kept = (ws.dir / "CRITIC.md").read_text(encoding="utf-8")
    assert "| kept | 1 |" in text_kept
    assert "If I could only change one thing, it would be Add raw table routing for unrouted landing paths." in text_kept
    assert text_kept.strip().endswith("If I could only change one thing, it would be Add raw table routing for unrouted landing paths.")


def test_verdict_rejected_for_medium_or_low_finding(tmp_path):
    """Catch when a refuter verdict is accepted for a medium or low finding."""
    ws = _make_ws(tmp_path)
    finder_file = tmp_path / "findings.json"
    finder_file.write_text(json.dumps([{
        "lens": "cost", "probe": None, "title": "Reload cost", "items": ["T-SRV-1"], "severity": "medium",
        "what": "Costly reload", "where": "TARGET.yml", "why": "Cost", "change": "Reduce rate",
    }]), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--findings", str(finder_file)])

    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    med_id = data["findings"][0]["id"]
    verdicts_file = tmp_path / "verdicts.json"
    verdicts_file.write_text(json.dumps([{"id": med_id, "real": True, "reason": "Real"}]), encoding="utf-8")

    with pytest.raises(SystemExit, match="refuter does not run on medium or low findings"):
        critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(verdicts_file)])


def test_kept_finding_with_adjusted_severity_keeps_severity_after_second_pack(tmp_path, capsys, patch_routes):
    """Catch when a second pack resets a refuter-adjusted severity back to probe default."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    vfile = tmp_path / "verdicts.json"
    vfile.write_text(json.dumps([{"id": "CF-cut-over-3ddba8", "real": True, "reason": "Confirmed", "severity": "blocker"}]), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(vfile)])
    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    assert next(f for f in data["findings"] if f["id"] == "CF-cut-over-3ddba8")["severity"] == "blocker"
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    data_after = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f_after = next(f for f in data_after["findings"] if f["id"] == "CF-cut-over-3ddba8")
    assert f_after["status"] == "kept" and f_after["severity"] == "blocker"


def test_pack_with_dryrun_trace_without_current_topology_detects_unrouted_path(tmp_path, capsys):
    """Catch when pack fails to route landing paths without topology.current.json."""
    ws = _make_ws(tmp_path)
    assert not (ws.path("topology.current.json")).exists()

    repo_dir = tmp_path / "repo"
    dryrun_fixtures = Path(__file__).resolve().parent / "fixtures" / "dryrun"
    for f, d in [("load_raw.sql", "macros/load"), ("dbt_project.yml", ""), ("_legislation__sources.yml", "models/source/legislation")]:
        (repo_dir / d).mkdir(parents=True, exist_ok=True)
        shutil.copy(dryrun_fixtures / f, repo_dir / d / f)

    landing_paths = ["reference/inforce/act-1994-001.xml", "act-1994-001/2026-10-27/history/act-1994-001.xml",
                     "rss/epub/epub_20261027_011000.xml", "act-1994-001/2026-10-27/act-1994-001.xml"]
    scope_content = {
        "repositories": [{"name": "legislation-dbt", "path": str(repo_dir)}],
        "traces": [{
            "id": "inforce-version", "name": "A new version of an instrument in force",
            "tables": ["RAW_DB.LEGISLATION.INFORCE_XML"], "target": "tn-raw",
            "dry_run": {
                "component": "tn-load", "macro": "legislation-dbt:macros/load/load_raw.sql",
                "vars": "legislation-dbt:dbt_project.yml",
                "sources": ["legislation-dbt:models/source/legislation/_legislation__sources.yml"],
                "call": "load_raw()", "landing": "s3://example-legislation-landing/legislation/",
                "stop_at": "raw", "now": "2026-10-27T14:30:00+10:00", "landing_paths": landing_paths,
            },
        }],
    }
    (ws.dir / "SCOPE.yml").write_text(yaml.safe_dump(scope_content), encoding="utf-8")

    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()

    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f = next(f for f in data["findings"] if f.get("probe") == "P-LAND-UNROUTED")
    assert "act-1994-001/2026-10-27/act-1994-001.xml" in f["what"]
    assert f["lens"] == "late-files" and f["severity"] == "high" and f["items"] == ["T-LOAD-1"]


def test_route_loading_exception_logs_warning_and_records_route_error(tmp_path, monkeypatch, capsys):
    """Catch when a route loading failure does not report warning or error in pack."""
    ws = _make_ws(tmp_path)
    (ws.dir / "SCOPE.yml").write_text("traces: [{dry_run: {macro: 'bad'}}]", encoding="utf-8")
    monkeypatch.setattr(critic.trace, "traces", lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("boom")))

    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    captured = capsys.readouterr()
    assert "Warning: route loading failed: boom" in captured.err
    pack_data = json.loads(captured.out)
    assert pack_data.get("route_errors") == ["boom"]


def test_self_tracked_finding_on_ready_item_becomes_split_with_note(tmp_path, capsys, patch_routes):
    """A self-tracked finding disappears when a ready item claims to track it."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    verdicts = [{"id": "CF-late-files-363fd4", "real": False, "reason": "Self-tracked attempt", "tracked_by": "T-LOAD-1"}]
    vfile = tmp_path / "verdicts.json"
    vfile.write_text(json.dumps(verdicts), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(vfile)])

    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f = next(x for x in data["findings"] if x["id"] == "CF-late-files-363fd4")
    assert f["status"] == "split"
    assert f.get("tracked_by") is None
    assert f["refuter"]["real"] is False
    assert f["refuter"]["note"] == "Self-tracked: a ready item does not track its own gap. A person decides."


def test_self_tracked_verdict_when_plan_json_is_missing_keeps_tracked_status(tmp_path, capsys, patch_routes):
    """Missing plan.json preserves default tracking behaviour."""
    ws = _make_ws(tmp_path)
    (ws.path("plan.json")).unlink()
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    verdicts = [{"id": "CF-late-files-363fd4", "real": False, "reason": "Self-tracked attempt", "tracked_by": "T-LOAD-1"}]
    vfile = tmp_path / "verdicts.json"
    vfile.write_text(json.dumps(verdicts), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(vfile)])

    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f = next(x for x in data["findings"] if x["id"] == "CF-late-files-363fd4")
    assert f["status"] == "tracked"
    assert f["tracked_by"] == "T-LOAD-1"


def test_self_tracked_finding_on_blocked_item_becomes_tracked(tmp_path, capsys, patch_routes):
    """An open item cannot track its own gap."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    finder_file = tmp_path / "findings.json"
    finder_file.write_text(json.dumps([{
        "lens": "orchestration", "probe": None, "title": "Orchestration gap", "items": ["T-ORC-1"],
        "severity": "high", "what": "No scheduler", "where": "TARGET.yml", "why": "Risk",
        "change": "Add scheduler", "evidence": ["TARGET.yml"]
    }]), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--findings", str(finder_file)])

    data_packed = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    fid = next(x["id"] for x in data_packed["findings"] if x.get("items") == ["T-ORC-1"])

    verdicts = [{"id": fid, "real": False, "reason": "Tracked by open item", "tracked_by": "T-ORC-1"}]
    vfile = tmp_path / "verdicts.json"
    vfile.write_text(json.dumps(verdicts), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(vfile)])

    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f = next(x for x in data["findings"] if x["id"] == fid)
    assert f["status"] == "tracked"
    assert f["tracked_by"] == "T-ORC-1"


def test_verdict_tracked_by_external_item_becomes_tracked(tmp_path, capsys, patch_routes):
    """The fix blocks normal tracking when tracked_by is not in the finding's items."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    capsys.readouterr()
    verdicts = [{"id": "CF-late-files-363fd4", "real": False, "reason": "Tracked elsewhere", "tracked_by": "T-LOAD-3"}]
    vfile = tmp_path / "verdicts.json"
    vfile.write_text(json.dumps(verdicts), encoding="utf-8")
    critic.main(["record", "critic", "--workspace", str(tmp_path), "--verdicts", str(vfile)])

    data = json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))
    f = next(x for x in data["findings"] if x["id"] == "CF-late-files-363fd4")
    assert f["status"] == "tracked"
    assert f["tracked_by"] == "T-LOAD-3"


def test_skill_md_refuter_section_contains_tracking_rule():
    """SKILL.md misses the prompt guard rule for self-tracking."""
    skill_file = Path(__file__).resolve().parents[1] / "skills" / "plan-critic" / "SKILL.md"
    content = skill_file.read_text(encoding="utf-8")
    assert "tracked_by" in content
    assert "must name an item that is not ready and whose target, question or note names the gap" in content
    assert "a ready item in the finding's own items does not track it" in content


def test_pack_with_missing_macro_records_route_error_and_prints_warning(tmp_path, capsys):
    """Catch when a trace with a missing macro file does not record a route error or print a warning."""
    ws = _make_ws(tmp_path)
    scope_content = {
        "traces": [{
            "id": "missing-macro-trace",
            "dry_run": {
                "macro": "missing_macro.sql",
            },
        }],
    }
    (ws.dir / "SCOPE.yml").write_text(yaml.safe_dump(scope_content), encoding="utf-8")

    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    captured = capsys.readouterr()
    assert "Warning: route loading failed: missing-macro-trace:" in captured.err
    pack_data = json.loads(captured.out)
    route_errors = pack_data.get("route_errors", [])
    assert len(route_errors) == 1
    assert route_errors[0].startswith("missing-macro-trace: The proposal file is not found or is too long:")
    routes = pack_data.get("routes", [])
    assert len(routes) == 1
    assert routes[0]["trace"] == "missing-macro-trace"
    assert routes[0]["routes"] == []
    assert "The proposal file is not found or is too long:" in routes[0]["error"]


def test_pack_gives_the_lenses_the_fired_conformance_checks_only(tmp_path, capsys, patch_routes):
    """The single-owner and test-surface lenses read the conformance checks that fired."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    assert "conformance" not in json.loads(capsys.readouterr().out)
    fired = {"check": "status-words-in-one-module", "title": "t", "severity": "high", "rules": ["TP-C2"], "status": "fired",
             "detail": "2 files read the manifest status words", "items": [{"path": "macros/a.sql", "line": 3, "detail": "d"}]}
    passed = {**fired, "check": "raw-shape-declared-once", "status": "pass", "items": []}
    (ws.path("conformance.json")).write_text(json.dumps({"results": [fired, passed]}), encoding="utf-8")
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    assert json.loads(capsys.readouterr().out)["conformance"] == [
        {"check": "status-words-in-one-module", "rules": ["TP-C2"], "detail": "2 files read the manifest status words",
         "items": [{"path": "macros/a.sql", "line": 3, "detail": "d"}]}]


def test_critic_yaml_structure_and_probe_statuses():
    """Catch when plan/critic.yml has missing lenses or wrong probe status counts."""
    cpath = Path(__file__).resolve().parents[1] / "plan" / "critic.yml"
    data = yaml.safe_load(cpath.read_text(encoding="utf-8"))
    lenses = data.get("lenses", [])
    assert len(lenses) == 13
    for lens in lenses:
        assert all(k in lens for k in ("id", "ask", "read", "probes"))
    all_probes = [p for lens in lenses for p in lens.get("probes", [])]
    assert len([p for p in all_probes if p.get("status") == "built"]) == 4
    assert len([p for p in all_probes if p.get("status") == "later"]) == 8


def test_critic_pack_and_record_stop_on_target_duplicate_key_and_keep_critic_json(tmp_path, patch_routes):
    """The critic links the wrong item."""
    ws = _make_ws(tmp_path)
    critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    critic_path = ws.path("CRITIC.json")
    initial_content = critic_path.read_text(encoding="utf-8")

    target_broken = "items:\n  - id: T-LOAD-1\n    critic: [CF-1]\n    critic: [CF-2]\n"
    (ws.dir / "TARGET.yml").write_text(target_broken, encoding="utf-8")

    with pytest.raises(SystemExit) as exc_pack:
        critic.main(["pack", "critic", "--workspace", str(tmp_path)])
    assert "duplicate key 'critic'" in str(exc_pack.value)
    assert critic_path.read_text(encoding="utf-8") == initial_content

    vfile = tmp_path / "verdicts.json"
    vfile.write_text(json.dumps([{"id": "CF-cut-over-3ddba8", "real": True}]), encoding="utf-8")
    with pytest.raises(SystemExit) as exc_record:
        critic.main(["record", "critic", "--verdicts", str(vfile), "--workspace", str(tmp_path)])
    assert "duplicate key 'critic'" in str(exc_record.value)
    assert critic_path.read_text(encoding="utf-8") == initial_content

