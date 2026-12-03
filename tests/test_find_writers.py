"""The writer lookup must stay read-only, keep only producing statements, and keep no user names."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.core import read_evidence  # noqa: E402
from pipewright.readonly import check  # noqa: E402
from fakes import ROLE, FakeDb, on_fake  # noqa: E402
from find_writers import exact_sql, main, producing, text_sql  # noqa: E402
from runfolder import make_run_folder  # noqa: E402


def test_both_queries_pass_the_read_only_guard():
    assert check(exact_sql("DB.S.T")) and check(text_sql("T"))


def test_queries_do_not_select_user_names():
    for sql in (exact_sql("DB.S.T"), text_sql("T")):
        assert "count(distinct" in sql and ", user_name" not in sql and "qh.user_name," not in sql


def test_quotes_cannot_break_out_of_the_literal():
    sql = exact_sql("DB.S.T'; drop table x; --")
    assert "= 'DB.S.Tdroptablex'" in sql and ";" not in sql and check(sql)


def test_only_producing_statements_are_kept():
    assert producing({"query_type": "CREATE_TABLE_AS_SELECT"}) and producing({"query_type": "INSERT"})
    assert not producing({"query_type": "SELECT"}) and not producing({"query_type": "DROP"}) and not producing({})


def test_each_object_without_code_is_looked_up_through_the_session_of_its_connection(tmp_path, monkeypatch):
    scope = "seeds: {keywords: [t]}\ndatabases:\n  - {connection: c, role: VIEWER, databases: [DB]}\n"
    ws = make_run_folder(tmp_path, {"SCOPE.yml": scope})
    (ws.path("evidence")).mkdir()
    (ws.path("evidence") / "lookup.jsonl").write_text("".join(json.dumps({"id": i, "kind": "no_reference_found", "subject": s}) + "\n"
                                                              for i, s in (("L-1", "DB.S.T"), ("L-2", "DB.S.U"), ("L-3", "OTHER.S.V"))), encoding="utf-8")
    wrote = [{"query_type": "INSERT", "role_name": "ETL", "warehouse_name": "WH", "queries": 4, "users": 1, "sample_text": "insert into t"}]
    fake = FakeDb({**ROLE, "objectName::string = 'DB.S.T'": (wrote, None)})
    on_fake(monkeypatch, fake)
    assert main(["toy", "--workspace", str(tmp_path)]) == 0
    ev = {(e["kind"], e["subject"]) for e in read_evidence(ws) if e["kind"].startswith("db_writer")}
    assert ev == {("db_writer", "DB.S.T"), ("db_writer_not_found", "DB.S.U"), ("db_writer_not_found", "OTHER.S.V")}
    assert "current_role()" in fake.sent[0]                              # the role check comes first
    assert len((ws.path("db_queries.log")).read_text(encoding="utf-8").splitlines()) == len(fake.sent)
