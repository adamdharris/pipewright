"""The conformance checks of the target dbt repository (scripts/check_repo.py, checks/repo_catalogue.yml)."""
import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_repo  # noqa: E402
from check_repo import CATALOGUE, FUNCTIONS, Repo, check, main  # noqa: E402

from runfolder import make_run_folder  # noqa: E402

CONTRACT_YML = """version: 2
models:
  - name: {name}
    description: {desc}
    config:
      contract: {{enforced: true}}
    columns:
      - name: id
        data_type: varchar
        data_tests: [not_null]
"""

SOURCES_YML = """version: 2
sources:
  - name: legislation_raw
    config:
      loaded_at_field: LOADED_AT
      freshness:
        warn_after: {count: 2, period: day}
    tables:
      - name: inforce_xml
"""

GOOD = {
    "dbt_project.yml": "name: legislation\non-run-start: []\nmodels:\n  legislation:\n    +materialized: view\n",
    "README.md": "# Legislation\n\nStatus: pilot.\n",
    ".github/CODEOWNERS": "* @team\n",
    ".github/pull_request_template.md": "## Summary\n\n## Test plan\n",
    ".github/workflows/ci.yml": "jobs:\n  build:\n    steps:\n      - run: dbt build --select state:modified+\n"
                                "      - run: python -m pytest tests\n",
    "models/source/legislation/_legislation__sources.yml": SOURCES_YML,
    "models/source/legislation/src_legislation_inforce.sql":
        "-- select * from x where 1 = 1\nselect\n    source_file,\n    xml\nfrom {{ source('legislation_raw', 'inforce_xml') }}\n",
    "models/source/legislation/_src.yml": CONTRACT_YML.format(name="src_legislation_inforce", desc="The in-force files."),
    "models/stage/stg_legislation_items.sql": "select count(*) as n from {{ ref('src_legislation_inforce') }}\n",
    "models/stage/_stg.yml": CONTRACT_YML.format(name="stg_legislation_items", desc="The items."),
    "macros/load/load_raw.sql": "{% macro load_raw(tables=none) %}\n  copy into {{ t }} from @{{ stage }}\n{% endmacro %}\n",
    "macros/load/_load__macros.yml": "version: 2\nmacros:\n  - name: load_raw\n    description: Load the raw tables.\n",
    "tests/load/assert_load_raw_dry_run.sql": "{% set plan = load_raw(dry_run=true) %}\nselect 1 as a where false\n",
    "tests/python/test_publish.py": "def test_publish():\n    assert True\n",
}


def make_repo(root: Path, files: dict, drop=()) -> Path:
    """Write a fake dbt repository: the files of GOOD, changed by the files given, without the files in drop."""
    for rel, text in {**GOOD, **files}.items():
        if rel in drop or text is None:
            continue
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def run(tmp_path, fn, files=None, drop=()):
    return FUNCTIONS[fn](Repo(make_repo(tmp_path / "repo", files or {}, drop)))


def no_models():
    """The files of GOOD without the models and their YAML entries."""
    return [k for k in GOOD if k.startswith("models/") and not k.endswith("_sources.yml")]


# ------------------------------------------------------------------ catalogue

def test_each_catalogue_check_has_a_function_and_the_required_keys():
    cat = yaml.safe_load(CATALOGUE.read_text(encoding="utf-8"))["checks"]
    assert len(cat) == 20 and len({c["id"] for c in cat}) == 20
    for c in cat:
        assert {"id", "title", "question", "function", "severity", "rules", "basis"} <= set(c), c["id"]
        assert c["function"] in FUNCTIONS and c["severity"] in ("high", "medium", "low") and isinstance(c["rules"], list), c["id"]


def test_every_rule_that_a_catalogue_check_cites_is_in_the_shipped_policy():
    """A check cites only rules that the plugin ships (vendor rules). A team pack adds its own rule IDs to a check."""
    from pipewright import policy as P
    rules = set(P.load(CATALOGUE.parents[1] / "policy").rules)
    cited = {r: c["id"] for c in yaml.safe_load(CATALOGUE.read_text(encoding="utf-8"))["checks"] for r in c["rules"]}
    assert cited and {r: cid for r, cid in cited.items() if r not in rules} == {}


