"""PLAN must link the target to the model without inventing work or overstating what an item resolves."""
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = str(Path(__file__).resolve().parents[1] / "scripts")
TESTS = str(Path(__file__).resolve().parent)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, TESTS)
import pytest  # noqa: E402
import yaml  # noqa: E402
import build_plan  # noqa: E402
from build_plan import Graph, plan  # noqa: E402
from pipewright.core import TargetError, layout_path, load_yaml_checked, read_target  # noqa: E402
from runfolder import make_run_folder, toy_artefacts, runfile  # noqa: E402


def ent(i, t, **a):
    return {"id": i, "type": t, "name": i, "status": "exists", "attrs": a, "evidence": [], "in_pipeline": True}


def rel(t, f, to, conf="observed"):
    return {"id": f"{t}:{f}->{to}", "type": t, "from": f, "to": to, "confidence": conf}


MODEL = {"system": "toy",
         "entities": [ent("schema:RAW", "schema"), ent("obj:RAW.T", "table"), ent("op:load", "operation"), ent("op:build", "operation"),
                      ent("obj:INT.M", "table"), ent("file:load.sql", "code_file"), ent("file:m.sql", "dbt_model"),
                      ent("file:app.py", "code_file", outside_scope=True)],
         "relations": [rel("contains", "schema:RAW", "obj:RAW.T"), rel("implements", "file:load.sql", "op:load"),
                       rel("writes", "op:load", "obj:RAW.T"), rel("implements", "file:m.sql", "op:build"),
                       rel("reads", "op:build", "obj:RAW.T", "resolved"), rel("writes", "op:build", "obj:INT.M"),
                       rel("reads", "file:app.py", "obj:INT.M", "inferred")]}
CHECKS = {"results": [{"check": "c-fired", "status": "fired"}, {"check": "c-pass", "status": "pass"}]}
CLAIMS = [{"id": "F-1", "class": "FINDING", "statement": "f", "entities": ["obj:RAW.T"], "checks": ["c-fired"]},
          {"id": "U-1", "class": "UNKNOWN", "statement": "u", "entities": ["obj:RAW.T"], "resolve_by": "ask"}]
PHASES = {"phases": [{"phase": 1, "title": "Raw", "basis": "b", "areas": ["raw_storage"]}]}


def target(**over):
    item = {"id": "T-1", "area": "raw_storage", "target": "move raw", "status": "proposed", "source": ["P1"], "current": ["schema:RAW"]}
    item.update(over)
    return {"sources": {"P1": {"doc": "d"}}, "items": [item]}


def test_scope_follows_containment_and_code():
    g = Graph(MODEL)
    assert g.scope(["schema:RAW"]) == {"schema:RAW": "listed", "obj:RAW.T": "contained"}
    assert g.scope(["file:m.sql"])["op:build"] == "code"


def test_downstream_keeps_the_weakest_link():
    down = Graph(MODEL).downstream({"obj:RAW.T"})
    assert down["op:build"] == "resolved" and down["obj:INT.M"] == "resolved" and down["file:app.py"] == "inferred"


def test_entity_link_does_not_address_a_finding():
    out, errs = plan(MODEL, CLAIMS, CHECKS, target(), PHASES)
    assert errs == []
    assert out["findings_unaddressed"][0]["claim"] == "F-1" and out["findings_unaddressed"][0]["touched_by"] == ["T-1"]
    out, _ = plan(MODEL, CLAIMS, CHECKS, target(addresses=["c-fired"]), PHASES)
    assert out["findings_unaddressed"] == []


def test_unknown_blocks_the_item_and_consumers_are_found():
    out, _ = plan(MODEL, CLAIMS, CHECKS, target(), PHASES)
    i = out["items"][0]
    assert i["readiness"] == "blocked" and any(b["kind"] == "unknown" for b in i["blockers"])
    assert [c["id"] for c in i["consumers"]] == ["file:app.py"]
    assert {c["id"] for c in i["code_to_review"]} == {"file:m.sql"}


def test_target_validation():
    errs = plan(MODEL, [], CHECKS, target(current=["obj:NOPE"], status="open"), PHASES)[1]
    assert any("obj:NOPE" in e for e in errs) and any("needs a 'question'" in e for e in errs)
    errs = plan(MODEL, [], CHECKS, target(status="decided"), PHASES)[1]
    assert any("needs a 'record'" in e for e in errs)
    errs = plan(MODEL, [], CHECKS, target(area="nowhere", addresses=["c-none"]), PHASES)[1]
    assert any("has no phase" in e for e in errs) and any("c-none" in e for e in errs)


