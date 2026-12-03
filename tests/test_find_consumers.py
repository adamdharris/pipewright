"""The consumer search reads ACCESS_HISTORY through the session: read only, no user names, a failed read is a fact."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.core import EvidenceLog  # noqa: E402
from pipewright.readonly import check  # noqa: E402
from fakes import ROLE, FakeDb, on_fake  # noqa: E402
from find_consumers import client_name, reader_sql, scan_db  # noqa: E402
from runfolder import make_run_folder  # noqa: E402


def test_the_reader_query_is_read_only_and_keeps_no_user_names():
    sql = reader_sql("DB'; drop table x; --")
    assert check(sql) and "ilike 'DBdroptablex.%'" in sql
    assert "count(distinct qh.user_name)" in sql and "qh.user_name," not in sql


def test_the_client_loses_its_version():
    assert client_name("PythonConnector 3.12.0") == "PythonConnector"
    assert client_name("JDBC/v3.14.4") == "JDBC" and client_name("") == "unknown client"


def test_the_readers_of_the_pipeline_objects_become_evidence(tmp_path, monkeypatch):
    ws = make_run_folder(tmp_path, {})
    read = [{"object_name": "DB1.S.T", "role_name": "BI", "warehouse_name": "WH", "client": "PythonConnector 3.12.0", "queries": 7, "users": 2},
            {"object_name": "DB1.S.NOT_IN_PIPELINE", "role_name": "BI", "warehouse_name": "WH", "client": "", "queries": 1, "users": 1}]
    fake = FakeDb({**ROLE, "ilike 'DB1.%'": (read, None), "ilike 'DB2.%'": ([], "Insufficient privileges")})
    on_fake(monkeypatch, fake)
    log = EvidenceLog(ws.path("evidence", "consumers.jsonl"))
    scope = {"databases": [{"connection": "c", "role": "VIEWER", "databases": ["DB1", "DB2"]}]}
    out = scan_db(scope, {"DB1.S.T"}, log, ws)
    assert out == {"databases": ["DB1"], "errors": 1, "pairs": 1}
    ev = {e.kind: e for e in log.items.values()}
    assert ev["db_reader"].subject == "DB1.S.T" and ev["db_reader"].attrs["client"] == "PythonConnector"
    assert ev["db_query_error"].subject == "readers of DB2"                  # an UNKNOWN later, not "no readers"
    assert "current_role()" in fake.sent[0]                                   # the role check comes first