def test_a_good_repository_passes_every_check(tmp_path):
    results = check(make_repo(tmp_path / "repo", {}))
    assert {r["check"]: r["status"] for r in results if r["status"] != "pass"} == {}
    assert all(set(r) >= {"check", "title", "severity", "rules", "status", "detail", "items"} for r in results)


# ------------------------------------------------------------------ load-only-in-run-operation

def test_copy_into_in_a_model_config_hook_fires(tmp_path):
    sql = "{{ config(pre_hook=\"copy into raw.t from @s\") }}\nselect source_file from {{ source('legislation_raw', 'inforce_xml') }}\n"
    r = run(tmp_path, "load_only_in_run_operation", {"models/source/legislation/src_legislation_inforce.sql": sql})
    assert r["status"] == "fired" and r["items"][0] == {"path": "models/source/legislation/src_legislation_inforce.sql", "line": 1,
                                                         "detail": "COPY INTO in a model or its config hook"}


def test_copy_into_in_a_project_hook_fires(tmp_path):
    project = "name: x\nmodels:\n  x:\n    +pre-hook:\n      - \"COPY INTO raw.t FROM @s\"\n"
    r = run(tmp_path, "load_only_in_run_operation", {"dbt_project.yml": project})
    assert r["status"] == "fired" and r["items"][0]["path"] == "dbt_project.yml" and r["items"][0]["line"] == 5


def test_copy_into_in_a_macro_or_a_model_comment_passes(tmp_path):
    sql = "-- copy into raw.t\nselect source_file from {{ source('legislation_raw', 'inforce_xml') }}\n"
    assert run(tmp_path, "load_only_in_run_operation", {"models/source/legislation/src_legislation_inforce.sql": sql})["status"] == "pass"


# ------------------------------------------------------------------ source-model-reads-only-source

def test_a_source_model_that_calls_ref_fires(tmp_path):
    sql = "select a from {{ source('legislation_raw', 'inforce_xml') }} union all select a from {{ ref('x') }}\n"
    r = run(tmp_path, "source_model_reads_only_source", {"models/source/legislation/src_legislation_inforce.sql": sql})
    assert r["status"] == "fired" and [i["detail"] for i in r["items"]] == ["a source model that calls ref()"]


def test_a_source_model_without_source_fires(tmp_path):
    r = run(tmp_path, "source_model_reads_only_source", {"models/source/legislation/src_legislation_inforce.sql": "select 1 as a\n"})
    assert r["status"] == "fired" and "does not call source()" in r["items"][0]["detail"]


def test_a_stage_model_that_reads_a_source_fires(tmp_path):
    r = run(tmp_path, "source_model_reads_only_source",
            {"models/stage/stg_legislation_items.sql": "select a from {{ source('legislation_raw', 'inforce_xml') }}\n"})
    assert r["status"] == "fired" and r["items"][0]["path"] == "models/stage/stg_legislation_items.sql"


def test_a_python_stage_model_that_reads_a_source_fires(tmp_path):
    r = run(tmp_path, "source_model_reads_only_source",
            {"models/semantic/legislation_graph.py": "def model(dbt, session):\n    return dbt.source('legislation_raw', 'inforce_xml')\n"})
    assert r["status"] == "fired" and r["items"][0] == {"path": "models/semantic/legislation_graph.py", "line": 2,
                                                         "detail": "a model outside models/source/ that calls source()"}


def test_no_models_is_not_applicable_for_the_model_checks(tmp_path):
    root = make_repo(tmp_path / "repo", {}, drop=no_models())
    for fn in ("source_model_reads_only_source", "source_model_is_thin", "model_name_matches_layer",
               "model_has_contract_and_tests", "model_has_description"):
        assert FUNCTIONS[fn](Repo(root))["status"] == "not_applicable", fn


# ------------------------------------------------------------------ source-model-is-thin