def test_decided_item_with_no_blockers_is_ready():
    out, _ = plan(MODEL, [], CHECKS, target(status="decided", record="minutes", current=[]), PHASES)
    assert out["items"][0]["readiness"] == "ready" and out["items"][0]["gap"] == "create"


def test_each_phase_number_comes_with_its_title():
    out, _ = plan(MODEL, CLAIMS, CHECKS, target(), PHASES)
    assert out["items"][0]["phase"] == 1 and out["items"][0]["phase_title"] == "Raw"
    assert all(d["phase_title"] == "Raw" for d in out["decisions"])
    assert all(v["phase_title"] == "Raw" for v in out["approach"]["by_area"].values())


def test_consumers_have_the_same_order_in_every_process():
    # Python orders a set of strings differently in each process (PYTHONHASHSEED). The plan must not show that order.
    names = ["zeta", "alpha", "mid", "beta", "omega", "kappa"]
    model = {"system": "toy",
             "entities": [ent("schema:RAW", "schema")] + [ent(f"obj:RAW.{n}", "table") for n in names]
                         + [ent(f"file:{n}.py", "code_file", outside_scope=True) for n in names],
             "relations": [rel("contains", "schema:RAW", f"obj:RAW.{n}") for n in names]
                          + [rel("reads", f"file:{n}.py", f"obj:RAW.{n}") for n in names]}
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); from build_plan import plan; "
            "m, p, t = (json.loads(x) for x in sys.argv[2:5]); "
            "print(json.dumps([c['id'] for c in plan(m, [], {'results': []}, t, p)[0]['items'][0]['consumers']]))")
    args = [sys.executable, "-c", code, SCRIPTS, json.dumps(model), json.dumps(PHASES), json.dumps(target())]
    runs = {seed: json.loads(subprocess.run(args, env={**os.environ, "PYTHONHASHSEED": str(seed)}, capture_output=True,
                                            text=True, check=True).stdout) for seed in range(6)}
    assert all(ids == sorted(f"file:{n}.py" for n in names) for ids in runs.values()), runs


def test_critic_link_in_target_does_not_block_the_item():
    """A finding listed in an item's critic list does not block that item."""
    c_find = {"id": "CF-recon-123456", "status": "kept", "severity": "high", "items": ["T-1"], "what": "missing reconciliation"}
    critic = {"findings": [c_find]}
    tgt = target(status="decided", record="minutes", current=[], critic=["CF-recon-123456"])
    out, errs = plan(MODEL, [], CHECKS, tgt, PHASES, critic=critic)
    assert errs == []
    assert out["items"][0]["readiness"] == "ready"
    assert not any(b["kind"] == "critic" for b in out["items"][0]["blockers"])


def test_critic_finding_severities_affect_item_readiness_correctly():
    """Kept high blocks an item, medium makes it needs agreement, and low leaves it unchanged."""
    for sev, expected in [("high", "blocked"), ("medium", "needs agreement"), ("low", "ready")]:
        c_find = {"id": f"CF-test-{sev}", "status": "kept", "severity": sev, "items": ["T-1"], "what": f"{sev} issue"}
        critic = {"findings": [c_find]}
        tgt = target(status="decided", record="minutes", current=[])
        out, errs = plan(MODEL, [], CHECKS, tgt, PHASES, critic=critic)
        assert errs == []
        assert out["items"][0]["readiness"] == expected, f"severity {sev} should give {expected}"


def test_target_validation_rejects_unknown_critic_id():
    """Target validation fails when an item names a critic ID not in CRITIC.json."""
    tgt = target(status="decided", record="minutes", current=[], critic=["CF-unknown-999999"])
    errs = plan(MODEL, [], CHECKS, tgt, PHASES, critic={"findings": []})[1]
    assert any("CF-unknown-999999" in e and "CRITIC.json" in e for e in errs)


