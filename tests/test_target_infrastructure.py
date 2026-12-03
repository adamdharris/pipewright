"""Target infrastructure: the Snowflake objects of the Terraform files of the target components (pipewright/targetview.py)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.hcleval import Scope  # noqa: E402
from pipewright.layout import dag  # noqa: E402
from pipewright.targetview import target_infrastructure, target_operations  # noqa: E402
from pipewright.targetview import page_view  # noqa: E402
from runfolder import ent  # noqa: E402

pytest.importorskip("hcl2")

TF = {
    "_locals.tf": """locals {
  env = {
    ws-one = {
      roles = ["R1", "R2"]
      pipe  = { DEV = { database = "DEV_DB", schema = "ADMIN", project = "DEV_DB.DBT.P" } }
    }
  }
  workspace = local.env[terraform.workspace]
  pipe      = local.workspace["pipe"]
}
""",
    "main.tf": """resource "snowflake_database" "raw" {
  name = "RAW_DB"
}

resource "snowflake_storage_integration_aws" "landing" {
  name = "LAND_INT"
}

module "src" {
  source      = "./modules/src"
  database    = snowflake_database.raw.name
  integration = snowflake_storage_integration_aws.landing.name
  source_name = "abc"
}

resource "snowflake_grant_privileges_to_account_role" "readers" {
  for_each          = toset(local.workspace["roles"])
  account_role_name = each.value
  privileges        = ["USAGE"]
  on_account_object {
    object_type = "DATABASE"
    object_name = snowflake_database.raw.name
  }
}
""",
    "modules/src/main.tf": """variable "database" {}
variable "integration" {}
variable "source_name" {}

resource "snowflake_schema" "this" {
  database = var.database
  name     = upper(var.source_name)
}

resource "snowflake_stage_external_s3" "landing" {
  database            = var.database
  schema              = snowflake_schema.this.name
  name                = "${upper(var.source_name)}_LANDING"
  storage_integration = var.integration
}

resource "snowflake_grant_privileges_to_account_role" "loader_stage" {
  account_role_name = "LOADER"
  privileges        = ["USAGE"]
  on_schema_object {
    object_type = "STAGE"
    object_name = snowflake_stage_external_s3.landing.fully_qualified_name
  }
}
""",
    "tasks.tf": """resource "snowflake_account_role" "pipe" {
  for_each = local.pipe
  name     = "P_${each.key}_ROLE"
}

resource "snowflake_account_role" "other" {
  for_each = var.unknown
  name     = "X_${each.key}"
}

resource "snowflake_task" "t1" {
  for_each      = local.pipe
  database      = each.value.database
  schema        = each.value.schema
  name          = "T1"
  sql_statement = "EXECUTE DBT PROJECT ${each.value.project} ARGS = 'run-operation load_x'"
}

resource "snowflake_task" "t2" {
  for_each      = local.pipe
  database      = each.value.database
  schema        = each.value.schema
  name          = "T2"
  after         = [snowflake_task.t1[each.key].fully_qualified_name]
  sql_statement = "EXECUTE DBT PROJECT ${each.value.project} ARGS = 'build --exclude tag:big'"
}

resource "snowflake_task" "t3" {
  for_each      = local.pipe
  database      = each.value.database
  schema        = each.value.schema
  name          = "T3"
  after         = [snowflake_task.t2[each.key].fully_qualified_name]
  sql_statement = "EXECUTE DBT PROJECT ${each.value.project} ARGS = 'build --select tag:big'"
}

locals {
  tasks = merge(
    { for env, t in snowflake_task.t1 : "${env}-t1" => { env = env, fqn = t.fully_qualified_name, root = true } },
    { for env, t in snowflake_task.t2 : "${env}-t2" => { env = env, fqn = t.fully_qualified_name, root = false } },
  )
}

resource "snowflake_grant_ownership" "task" {
  for_each          = local.tasks
  account_role_name = snowflake_account_role.pipe[each.value.env].name
  on {
    object_type = "TASK"
    object_name = each.value.fqn
  }
}