@pytest.mark.parametrize("sql, what", [
    ("select * from {{ source('legislation_raw', 'inforce_xml') }}\n", "SELECT *"),
    ("select a from {{ source('legislation_raw', 'inforce_xml') }} s join b on s.a = b.a\n", "a JOIN"),
    ("select a from {{ source('legislation_raw', 'inforce_xml') }}\nwhere a > 1\n", "a WHERE clause"),
])
def test_a_source_model_that_selects_all_joins_or_filters_fires(tmp_path, sql, what):
    r = run(tmp_path, "source_model_is_thin", {"models/source/legislation/src_legislation_inforce.sql": sql})
    assert r["status"] == "fired" and r["items"][0]["detail"] == f"{what} in a source model"


def test_count_star_and_comments_do_not_make_a_source_model_fat(tmp_path):
    sql = ("{# select * from x where y #}\n/* a join b\n where c */\n-- where d\n"
           "select count(*) as n, '-- where' as s from {{ source('legislation_raw', 'inforce_xml') }}\n")
    assert run(tmp_path, "source_model_is_thin", {"models/source/legislation/src_legislation_inforce.sql": sql})["status"] == "pass"


# ------------------------------------------------------------------ model-name-matches-layer

def test_a_model_name_with_the_prefix_of_another_layer_fires(tmp_path):
    files = {"models/stage/src_items.sql": "select 1 as a\n", "models/semantic/stg_graph.sql": "select 1 as a\n"}
    r = run(tmp_path, "model_name_matches_layer", files)
    assert r["status"] == "fired" and {i["path"] for i in r["items"]} == set(files)


def test_a_model_in_an_unknown_layer_folder_fires(tmp_path):
    r = run(tmp_path, "model_name_matches_layer", {"models/marts/legislation_x.sql": "select 1 as a\n"})
    assert r["status"] == "fired" and r["items"][0]["detail"] == "unknown layer folder: models/marts"


def test_a_semantic_model_without_a_layer_prefix_passes(tmp_path):
    r = run(tmp_path, "model_name_matches_layer", {"models/semantic/legislation_clause.sql": "select 1 as a\n"})
    assert r["status"] == "pass"


# ------------------------------------------------------------------ model-has-contract-and-tests, model-has-description

def test_a_model_without_a_yaml_entry_fires(tmp_path):
    r = run(tmp_path, "model_has_contract_and_tests", drop=["models/stage/_stg.yml"])
    assert r["status"] == "fired" and r["items"][0]["detail"] == "stg_legislation_items has no entry in a YAML properties file"


def test_a_model_without_an_enforced_contract_or_tests_fires(tmp_path):
    yml = "version: 2\nmodels:\n  - name: stg_legislation_items\n    description: x\n    config:\n      contract: {enforced: false}\n"
    r = run(tmp_path, "model_has_contract_and_tests", {"models/stage/_stg.yml": yml})
    assert r["status"] == "fired"
    assert [(i["path"], i["line"], i["detail"]) for i in r["items"]] == [
        ("models/stage/_stg.yml", 3, "stg_legislation_items has no enforced contract"),
        ("models/stage/_stg.yml", 3, "stg_legislation_items has no test")]


def test_a_model_level_test_counts_as_a_test(tmp_path):
    yml = "version: 2\nmodels:\n  - name: stg_legislation_items\n    config: {contract: {enforced: true}}\n    tests: [x]\n"
    assert run(tmp_path, "model_has_contract_and_tests", {"models/stage/_stg.yml": yml})["status"] == "pass"


def test_a_model_without_a_description_fires(tmp_path):
    r = run(tmp_path, "model_has_description", {"models/stage/_stg.yml": CONTRACT_YML.format(name="stg_legislation_items", desc="''")})
    assert r["status"] == "fired" and r["items"][0]["detail"] == "stg_legislation_items has no description"


# ------------------------------------------------------------------ source-has-freshness

