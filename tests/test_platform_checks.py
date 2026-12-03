"""The checks for the platform decision papers, and the pipeline roles that SCOPE.yml names."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_model import role_policies  # noqa: E402
from pipewright import sqlscan  # noqa: E402
from discover_repos import tf_detail  # noqa: E402
from run_checks import (Ctx, landing_integration_writable, layer_schema_holds_other_objects, load_in_model_hook,  # noqa: E402
                        scope_pipeline_roles, source_model_select_star, two_tools_one_object, write_access_outside_pipeline_roles)

from test_security_checks import DB_EVIDENCE, MODEL  # noqa: E402


def ent(i, t, name=None, evidence=(), status="exists", **a):
    return {"id": i, "type": t, "name": name or i.split(":", 1)[1], "status": status, "attrs": a, "evidence": list(evidence)}


def rel(t, a, b, ev="E", confidence="observed", **attrs):
    return {"id": f"{t}:{a}->{b}", "type": t, "from": a, "to": b, "confidence": confidence, "evidence": [ev], "attrs": attrs}


def ev(i, kind, subject, location, **attrs):
    return {"id": i, "source": "repo", "kind": kind, "subject": subject, "location": location, "excerpt": "", "attrs": attrs, "relevant": False}


def signals(text, kind):
    return [s for s in sqlscan.scan_dbt(text) + sqlscan.scan_sql(text) if s.kind == kind]


# ------------------------------------------------------------------ pipeline roles

def test_a_role_that_scope_names_is_a_pipeline_role():
    roles = scope_pipeline_roles({"databases": [{"connection": "c", "pipeline_roles": ["accountadmin"]},
                                                {"connection": "d", "pipeline_roles": [{"role": "RAW_LOADER_ROLE", "why": "the only writer on RAW_DB"}]}]})
    assert roles == {"ACCOUNTADMIN": "named in SCOPE.yml", "RAW_LOADER_ROLE": "the only writer on RAW_DB"}
    r = write_access_outside_pipeline_roles(Ctx(MODEL, DB_EVIDENCE, roles))
    assert r["status"] == "pass" and "ACCOUNTADMIN" in r["detail"] and r["named_in_scope"] == roles


def test_scope_roles_alone_make_the_check_applicable():
    model = {**MODEL, "context": {}, "entities": [e for e in MODEL["entities"] if e["type"] != "environment"]}
    r = write_access_outside_pipeline_roles(Ctx(model, DB_EVIDENCE, {"RAW_LOADER_ROLE": "x"}))
    assert r["status"] == "fired" and {i["role"] for i in r["items"]} == {"ACCOUNTADMIN", "ETL_ROLE"}   # no connection role now
    assert "(RAW_LOADER_ROLE)" in r["detail"]


# ------------------------------------------------------------------ scanner

def test_a_hook_key_is_found_and_a_misspelt_key_does_not_run():
    text = ("{{ config(materialized='table',\n    prehook=['{{ load_pilot() }}']) }}\n"
            "{{ config(pre_hook=\"{{ load_xml() }}\") }}\n-- pre_hook = '{{ in_a_comment() }}'\n")
    hooks = signals(text, "dbt_hook")
    assert [(h.attrs["key"], h.attrs["runs"], h.attrs["macros"]) for h in hooks] == [("prehook", False, ["load_pilot"]), ("pre_hook", True, ["load_xml"])]


def test_select_star_keeps_what_it_selects_from():
    text = "with a as (select * from {{ source('raw', 't') }}) select * from a"
    assert [s.attrs["from"] for s in signals(text, "select_star")] == ["{{ source('raw', 't') }}", "a"]


POLICY = '''
  name = "snowflake-storage-integration-${each.value["env_short"]}"
  policy = jsonencode({
    Statement = [{
        Action = [
          "s3:PutObject*",
          "s3:GetObject*",
        ]
    }, { Action = "kms:Decrypt" }]
  })
'''


def test_terraform_detail_gives_names_actions_and_attachments():
    assert tf_detail("snowflake_schema", '\n  database = "RAW_DB"\n  name = "ORDERS"\n') == {"object": {"database": "RAW_DB", "name": "ORDERS"}}
    assert tf_detail("aws_iam_policy", POLICY) == {"actions": ["s3:GetObject*", "s3:PutObject*"]}
    att = '\n  role       = aws_iam_role.si[each.key].name\n  policy_arn = aws_iam_policy.si[each.key].arn\n'
    assert tf_detail("aws_iam_role_policy_attachment", att) == {"role_ref": "aws_iam_role.si", "policy_ref": "aws_iam_policy.si"}


def tf(i, typ, name, repo="infra", **attrs):
    return ev(i, "tf_resource", f"{typ}.{name}", f"{repo}:terraform/main.tf:{i[-1]}", type=typ, name=name, **attrs)


def test_the_policies_of_a_role_are_those_its_repository_attaches():
    role = tf("T-1", "aws_iam_role", "si")
    evidence = [role, tf("T-2", "aws_iam_policy", "si", actions=["s3:PutObject"]),
                tf("T-3", "aws_iam_role_policy_attachment", "si", role_ref="aws_iam_role.si", policy_ref="aws_iam_policy.si"),
                tf("T-4", "aws_iam_policy", "other", actions=["s3:DeleteObject"]),
                tf("T-5", "aws_iam_role_policy", "inline", role_ref="aws_iam_role.si", actions=["s3:GetObject"]),
                tf("T-6", "aws_iam_policy", "si", repo="elsewhere", actions=["s3:*"])]
    assert [e["id"] for e in role_policies(role, evidence)] == ["T-2", "T-5"]


# ------------------------------------------------------------------ load-in-model-hook

def hook(i, path, key, macros, repo="r"):
    return ev(i, "dbt_hook", key, f"{repo}:{path}:3", key=key, runs=key in sqlscan.HOOK_KEYS, macros=macros, file_kind="dbt_model_sql",
              value=f"['{{{{ {macros[0]}() }}}}']" if macros else "")


HOOK_EV = [ev("M-1", "dbt_macro_def", "load_pilot", "r:macros/load.sql:1", file_kind="dbt_macro"),
           ev("C-1", "copy_into", "raw.pilot", "r:macros/load.sql:9", file_kind="dbt_macro"),
           ev("M-2", "dbt_macro_def", "log_it", "r:macros/load.sql:20", file_kind="dbt_macro"),
           ev("M-3", "dbt_macro_def", "load_xml", "r:macros/xml.sql:1", file_kind="dbt_macro"),
           ev("C-2", "copy_into", "raw.xml", "r:macros/xml.sql:4", file_kind="dbt_macro"),
           ev("C-3", "copy_into", "raw.other", "r@feature:macros/xml.sql:4", file_kind="dbt_macro")]


def test_a_load_in_a_model_hook_fires_and_a_misspelt_key_is_named():
    model = {"entities": [ent("dbt:r:p", "dbt_project"), ent("file:r:models/src_pilot.sql", "dbt_model"), ent("op:load:C-1", "operation", op_kind="load")],
             "relations": []}
    evidence = HOOK_EV + [hook("H-1", "models/src_pilot.sql", "prehook", ["load_pilot"]), hook("H-2", "models/src_xml.sql", "pre_hook", ["load_xml"]),
                          hook("H-3", "models/int_x.sql", "post_hook", ["log_it"])]
    r = load_in_model_hook(Ctx(model, evidence))
    assert r["status"] == "fired"
    assert [(i["model"], i["key"], i["runs"], i["load"]) for i in r["items"]] == [
        ("r:models/src_pilot.sql", "prehook", False, "raw.pilot"), ("r:models/src_xml.sql", "pre_hook", True, "raw.xml")]
    assert r["detail"].endswith("never runs, in: r:models/src_pilot.sql")
    assert r["subjects"] == ["file:r:models/src_pilot.sql", "op:load:C-1"] and r["evidence"] == ["C-1", "C-2", "H-1", "H-2"]


def test_hooks_without_a_load_pass_and_no_project_is_not_applicable():
    model = {"entities": [ent("dbt:r:p", "dbt_project")], "relations": []}
    assert load_in_model_hook(Ctx(model, HOOK_EV + [hook("H-3", "models/int_x.sql", "post_hook", ["log_it"])]))["status"] == "pass"
    assert load_in_model_hook(Ctx({"entities": [], "relations": []}, HOOK_EV))["status"] == "not_applicable"


# ------------------------------------------------------------------ source-model-select-star

def test_select_star_in_a_source_model_fires():
    evidence = [ev("S-1", "dbt_source", "raw.a", "r:models/src/src_a.sql:5", file_kind="dbt_model_sql"),
                ev("S-2", "dbt_source", "raw.b", "r:models/src/src_b.sql:5", file_kind="dbt_model_sql"),
                ev("X-1", "select_star", "*", "r:models/src/src_a.sql:4", file_kind="dbt_model_sql", **{"from": "{{ source('raw','a') }}"}),
                ev("X-2", "select_star", "*", "r:models/int/int_a.sql:4", file_kind="dbt_model_sql", **{"from": "{{ ref('src_a') }}"}),
                ev("S-3", "dbt_source", "raw.a", "r:tests/assert_a.sql:2", file_kind="dbt_model_sql"),       # a data test is not a model
                ev("X-3", "select_star", "*", "r:tests/assert_a.sql:1", file_kind="dbt_model_sql", **{"from": "x"})]
    r = source_model_select_star(Ctx({"entities": [ent("file:r:models/src/src_a.sql", "dbt_model")], "relations": []}, evidence))
    assert r["status"] == "fired" and r["detail"] == "1 of 2 source models use SELECT *; 1 of them select straight from source()"
    assert r["items"] == [{"model": "r:models/src/src_a.sql", "select_star": 1, "from": ["{{ source('raw','a') }}"], "from_source": True}]
    assert r["subjects"] == ["file:r:models/src/src_a.sql"] and r["evidence"] == ["X-1"]
    assert source_model_select_star(Ctx({"entities": [], "relations": []}, evidence[:2]))["status"] == "pass"
    assert source_model_select_star(Ctx({"entities": [], "relations": []}, evidence[3:4]))["status"] == "not_applicable"


# ------------------------------------------------------------------ landing-integration-writable

def landing_model(policies=None, trusts=True, purge=False):
    role = ent("tf:infra:aws_iam_role.si", "infrastructure_resource", "aws_iam_role.si", ["T-1"], repo="infra", path="terraform/main.tf",
               **({"policies": policies} if policies is not None else {}))
    entities = [ent("op:load:C-1", "operation", op_kind="load", options={"purge": "TRUE"} if purge else {}),
                ent("obj:DB.STG.S3_LAND", "stage", fq="DB.STG.S3_LAND"), ent("obj:DB.STG.S3_OTHER", "stage", fq="DB.STG.S3_OTHER"),
                ent("obj:DB.STG.S3_INTERNAL", "stage", fq="DB.STG.S3_INTERNAL"),
                ent("int:S3_INT", "integration", "S3_INT", ["D-1"], storage_aws_role_arn="arn:aws:iam::1:role/si_dev", storage_allowed_locations="s3://raw/"),
                role]
    relations = [rel("reads", "op:load:C-1", "obj:DB.STG.S3_LAND"), rel("reads", "op:load:C-1", "obj:DB.STG.S3_INTERNAL"),
                 rel("uses", "obj:DB.STG.S3_LAND", "int:S3_INT"), rel("uses", "obj:DB.STG.S3_OTHER", "int:S3_INT")]
    if trusts:
        relations.append(rel("trusts", role["id"], "int:S3_INT", "T-1", "inferred", note="whether this Terraform workspace deploys the role is not established"))
    return {"entities": entities, "relations": relations}


def test_a_landing_role_that_can_write_or_delete_fires_and_the_gaps_are_kept():
    pols = [{"policy": "aws_iam_policy.si", "path": "terraform/main.tf", "actions": ["s3:DeleteObject*", "s3:GetObject*", "s3:PutObject*", "kms:Decrypt"]}]
    r = landing_integration_writable(Ctx(landing_model(pols), []))
    assert r["status"] == "fired"
    (item,) = r["items"]
    assert item["stages"] == ["DB.STG.S3_LAND"] and item["write_or_delete"] == ["s3:DeleteObject*", "s3:PutObject*"]
    assert item["confidence"] == "inferred" and "not established" in item["note"]
    assert r["gaps"] == [{"stage": "DB.STG.S3_INTERNAL", "gap": "the model shows no storage integration for this stage"}]
    assert "IAM in AWS was not read" in r["detail"]


def test_a_read_only_policy_passes():
    pols = [{"policy": "aws_iam_policy.si", "path": "p", "actions": ["s3:GetObject", "s3:GetObjectVersion", "s3:ListBucket", "s3:GetBucketLocation"]}]
    assert landing_integration_writable(Ctx(landing_model(pols), []))["status"] == "pass"


def test_no_role_or_no_policy_in_the_code_is_a_gap_not_a_guess():
    r = landing_integration_writable(Ctx(landing_model(trusts=False), []))
    assert r["status"] == "not_applicable" and "policy was not read" in r["gaps"][-1]["gap"]
    r = landing_integration_writable(Ctx(landing_model(policies=[]), []))
    assert r["status"] == "not_applicable" and r["gaps"][-1]["gap"] == "the repository of the role attaches no policy with actions to it"


def test_a_load_that_purges_the_landing_files_fires():
    r = landing_integration_writable(Ctx(landing_model(trusts=False, purge=True), []))
    assert r["status"] == "fired" and r["items"][0]["operation"] == "op:load:C-1"


# ------------------------------------------------------------------ two-tools-one-object

DCM_EV = [ev("D-1", "dcm_target", "DCM_TEST", "platform-config:DCM/ENV/manifest.yml:1"),
          ev("D-2", "ddl", "RAW_DB.ORDERS", "platform-config:DCM/ENV/definitions/schemas.sql:3", verb="define", object_type="schema"),
          ev("D-3", "ddl", "{{db_env}}_ETL_ROLE", "platform-config:DCM/ENV/definitions/roles.sql:7", verb="define", object_type="role"),
          ev("D-4", "ddl", "RAW_DB.PERMITS", "platform-config:scripts/manual.sql:3", verb="define", object_type="schema"),
          ev("D-5", "ddl", "RAW_DB", "platform-config:DCM/ENV/definitions/db.sql:1", verb="create", object_type="database")]


def test_an_object_in_both_tools_fires_and_a_template_is_a_possible_match():
    evidence = DCM_EV + [
        tf("T-1", "snowflake_schema", "orders", repo="tf", object={"database": "RAW_DB", "name": "ORDERS"}),
        tf("T-2", "snowflake_account_role", "etl", repo="tf", object={"name": "DEV_ETL_ROLE"}),
        tf("T-3", "snowflake_schema", "permits", repo="tf", object={"database": "RAW_DB", "name": "PERMITS"}),
        tf("T-4", "snowflake_database", "raw", repo="tf", object={"name": "RAW_DB"}),
        tf("T-5", "snowflake_warehouse", "wh", repo="tf", object={"name": "RAW_DB"})]
    r = two_tools_one_object(Ctx({"entities": [], "relations": []}, evidence))
    assert r["status"] == "fired"
    assert [(i["dcm"], i["terraform"], i["match"]) for i in r["items"]] == [
        ("RAW_DB.ORDERS", "RAW_DB.ORDERS", "same name"), ("{{db_env}}_ETL_ROLE", "DEV_ETL_ROLE", "possible: a template part can give this name")]
    assert r["detail"] == "2 objects that DCM and Terraform both define (1 with the same name)"


def test_one_tool_only_is_not_applicable():
    r = two_tools_one_object(Ctx({"entities": [], "relations": []}, DCM_EV))
    assert r["status"] == "not_applicable" and r["detail"].startswith("DCM definitions: 2; Terraform resources for named Snowflake objects: 0")


# ------------------------------------------------------------------ layer-schema-holds-other-objects

def test_a_model_schema_with_stages_or_functions_fires_in_each_target_database():
    entities = [ent("op:build:r:stg_a", "operation", op_kind="dbt_build"),
                ent("obj:DEV.STG.STG_A", "table", database="DEV", schema="STG"),
                ent("obj:DEV.STG.S3_A", "stage", "S3_A", database="DEV", schema="STG"),
                ent("obj:DEV.STG.EMBED", "function", "EMBED", ["D-9"], database="DEV", schema="STG"),
                ent("obj:TEST.STG.EMBED", "function", database="TEST", schema="STG"),
                ent("obj:DEV.ADMIN.S3_B", "stage", database="DEV", schema="ADMIN"),
                ent("obj:OTHER.STG.F", "function", database="OTHER", schema="STG"),
                ent("env:p.test", "environment", "test"), ent("db:TEST", "database"), ent("schema:DEV.STG", "schema")]
    relations = [rel("writes", "op:build:r:stg_a", "obj:DEV.STG.STG_A"), rel("targets", "env:p.test", "db:TEST")]
    r = layer_schema_holds_other_objects(Ctx({"entities": entities, "relations": relations}, []))
    assert r["status"] == "fired" and [i["schema"] for i in r["items"]] == ["DEV.STG", "TEST.STG"]
    assert r["items"][0] == {"schema": "DEV.STG", "models_built_here": True, "stage": ["S3_A"], "function": ["EMBED"], "procedure": []}
    assert "schema:DEV.STG" in r["subjects"] and r["not_read"] == ["Streamlit apps"]
    clean = [e for e in entities if e["type"] not in ("stage", "function")]
    assert layer_schema_holds_other_objects(Ctx({"entities": clean, "relations": relations}, []))["status"] == "pass"