resource "snowflake_grant_privileges_to_account_role" "operate" {
  for_each          = local.tasks
  account_role_name = "RUNNER"
  privileges        = each.value.root ? ["OPERATE", "MONITOR"] : ["MONITOR"]
  on_schema_object {
    object_type = "TASK"
    object_name = each.value.fqn
  }
}
""",
}
DBT = {"dbt_project.yml": "name: p\n", "models/a/m1.sql": "select 1", "models/b/m2.sql": "{{ config(tags=['big']) }}\nselect * from {{ ref('m1') }}",
       "macros/load_x.sql": "{% macro load_x() %}{% endmacro %}"}
LAYERS = ["source", "landing", "ingestion", "raw", "transform", "serve", "consume", "operate"]


def write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def setup(tmp: Path):
    write(tmp / "tf", TF)
    write(tmp / "dbt", DBT)
    scope = {"repositories": [{"name": "tf", "path": str(tmp / "tf")}, {"name": "dbt", "path": str(tmp / "dbt")}]}
    comps = [{"id": "tn-stage", "name": "Stage", "layer": "ingestion", "repositories": ["tf"], "files": ["tf:main.tf", "tf:modules/src/main.tf", "tf:gone.tf"]},
             {"id": "tn-load", "name": "Load", "layer": "ingestion", "files": ["dbt:macros/load_x.sql", "tf:main.tf"]},   # main.tf: tn-stage wins
             {"id": "tn-a", "name": "A", "layer": "transform", "files": ["dbt:models/a/m1.sql"]},
             {"id": "tn-b", "name": "B", "layer": "transform", "files": ["dbt:models/b/m2.sql"]},
             {"id": "tn-orch", "name": "Orchestration", "layer": "operate", "repositories": ["tf"], "files": ["tf:tasks.tf"]}]
    flows = [{"from": "tn-stage", "to": "tn-load"}, {"from": "tn-a", "to": "tn-b"}]
    ops = [o for o in target_operations(comps, scope, None, LAYERS)["nodes"] if o["type"] == "operation"]
    return scope, comps, flows, ops


def infra(tmp: Path, model=None):
    scope, comps, flows, ops = setup(tmp)
    return target_infrastructure(comps, scope, model, flows, ops)


def by_name(out: dict) -> dict:
    return {n["name"]: n for n in out["nodes"] + out["objects"]}


def test_the_evaluator_reads_templates_for_expressions_and_conditionals():
    # catches: a template, a for expression, a conditional or an index of the one workspace that is not evaluated
    s = Scope(lambda name: {"env": {"only": {"a": "X"}}} if name == "local" else None)
    assert s.eval('"${upper("ab")}_${1}"') == "AB_1"
    assert s.eval('${{for k, v in {a = 1, b = 2} : "${k}-x" => v if v == 2}}') == {"b-x": 2}
    assert s.eval('${true ? ["A", "B"] : ["C"]}') == ["A", "B"]
    assert s.eval('${local.env[local.nothing].a}') == "X"   # an unknown key in a map with one entry


def test_resources_modules_and_for_each_give_named_objects(tmp_path):
    # catches: a lost module object, a name with interpolation that is not resolved, or an object in the wrong component
    out = infra(tmp_path)
    n = by_name(out)
    assert {(x["type"], x["fq"], x["component"]) for x in out["nodes"]} == {
        ("database", "RAW_DB", "tn-stage"), ("integration", "LAND_INT", "tn-stage"), ("schema", "RAW_DB.ABC", "tn-stage"),
        ("stage", "RAW_DB.ABC.ABC_LANDING", "tn-stage"), ("task", "DEV_DB.ADMIN.T1", "tn-orch"), ("task", "DEV_DB.ADMIN.T2", "tn-orch"),
        ("task", "DEV_DB.ADMIN.T3", "tn-orch")}
    assert n["ABC_LANDING"]["file"] == "tf:modules/src/main.tf" and n["ABC_LANDING"]["line"] == 10
    assert n["ABC_LANDING"]["address"] == "module.src.snowflake_stage_external_s3.landing"
    assert n["P_DEV_ROLE"]["type"] == "role" and n["P_DEV_ROLE"] in out["objects"]   # a role has no box
    other = n["snowflake_account_role.other (one per var.unknown)"]   # for_each that is not known: the address
    assert not other["resolved"]
    assert out["missing"] == ["tf:gone.tf"]


def test_grants_attach_to_the_object_that_they_grant_on(tmp_path):
    # catches: a grant drawn as a box, or a grant that is not shown on its object
    n = by_name(infra(tmp_path))
    assert [g["text"] for g in n["RAW_DB"]["grants"]] == ["USAGE: R1", "USAGE: R2"]
    assert [g["text"] for g in n["ABC_LANDING"]["grants"]] == ["USAGE: LOADER"]
    assert [g["text"] for g in n["T1"]["grants"]] == ["owner: P_DEV_ROLE", "OPERATE, MONITOR: RUNNER"]
    assert [g["text"] for g in n["T2"]["grants"]] == ["owner: P_DEV_ROLE", "MONITOR: RUNNER"]
    assert "owner on task DEV_DB.ADMIN.T1" in [p.replace('"', "") for p in n["P_DEV_ROLE"]["privileges"]]


def test_edges_follow_the_integration_the_flows_the_task_chain_and_the_dbt_selectors(tmp_path):
    # catches: a lost task chain, a stage that feeds no component, or a runs edge to a component outside the selector
    out = infra(tmp_path)
    ids = {x["id"]: x["name"] for x in out["nodes"]}
    edges = {(ids.get(e["from"], e["from"]), ids.get(e["to"], e["to"]), e["kind"]) for e in out["edges"]}
    assert edges == {("ABC_LANDING", "LAND_INT", "uses"), ("ABC_LANDING", "tn-load", "reads"), ("T1", "T2", "runs"), ("T2", "T3", "runs"),
                     ("T1", "tn-load", "runs"),   # run-operation load_x: the component that lists the macro
                     ("T2", "tn-a", "runs"),      # build --exclude tag:big
                     ("T3", "tn-b", "runs")}      # build --select tag:big
    assert [x["name"] for x in sorted(out["nodes"], key=lambda x: x["seq"]) if x["type"] == "task"] == ["T1", "T2", "T3"]


def test_an_object_is_built_when_model_json_has_the_same_full_name(tmp_path):
    # catches: a case-sensitive match, a match on another type, or a built object without its evidence
    model = {"entities": [ent("obj:raw_db.abc.abc_landing", "stage", "abc_landing", fq="raw_db.abc.abc_landing"),
                          ent("int:LAND_INT", "integration", "LAND_INT"), ent("db:DEV_DB", "database", "DEV_DB"),
                          ent("role:T1", "role", "T1")]}
    n = by_name(infra(tmp_path, model))
    assert (n["ABC_LANDING"]["status"], n["ABC_LANDING"]["built_by"]) == ("built", ["obj:raw_db.abc.abc_landing"])
    assert n["LAND_INT"]["status"] == "built"
    assert n["T1"]["status"] == n["RAW_DB"]["status"] == "proposed"   # a role named T1 is not the task T1


def test_without_python_hcl2_there_are_no_objects_and_a_note(tmp_path, monkeypatch):
    # catches: a crash when the parser is not installed
    monkeypatch.setitem(sys.modules, "hcl2", None)
    out = infra(tmp_path)
    assert out["nodes"] == out["edges"] == out["objects"] == []
    assert "python-hcl2 is not installed" in out["notes"][0] and "python-hcl2==" in out["notes"][0]


def test_a_run_without_tf_files_is_unchanged(tmp_path):
    # catches: an "infrastructure" key, a Terraform node or a page key for a run that names no .tf file
    scope, comps, flows, ops = setup(tmp_path)
    comps = [dict(c, files=[f for f in c["files"] if not f.endswith(".tf")]) for c in comps]
    assert target_infrastructure(comps, scope, None, flows, ops) is None
    tgt = {"layers": LAYERS, "nodes": [dict(c, status="proposed", items=[], open_items=[], replaces=[]) for c in comps], "flows": flows, "transition": []}
    page = page_view(tgt, scope, None)
    assert not any(n.get("tool") for n in page["nodes"]) and "infra" not in page
    tops = target_operations(comps, scope, None, LAYERS)
    assert {n["id"] for n in page["nodes"]} == {c["id"] for c in comps} | {o["id"] for o in tops["nodes"]}


def test_the_objects_lead_their_group_and_join_its_dag_band(tmp_path):
    # catches: a Terraform object outside the group of its component, under its dbt operations, or a stated flow drawn twice
    scope, comps, flows, ops = setup(tmp_path)
    tgt = {"layers": LAYERS, "nodes": [dict(c, status="proposed", items=[], open_items=[], replaces=[]) for c in comps], "flows": flows, "transition": []}
    page = page_view(tgt, scope, None)
    nodes, edges, heads = page["nodes"], page["edges"], page["heads"]
    by = {n["id"]: n for n in nodes}
    stage = [n for n in nodes if n.get("component") == "tn-stage"]
    assert all(n["group"] == "Stage" and n["x"] == by["tn-stage"]["x"] and n["y"] > by["tn-stage"]["y"] for n in stage)
    assert [n["type"] for n in sorted(stage, key=lambda n: n["y"])] == ["integration", "database", "schema", "stage"]
    d = dag(nodes, edges, heads, target=True)
    assert set(d["members"]["tn-stage"]) == {n["id"] for n in stage}
    assert not any(e["kind"] == "flow" and e["to"] == "tn-load" for e in d["edges"])   # the stage already reads into tn-load


def test_the_show_variants_keep_the_flows_connected_to_the_components(tmp_path):
    # catches: a hidden object that leaves a dangling edge, or a relation of a hidden object that the view drops
    # (the Show filter: the task graph runs the components even when the Terraform objects are off)
    scope, comps, flows, ops = setup(tmp_path)
    tgt = {"layers": LAYERS, "nodes": [dict(c, status="proposed", items=[], open_items=[], replaces=[]) for c in comps], "flows": flows, "transition": []}
    v = page_view(tgt, scope, None)["variants"]
    assert set(v) == {"terraform", "dbt", ""}   # the full view is not a variant
    for key, d in v.items():
        ids = {n["id"] for n in d["nodes"]}
        assert all(e["from"] in ids and e["to"] in ids and e["from"] != e["to"] for e in d["edges"]), key
        assert set(d["layouts"]) == {"layers", "dag", "overview"}
    edges = {k: {(e["from"], e["to"], e["kind"]) for e in d["edges"]} for k, d in v.items()}
    assert not any(n.get("tool") == "terraform" for n in v["dbt"]["nodes"])
    assert {("tn-orch", "tn-load", "runs"), ("tn-stage", "tn-load", "reads")} <= edges["dbt"] & edges[""]
    assert not any(n["type"] == "operation" for n in v["terraform"]["nodes"])
    assert ("tn-a", "tn-b", "reads") in edges["terraform"]   # m2 reads m1: now between their components