def test_a_source_table_without_freshness_or_loaded_at_field_fires(tmp_path):
    yml = "version: 2\nsources:\n  - name: s\n    tables:\n      - name: a\n\n      - name: b\n        freshness: {warn_after: {count: 1, period: day}}\n"
    r = run(tmp_path, "source_has_freshness", {"models/source/legislation/_legislation__sources.yml": yml})
    assert r["status"] == "fired"
    assert [i["detail"] for i in r["items"]] == ["s.a has no freshness rule", "s.a has no loaded_at_field", "s.b has no loaded_at_field"]
    assert [i["line"] for i in r["items"]] == [5, 5, 7]     # a blank line before an entry does not move its line


def test_a_table_that_turns_off_the_source_freshness_fires(tmp_path):
    yml = SOURCES_YML + "        freshness: null\n"
    r = run(tmp_path, "source_has_freshness", {"models/source/legislation/_legislation__sources.yml": yml})
    assert r["status"] == "fired" and r["items"][0]["detail"] == "legislation_raw.inforce_xml has no freshness rule"


def test_no_sources_is_not_applicable_for_freshness(tmp_path):
    r = run(tmp_path, "source_has_freshness", drop=["models/source/legislation/_legislation__sources.yml"])
    assert r["status"] == "not_applicable"


# ------------------------------------------------------------------ macro-file-per-macro

def test_a_second_macro_in_a_file_and_an_undocumented_macro_fire(tmp_path):
    sql = GOOD["macros/load/load_raw.sql"] + "{%- macro load_raw_helper(x) -%}\n{{ x }}\n{%- endmacro %}\n"
    r = run(tmp_path, "macro_file_per_macro", {"macros/load/load_raw.sql": sql})
    assert r["status"] == "fired"
    assert [(i["line"], i["detail"]) for i in r["items"]] == [(4, "the macro load_raw_helper is in the file load_raw.sql"),
                                                              (4, "the macro load_raw_helper has no entry in a macros YAML file")]


def test_no_macros_is_not_applicable(tmp_path):
    r = run(tmp_path, "macro_file_per_macro", drop=["macros/load/load_raw.sql", "macros/load/_load__macros.yml"])
    assert r["status"] == "not_applicable"


# ------------------------------------------------------------------ no-hard-coded-database

def test_a_hard_coded_database_name_fires(tmp_path):
    sql = "select a from RAW_DB.LEGISLATION.INFORCE_XML\n"
    r = run(tmp_path, "no_hard_coded_database", {"models/stage/stg_legislation_items.sql": sql})
    assert r["status"] == "fired" and r["items"][0] == {"path": "models/stage/stg_legislation_items.sql", "line": 1,
                                                         "detail": "RAW_DB is a database name outside Jinja"}


def test_a_database_name_in_jinja_or_a_comment_passes(tmp_path):
    sql = "-- reads RAW_DB\n/* DEV_DB */\n{# PROD_DB #}\nselect a from {{ var('db', 'RAW_DB') }}.x.y\n"
    assert run(tmp_path, "no_hard_coded_database", {"models/stage/stg_legislation_items.sql": sql})["status"] == "pass"


# ------------------------------------------------------------------ no-ddl-for-platform-objects

@pytest.mark.parametrize("sql", ["create or replace stage s url='s3://b'", "CREATE STORAGE INTEGRATION i", "create role r",
                                 "create warehouse w", "create network rule n", "create secret s", "\n  grant usage on database d to role r"])
def test_ddl_for_a_platform_object_in_a_macro_fires(tmp_path, sql):
    r = run(tmp_path, "no_ddl_for_platform_objects", {"macros/load/load_raw.sql": "{% macro load_raw() %}\n" + sql + "\n{% endmacro %}\n"})
    assert r["status"] == "fired" and r["items"][0]["line"] == 2 + sql.count("\n")


def test_create_table_and_ddl_in_a_comment_pass(tmp_path):
    sql = "{% macro load_raw() %}\n-- create stage s\ncreate table if not exists t (a int)\n{% endmacro %}\n"
    assert run(tmp_path, "no_ddl_for_platform_objects", {"macros/load/load_raw.sql": sql})["status"] == "pass"


# ------------------------------------------------------------------ repository files

