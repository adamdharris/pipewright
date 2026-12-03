"""Unit tests for the engine-neutral scanner and the read-only guard."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import readonly, sqlscan  # noqa: E402


def test_cypher_is_detected():
    assert sqlscan.looks_like_cypher("MATCH (n:Thing) DETACH DELETE n")
    assert sqlscan.looks_like_cypher("CREATE CONSTRAINT c IF NOT EXISTS FOR (n:X) REQUIRE n.id IS UNIQUE")
    assert not sqlscan.looks_like_cypher("select * from db.s.t")
    assert not sqlscan.looks_like_cypher("copy into t from (select $1 from @s)")


def test_placeholder_is_not_a_table_name():
    names = [s.subject for s in sqlscan.scan_sql("CREATE TABLE IF NOT EXISTS {X} (a int)") if s.kind == "ddl"]
    assert names == []


def test_copy_options_and_mode():
    sql = """create or replace table acme_raw.T (a int);
copy into db.acme_raw.T
from @stg.S
FILE_FORMAT = (FORMAT_NAME = stg.CSV, TRIM_SPACE = TRUE)
PATTERN = '.*/T.csv.gz'
MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE
INCLUDE_METADATA = (SOURCE_FILENAME = METADATA$FILENAME);"""
    copy = [s for s in sqlscan.scan_sql(sql) if s.kind == "copy_into"][0]
    assert copy.subject == "db.acme_raw.T"
    assert copy.attrs["mode"].startswith("replace")
    assert copy.attrs["options"]["pattern"] == "'.*/T.csv.gz'"
    assert "match_by_column_name" in copy.attrs["options"]
    assert "METADATA$FILENAME" in copy.attrs["metadata_columns"]


def test_copy_transform_form():
    sql = "COPY INTO RAW.T FROM (select $1, metadata$filename FROM @db.stg.S/T.csv.gz (FILE_FORMAT => stg.F));"
    copy = [s for s in sqlscan.scan_sql(sql) if s.kind == "copy_into"][0]
    assert copy.attrs["transform"] is True
    assert copy.attrs["stage_paths"] == ["/T.csv.gz"]
    assert copy.attrs["mode"].startswith("append")


@pytest.mark.parametrize("sql", ["show tables in database d", "describe integration i", "list @db.s.stage",
                                 "select * from d.information_schema.tables"])
def test_guard_allows_metadata(sql):
    readonly.check(sql)


@pytest.mark.parametrize("sql", ["copy into t from @s", "select * from d.s.t", "list @s; drop table x",
                                 "create table x (a int)", "select 1; delete from t"])
def test_guard_refuses_writes_and_data(sql):
    with pytest.raises(readonly.NotReadOnly):
        readonly.check(sql)


# ------------------------------------------------------------------ templated COPY INTO targets (dbt Jinja)

LOAD_MACRO = """{% macro load_raw(name) %}
  {% set table = source('legislation', name) %}
  create or replace table {{ table }} using template (select 1);
  copy into {{ table }} from @DB.RAW.LANDING/{{ name }}.jsonl
{% endmacro %}"""


def test_a_jinja_target_matches_its_own_preparation_statement():
    # catches: \b around "{{ table }}", which never matches next to a brace, so a recreated table reads as "append"
    assert sqlscan.load_mode("create or replace table {{ table }} using template (", "{{ table }}") == "replace (table recreated before load)"
    assert sqlscan.load_mode("truncate table {{table}};", "{{ table }}") == "replace (rows removed before load)"
    assert sqlscan.load_mode("create or replace table {{ other_table }};", "{{ table }}").startswith("append")
    assert sqlscan.load_mode('create or replace table "RAW"."T";', '"RAW"."T"') == "replace (table recreated before load)"
    assert sqlscan.load_mode("create or replace table raw.tt;", "raw.t").startswith("append")


def test_a_jinja_target_set_to_a_source_names_the_source_or_the_macro_parameter():
    copy = next(s for s in sqlscan.scan_sql(LOAD_MACRO) if s.kind == "copy_into")
    assert copy.attrs["mode"] == "replace (table recreated before load)"
    assert copy.attrs["target_binding"] == {"call": "source", "args": ["legislation", {"param": 0}], "macro": "load_raw"}
    literal = "{% set t = source('raw', 'acts') %}\ncopy into {{ t }} from @s"
    assert next(s for s in sqlscan.scan_sql(literal) if s.kind == "copy_into").attrs["target_binding"] == {"call": "source", "args": ["raw", "acts"]}
    loop = "{% for n in names %}{% set t = source('raw', n) %}\ncopy into {{ t }} from @s{% endfor %}"
    assert "target_binding" not in next(s for s in sqlscan.scan_sql(loop) if s.kind == "copy_into").attrs   # n: only the run knows it
    assert sqlscan.macro_call_args("\"{{ load_raw('acts') }}\" {{ load_raw(var('x')) }}", "load_raw") == [["acts"], [None]]
