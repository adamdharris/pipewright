"""The profile guard must keep aggregates only, and refuse a statement that it did not write."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import profileguard as pg  # noqa: E402
from pipewright.readonly import NotReadOnly, check  # noqa: E402

T = "DB.S.T"
COLS = {"ID": "NUMBER", "NAME": "TEXT", "OBJ_USER": "TEXT", "SET": "TEXT", "LOAD_TIME": "TIMESTAMP_NTZ",
        "DOC": "VARIANT", "CODE": "TEXT", "ODD": None}


def policy(**kw):
    base = dict(personal=("*_USER",), batch_columns=("LOAD_TIME",), allow_values=("CODE",))
    base.update(kw)
    return pg.Policy({T: dict(COLS), "DB.S.OTHER": {"X": "TEXT"}}, **base)


def stmt(columns, table_measures=("rows",), sample=None, p=None, table=T):
    return pg.table_statement(pg.TableSpec(table, tuple(columns), table_measures, sample), p or policy())


def test_refuses_a_table_that_is_not_in_the_evidence():
    with pytest.raises(pg.NotAllowed, match="not in the scanned"):
        stmt([("X", ("nulls",))], table="DB.S.NOPE")


def test_refuses_min_and_max_on_text_at_every_level():
    for level in pg.LEVELS:
        for m in ("min", "max"):
            with pytest.raises(pg.NotAllowed):
                stmt([("NAME", (m,))], p=policy(level=level))


def test_ranges_of_numbers_and_dates_need_level_ranges():
    with pytest.raises(pg.NotAllowed):
        stmt([("ID", ("min",))])
    sql = pg.verify(stmt([("ID", ("min", "max")), ("LOAD_TIME", ("max",))], p=policy(level="ranges")))
    assert 'min("ID")' in sql and 'max("LOAD_TIME")' in sql


def test_a_personal_column_gets_counts_only():
    for m in ("hash", "min_len", "max_len", "blanks", "p_email"):
        with pytest.raises(pg.NotAllowed):
            stmt([("OBJ_USER", (m,))])
    assert policy().allowed(T, "OBJ_USER") == {"nulls", "distinct"}


def test_the_content_hash_leaves_out_personal_columns():
    sql = pg.verify(stmt([], table_measures=("rows", "hash")))
    assert "hash_agg(*)" not in sql and '"ID"' in sql and '"OBJ_USER"' not in sql
    assert "hash_agg(*)" in pg.verify(stmt([], table_measures=("rows", "hash"), p=policy(personal=())))


def test_refuses_an_unknown_measure():
    with pytest.raises(pg.NotAllowed, match="unknown measure"):
        stmt([("NAME", ("sum",))])
    with pytest.raises(pg.NotAllowed, match="unknown table measure"):
        stmt([], table_measures=("rows", "max"))


def test_quotes_a_column_named_set_which_the_metadata_guard_refuses():
    sql = pg.verify(stmt([("SET", ("nulls", "distinct"))]))
    assert 'count_if("SET" is null)' in sql
    with pytest.raises(NotReadOnly):
        check(sql)


def test_a_quote_in_a_name_cannot_break_out():
    p = pg.Policy({'DB.S.T"X': {'A"B': "TEXT"}})
    sql = pg.verify(pg.table_statement(pg.TableSpec('DB.S.T"X', (('A"B', ("nulls",)),)), p))
    assert '"A""B"' in sql and '"T""X"' in sql


def test_verify_refuses_a_plain_string_a_forged_statement_and_a_change():
    with pytest.raises(pg.NotAllowed):
        pg.verify("select count(*) from DB.S.T")
    with pytest.raises(pg.NotAllowed):
        pg.Guarded("select 1", "table", None, {}, object())
    g = stmt([("ID", ("nulls",))])
    with pytest.raises(pg.NotAllowed):
        g.sql = "delete from DB.S.T"
    assert pg.verify(g).startswith("select ")


def test_opaque_and_unknown_types_get_nulls_only():
    assert policy().allowed(T, "DOC") == {"nulls"} and policy().allowed(T, "ODD") == {"nulls"}
    with pytest.raises(pg.NotAllowed):
        stmt([("DOC", ("hash",))])


def test_a_sample_gets_no_hash():
    with pytest.raises(pg.NotAllowed):
        stmt([("ID", ("hash",))], sample=10)
    with pytest.raises(pg.NotAllowed):
        stmt([], table_measures=("rows", "hash"), sample=10)
    with pytest.raises(pg.NotAllowed):
        stmt([("ID", ("nulls",))], sample=100)
    assert pg.verify(stmt([("ID", ("nulls",))], sample=10)).endswith("tablesample bernoulli (10)")


def test_too_many_columns_in_one_statement():
    cols = {f"C{i}": "NUMBER" for i in range(pg.MAX_COLUMNS + 1)}
    p = pg.Policy({T: cols})
    with pytest.raises(pg.NotAllowed, match="at most"):
        pg.table_statement(pg.TableSpec(T, tuple((c, ("nulls",)) for c in cols)), p)


def test_a_protected_source_stops_and_bad_settings_are_refused():
    with pytest.raises(pg.NotAllowed, match="PROTECTED"):
        pg.Policy({}, sensitivity="protected")
    with pytest.raises(pg.NotAllowed):
        pg.Policy({}, level="everything")


def test_an_excluded_table_is_refused():
    with pytest.raises(pg.NotAllowed, match="excluded"):
        stmt([("ID", ("nulls",))], p=policy(exclude=("db.s.*",)))


def test_batch_counts_only_for_batch_columns():
    sql = pg.verify(pg.batch_statement(pg.BatchSpec(T, "LOAD_TIME"), policy()))
    assert sql.startswith('select "LOAD_TIME" as batch, count(*)') and sql.endswith(f"limit {pg.MAX_BATCHES}")
    with pytest.raises(pg.NotAllowed):
        pg.batch_statement(pg.BatchSpec(T, "NAME"), policy())
    with pytest.raises(pg.NotAllowed):
        pg.batch_statement(pg.BatchSpec(T, "OBJ_USER"), policy(batch_columns=("OBJ_USER",)))


def test_top_values_need_level_allowed_and_an_allowed_column():
    with pytest.raises(pg.NotAllowed):
        pg.values_statement(pg.ValuesSpec(T, "CODE"), policy())
    assert f"limit {pg.MAX_VALUES}" in pg.verify(pg.values_statement(pg.ValuesSpec(T, "CODE"), policy(level="allowed")))
    with pytest.raises(pg.NotAllowed, match="allow_values"):
        pg.values_statement(pg.ValuesSpec(T, "NAME"), policy(level="allowed"))
    for c in ("OBJ_USER", "DOC"):           # personal or opaque, even when every column is allowed
        with pytest.raises(pg.NotAllowed):
            pg.values_statement(pg.ValuesSpec(T, c), policy(level="allowed", allow_values=("*",)))


def test_key_statements():
    sql = pg.verify(pg.key_statement(pg.KeySpec(T, ("ID", "CODE")), policy()))
    assert 'count(distinct "ID", "CODE")' in sql and '"ID" is null or "CODE" is null' in sql
    for cols in ((), ("ID", "ID"), tuple(COLS)[:6], ("DOC",)):
        with pytest.raises(pg.NotAllowed):
            pg.key_statement(pg.KeySpec(T, cols), policy())


def test_every_statement_is_one_select():
    p = policy(level="allowed")
    for g in (stmt([(c, tuple(sorted(p.allowed(T, c)))) for c in COLS], ("rows", "hash"), p=p),
              pg.key_statement(pg.KeySpec(T, ("ID",)), p), pg.batch_statement(pg.BatchSpec(T, "LOAD_TIME"), p),
              pg.values_statement(pg.ValuesSpec(T, "CODE"), p)):
        sql = pg.verify(g)
        assert sql.startswith("select ") and ";" not in sql and "\\" not in sql