def test_a_missing_codeowners_file_fires_and_a_root_file_passes(tmp_path):
    assert run(tmp_path, "codeowners_present", drop=[".github/CODEOWNERS"])["status"] == "fired"
    assert run(tmp_path / "b", "codeowners_present", {"CODEOWNERS": "* @t\n"}, drop=[".github/CODEOWNERS"])["status"] == "pass"


def test_a_pr_template_without_a_test_plan_fires(tmp_path):
    r = run(tmp_path, "pr_template_has_test_plan", {".github/pull_request_template.md": "## Summary\n"})
    assert r["status"] == "fired" and r["items"][0]["path"] == ".github/pull_request_template.md"
    assert run(tmp_path / "b", "pr_template_has_test_plan", drop=[".github/pull_request_template.md"])["status"] == "fired"


def test_a_template_in_the_template_folder_with_a_test_plan_passes(tmp_path):
    r = run(tmp_path, "pr_template_has_test_plan", {".github/PULL_REQUEST_TEMPLATE/change.md": "# TEST PLAN\n"},
            drop=[".github/pull_request_template.md"])
    assert r["status"] == "pass"


def test_a_workflow_without_state_modified_plus_fires(tmp_path):
    r = run(tmp_path, "ci_builds_modified_and_dependants", {".github/workflows/ci.yml": "steps:\n  - run: dbt build\n"})
    assert r["status"] == "fired" and r["items"][0]["path"] == ".github/workflows/ci.yml"
    assert run(tmp_path / "b", "ci_builds_modified_and_dependants", drop=[".github/workflows/ci.yml"])["status"] == "fired"


def test_a_readme_without_a_maturity_word_fires(tmp_path):
    r = run(tmp_path, "readme_states_maturity", {"README.md": "# Legislation\n\nIt is productive.\n"})
    assert r["status"] == "fired"
    assert run(tmp_path / "b", "readme_states_maturity", {"readme.md": "A SANDPIT.\n"}, drop=["README.md"])["status"] == "pass"


def test_files_in_build_and_package_folders_are_not_read(tmp_path):
    files = {f"{d}/models/stage/x.sql": "select a from RAW_DB.x.y\n" for d in ("target", "dbt_packages", "logs", ".venv", "node_modules")}
    assert check_repo.check(make_repo(tmp_path / "repo", files))[8]["status"] == "pass"


# ------------------------------------------------------------------ the raw load (architecture reviews, 30 Oct 2026)

def test_raw_names_built_in_two_macros_or_read_by_a_test_fire(tmp_path):
    files = {"macros/load/load_raw_location.sql": "{% macro load_raw_location() %}{% set raw = var('legislation_raw') %}{% endmacro %}\n",
             "macros/batch/batch_files.sql": "{% macro batch_files() %}\n{% set m = var('legislation_raw').manifest %}{% endmacro %}\n",
             "tests/batch/assert_rows.sql": "{%- set raw = var('legislation_raw') %}\nselect 1 as a where false\n"}
    r = run(tmp_path, "raw_names_in_one_place", files)
    assert r["status"] == "fired" and len(r["items"]) == 3
    assert r["items"][0] == {"path": "tests/batch/assert_rows.sql", "line": 1,
                             "detail": "reads var('legislation_raw'): read a raw table or the manifest with source()"}
    assert {i["path"] for i in r["items"][1:]} == {"macros/load/load_raw_location.sql", "macros/batch/batch_files.sql"}
    assert run(tmp_path / "b", "raw_names_in_one_place", {k: v for k, v in files.items() if "location" in k})["status"] == "pass"


def test_a_raw_var_in_a_comment_does_not_count(tmp_path):
    files = {"models/stage/stg_x.sql": "-- var('legislation_raw')\n{# var('legislation_raw') #}\nselect 1 as a\n"}
    assert run(tmp_path, "raw_names_in_one_place", files)["status"] == "pass"