def test_plan_md_shows_critic_section_only_when_critic_findings_exist(tmp_path):
    """PLAN.md renders the critic section only when critic findings exist in the plan."""
    import render_plan
    analysis_dir = tmp_path / ".modernise" / "analysis" / "toy"
    analysis_dir.mkdir(parents=True)
    (analysis_dir / "SCOPE.yml").write_text("system: toy\n", encoding="utf-8")
    runfile(analysis_dir, "plan.validation.json").write_text(json.dumps({"valid": True}), encoding="utf-8")

    plan_base = {
        "inputs": {"target_file": "TARGET.yml", "target_status": "decided", "target_as_of": "2026-10-28",
                   "assess_finished_at": "2026-10-28", "sources": {}},
        "counts": {"items": 1, "by_gap": {"create": 1, "change": 0, "decide": 0}},
        "phases": [{"phase": 1, "title": "Raw", "basis": "b", "items": ["T-1"]}],
        "approach": {"status": "ok", "observed_in": [], "by_area": {}},
        "items": [{"id": "T-1", "area": "raw", "target": "target T-1", "gap": "create", "readiness": "ready",
                   "target_status": "decided", "source": [], "current": [], "contained": 0, "downstream": [],
                   "code_to_review": [], "consumers": [], "findings": [], "assumptions": [], "unknowns": [],
                   "approach": {"answers": [], "label": "none indicated"}, "blockers": []}],
        "decisions": [], "findings_unaddressed": [], "findings_dispositioned": [],
        "coverage": {"summary": {"in_pipeline": 0, "listed": 0, "contained": 0, "affected": 0, "untargeted": 0}, "rows": []},
        "constraints": [], "out_of_scope": [],
    }

    # Case 1: no critic findings
    runfile(analysis_dir, "plan.json").write_text(json.dumps(plan_base), encoding="utf-8")
    render_plan.main(["toy", "--workspace", str(tmp_path)])
    text_without = (analysis_dir / "PLAN.md").read_text(encoding="utf-8")
    assert "Plan critic findings" not in text_without

    # Case 2: with critic findings
    plan_with_critic = dict(plan_base)
    plan_with_critic["critic_to_decide"] = [
        {"id": "CF-test-111111", "status": "split", "severity": "high", "items": ["T-1"], "what": "a split finding"}
    ]
    runfile(analysis_dir, "plan.json").write_text(json.dumps(plan_with_critic), encoding="utf-8")
    render_plan.main(["toy", "--workspace", str(tmp_path)])
    text_with = (analysis_dir / "PLAN.md").read_text(encoding="utf-8")
    assert "Plan critic findings" in text_with
    assert "CF-test-111111" in text_with


def test_load_yaml_checked_finds_duplicate_key_in_nested_mapping():
    """The helper gives an error with the right line and key for a duplicate key in a nested mapping (a duplicate inside an item is not found)."""
    text = """
sources:
  p1:
    doc: test
items:
  - id: T-1
    area: raw_storage
    target: a
    status: proposed
    source: [p1]
    id: T-2
"""
    data, errs = load_yaml_checked(text, "TARGET.yml")
    assert errs == ["TARGET.yml: line 11: duplicate key 'id'"]
    assert data["items"][0]["id"] == "T-2"


def test_load_yaml_checked_returns_no_error_and_same_data_for_valid_yaml():
    """The helper gives no error and the same document as yaml.safe_load for a file with no duplicate (the helper changes what a valid file means)."""
    text = """
sources:
  p1:
    doc: test
items:
  - id: T-1
    area: raw_storage
    target: a
    status: proposed
    source: [p1]
"""
    data, errs = load_yaml_checked(text, "TARGET.yml")
    assert errs == []
    assert data == yaml.safe_load(text)
    empty_data, empty_errs = load_yaml_checked("", "empty.yml")
    assert empty_data is None
    assert empty_errs == []


def test_merge_override_is_not_reported_as_duplicate():
    """A merge override gives no error and the same data as yaml.safe_load (a merge override is not a duplicate)."""
    text = """
default: &default
  a: 1
  b: 2
custom:
  <<: *default
  b: 3
"""
    data, errs = load_yaml_checked(text, "TARGET.yml")
    assert errs == []
    assert data == yaml.safe_load(text)


def test_merge_multiple_anchors_with_shared_key_gives_no_error():
    """A mapping that merges two anchors with a shared key gives no error (merged anchors with a shared key are not a duplicate)."""
    text = """
first: &a
  shared: 1
  only_a: 10
second: &b
  shared: 2
  only_b: 20
custom:
  <<: [*a, *b]
"""
    data, errs = load_yaml_checked(text, "TARGET.yml")
    assert errs == []
    assert data == yaml.safe_load(text)


def test_alias_reuse_gives_no_error():
    """An alias reuse gives no error and the same data as yaml.safe_load (an alias reuse is not a duplicate)."""
    text = """
columns: &c
  - id
  - name
columns2: *c
"""
    data, errs = load_yaml_checked(text, "TARGET.yml")
    assert errs == []
    assert data == yaml.safe_load(text)


def test_duplicate_key_next_to_merge_key_gives_error_on_second_key():
    """A real duplicate next to a merge key gives one error on the line of the second key (a duplicate key next to a merge key is not detected)."""
    text = """
default: &default
  a: 1
  b: 2
custom:
  <<: *default
  b: 3
  b: 4
"""
    data, errs = load_yaml_checked(text, "TARGET.yml")
    assert errs == ["TARGET.yml: line 8: duplicate key 'b'"]
    assert data == yaml.safe_load(text)
    assert data["custom"]["b"] == 4