def test_a_load_macro_file_with_no_load_test_fires(tmp_path):
    files = {"macros/load/load_raw_plan_files.sql": "{% macro load_raw_plan_files(files) %}select 1{% endmacro %}\n",
             "tests/batch/assert_batch.sql": "{% for t in load_raw_plan_files([]) %}{% endfor %}select 1 as a where false\n"}
    r = run(tmp_path, "load_macro_has_tests", files)
    assert r["status"] == "fired" and r["items"] == [{"path": "macros/load/load_raw_plan_files.sql", "line": 1,
                                                       "detail": "no load test in tests/ calls a macro of this file (load_raw_plan_files)"}]
    files["tests/load/test_plan.py"] = "def test_plan(context):\n    context['load_raw_plan_files']([])\n"
    assert run(tmp_path / "b", "load_macro_has_tests", files)["status"] == "pass"
    assert run(tmp_path / "c", "load_macro_has_tests", drop=["macros/load/load_raw.sql"])["status"] == "not_applicable"


def test_status_words_read_in_two_modules_fire_and_a_writer_does_not_count(tmp_path):
    state = "{% macro file_state(m) %}select case when status = 'loaded' then 1 end as s from {{ m }}{% endmacro %}\n"
    writer = "{% macro outcome(r) %}\n{% set status = 'loaded' if r.ok else 'failed' %}{% endmacro %}\n"
    reader = "{% set q = run_query(\"select 1 from m where l.status in ('loaded', 'unchanged')\") %}\nselect 1 as a where false\n"
    files = {"macros/load/file_state.sql": state, "macros/load/outcome.sql": writer}
    assert run(tmp_path, "status_words_in_one_module", files)["status"] == "pass"
    r = run(tmp_path / "b", "status_words_in_one_module", {**files, "tests/load/assert_quarantine.sql": reader})
    assert r["status"] == "fired" and [(i["path"], i["line"]) for i in r["items"]] == [
        ("macros/load/file_state.sql", 1), ("tests/load/assert_quarantine.sql", 1)]


def test_a_singular_test_that_reads_a_source_fires_unless_a_macro_owns_the_read(tmp_path):
    direct = "select count(*) as n from {{ source('legislation_raw', 'batch_manifest') }}\n"
    through = "select * from ({{ load_raw_file_state(source('legislation_raw', 'batch_manifest')) }}) as f\n"
    r = run(tmp_path, "singular_test_reads_no_raw_table", {"tests/load/assert_direct.sql": direct})
    assert r["status"] == "fired" and r["items"][0]["path"] == "tests/load/assert_direct.sql"
    assert run(tmp_path / "b", "singular_test_reads_no_raw_table", {"tests/load/assert_through.sql": through})["status"] == "pass"
    generic = {"tests/generic/not_empty.sql": "{% test not_empty(model) %}select 1 from {{ source('a', 'b') }}{% endtest %}\n"}
    assert run(tmp_path / "c", "singular_test_reads_no_raw_table", generic)["status"] == "pass"


def test_a_typed_raw_table_ddl_in_a_macro_or_script_fires(tmp_path):
    ddl = ("{% macro load_raw_quarantine_ddl(name) %}\ncreate table if not exists {{ name ~ '_QUARANTINE' }} (\n"
           "  batch_id varchar not null,\n  error varchar\n)\n{% endmacro %}\n")
    r = run(tmp_path, "raw_shape_declared_once", {"macros/load/load_raw_quarantine_ddl.sql": ddl})
    assert r["status"] == "fired" and r["items"][0]["path"] == "macros/load/load_raw_quarantine_ddl.sql" and r["items"][0]["line"] == 2
    py = 'SQL = """create or replace table RAW.MANIFEST (batch_id string, status string)"""\n'
    assert run(tmp_path / "b", "raw_shape_declared_once", {"scripts/setup.py": py})["status"] == "fired"
    from_yaml = "{% macro create_raw_table_ddl(name, cols) %}\ncreate table if not exists {{ name }} (\n{{ cols | join(', ') }}\n){% endmacro %}\n"
    assert run(tmp_path / "c", "raw_shape_declared_once", {"macros/load/create_raw_table_ddl.sql": from_yaml})["status"] == "pass"
    log = "{% macro run_log() %}create table if not exists {{ target.schema }}.RUN_LOG (run_id varchar){% endmacro %}\n"
    assert run(tmp_path / "d", "raw_shape_declared_once", {"macros/run_log/run_log.sql": log})["status"] == "pass"


def test_python_tests_that_no_workflow_runs_fire(tmp_path):
    flow = {".github/workflows/ci.yml": "steps:\n  - run: dbt build --select state:modified+\n"}
    r = run(tmp_path, "python_tests_run_in_ci", flow)
    assert r["status"] == "fired" and r["items"] == [{"path": ".github/workflows/ci.yml", "line": 1, "detail": "no pytest or unittest step"}]
    assert run(tmp_path / "b", "python_tests_run_in_ci", drop=["tests/python/test_publish.py"])["status"] == "not_applicable"
    assert run(tmp_path / "c", "python_tests_run_in_ci")["status"] == "pass"


# ------------------------------------------------------------------ the script

def scope_yml(repo: Path) -> str:
    return yaml.safe_dump({"system": "toy", "target": {"repository": {"name": "toy-dbt", "path": str(repo), "ref": "main"}}})


def test_the_script_writes_conformance_json_and_md_in_the_run_folder(tmp_path, capsys):
    repo = make_repo(tmp_path / "repo", {}, drop=[".github/CODEOWNERS"])
    ws = make_run_folder(tmp_path / "ws", {"SCOPE.yml": scope_yml(repo)})
    assert main(["toy", "--workspace", str(ws.root)]) == 0
    doc = json.loads((ws.path("conformance.json")).read_text(encoding="utf-8"))
    assert doc["repository"] == "toy-dbt" and doc["checked_at"] and len(doc["results"]) == 20
    md = (ws.dir / "CONFORMANCE.md").read_text(encoding="utf-8")
    assert md.startswith("# Conformance: toy-dbt") and "For: " in md and "20 checks: 1 fired, 19 pass, 0 not applicable." in md
    assert "| codeowners-present | V-GH-1 | fired |" in md and "- `.github/CODEOWNERS:0` - no CODEOWNERS file" in md
    assert "         fired  codeowners-present: no CODEOWNERS file" in capsys.readouterr().out


def test_strict_exits_1_when_a_check_fired_and_0_when_none_fired(tmp_path):
    bad = make_repo(tmp_path / "bad", {}, drop=["README.md"])
    good = make_repo(tmp_path / "good", {})
    ws = make_run_folder(tmp_path / "ws", {})
    assert main(["toy", "--workspace", str(ws.root), "--repo", str(bad), "--strict"]) == 1
    assert main(["toy", "--workspace", str(ws.root), "--repo", str(bad)]) == 0
    assert main(["toy", "--workspace", str(ws.root), "--repo", str(good), "--strict"]) == 0
    assert json.loads((ws.path("conformance.json")).read_text(encoding="utf-8"))["repository"] == "good"


def test_repo_without_a_run_folder_prints_and_writes_nothing(tmp_path, capsys):
    repo = make_repo(tmp_path / "repo", {})
    assert main(["toy", "--workspace", str(tmp_path / "ws"), "--repo", str(repo)]) == 0
    assert "the results are not written" in capsys.readouterr().out
    assert not (tmp_path / "ws").exists()


def test_no_scope_and_no_repo_stops_the_script(tmp_path):
    with pytest.raises(SystemExit):
        main(["toy", "--workspace", str(tmp_path / "ws")])


def test_a_catalogue_function_that_does_not_exist_exits_2(tmp_path, monkeypatch):
    cat = tmp_path / "cat.yml"
    cat.write_text("checks:\n  - {id: x, title: X, function: no_such_function, severity: low, rules: [R]}\n", encoding="utf-8")
    monkeypatch.setattr(check_repo, "CATALOGUE", cat)
    ws = make_run_folder(tmp_path / "ws", {})
    assert main(["toy", "--workspace", str(ws.root), "--repo", str(make_repo(tmp_path / "repo", {}))]) == 2
    assert not (ws.path("conformance.json")).exists()