def test_two_merge_keys_in_one_mapping_gives_duplicate_error():
    """A mapping with two merge keys gives one duplicate error for the second merge key (two merge keys in one mapping are a duplicate)."""
    text = """
first: &a
  x: 1
second: &b
  y: 2
custom:
  <<: *a
  <<: *b
"""
    data, errs = load_yaml_checked(text, "TARGET.yml")
    assert errs == ["TARGET.yml: line 8: duplicate key '<<'"]


def test_build_plan_rejects_target_with_duplicate_key(tmp_path):
    """build_plan.py on a run whose TARGET.yml has an item with a duplicate key writes plan.validation.json with valid: false and the error, and exits 1 (PLAN accepts the file)."""
    a = toy_artefacts()
    a["SCOPE.yml"] = "system: toy\nrepositories: []\n"
    a["claims.validation.json"] = {"valid": True}
    a["TARGET.yml"] = """
sources:
  P1:
    doc: doc
items:
  - id: T-RAW-1
    area: raw_storage
    target: Move T.
    status: proposed
    source: [P1]
    id: T-RAW-2
"""
    ws = make_run_folder(tmp_path, a)
    ret = build_plan.main(["toy", "--workspace", str(tmp_path)])
    assert ret == 1
    val = json.loads((ws.path("plan.validation.json")).read_text(encoding="utf-8"))
    assert val["valid"] is False
    assert val["errors"] == ["TARGET.yml: line 11: duplicate key 'id'"]
    plan_json = json.loads((ws.path("plan.json")).read_text(encoding="utf-8"))
    assert plan_json["items"][0]["id"] == "T-RAW-2"


def test_read_target_duplicate_key_raises_target_error_and_valid_matches_safe_load(tmp_path):
    """A reader takes a broken file, or a valid file changes."""
    broken = tmp_path / "broken.yml"
    broken.write_text("system: toy\nitems:\n  - id: T-1\n    id: T-2\n", encoding="utf-8")
    with pytest.raises(TargetError) as exc_info:
        read_target(broken)
    err = str(exc_info.value)
    assert "line 4: duplicate key 'id'" in err
    assert "Fix the target file first. build_plan.py reports the same errors." in err

    valid = tmp_path / "valid.yml"
    valid_text = "system: toy\nitems:\n  - id: T-1\n    name: test\n"
    valid.write_text(valid_text, encoding="utf-8")
    assert read_target(valid) == yaml.safe_load(valid_text)

    empty = tmp_path / "empty.yml"
    empty.write_text("", encoding="utf-8")
    assert read_target(empty) == {}


def test_guard_no_script_passes_target_file_to_yaml_safe_load():
    """A new reader skips the check."""
    import ast

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    offenders = []
    for p in scripts_dir.rglob("*.py"):
        if p.as_posix().endswith("pipewright/core.py"):
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            target_vars = set()
            for n in ast.walk(node):
                if isinstance(n, ast.Assign):
                    for sub in ast.walk(n.value):
                        if isinstance(sub, ast.Call):
                            func = sub.func
                            if (isinstance(func, ast.Attribute) and func.attr == "target_file") or (isinstance(func, ast.Name) and func.id == "target_file"):
                                for t in n.targets:
                                    if isinstance(t, ast.Name):
                                        target_vars.add(t.id)
            if not target_vars:
                continue
            for n in ast.walk(node):
                if isinstance(n, ast.Assign):
                    names_in_val = {sub.id for sub in ast.walk(n.value) if isinstance(sub, ast.Name)}
                    if names_in_val & target_vars:
                        for t in n.targets:
                            if isinstance(t, ast.Name):
                                target_vars.add(t.id)
            for n in ast.walk(node):
                if isinstance(n, ast.Call):
                    func = n.func
                    is_safe_load = (isinstance(func, ast.Attribute) and func.attr == "safe_load") or (isinstance(func, ast.Name) and func.id == "safe_load")
                    if is_safe_load:
                        has_direct = any(
                            isinstance(sub, ast.Call) and (
                                (isinstance(sub.func, ast.Attribute) and sub.func.attr == "target_file") or
                                (isinstance(sub.func, ast.Name) and sub.func.id == "target_file")
                            )
                            for sub in ast.walk(n)
                        )
                        used = {sub.id for sub in ast.walk(n) if isinstance(sub, ast.Name)}
                        if has_direct or (used & target_vars):
                            offenders.append((p.relative_to(scripts_dir).as_posix(), node.name))
    assert offenders == []

