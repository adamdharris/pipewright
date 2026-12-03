"""A database session checks its role first, guards and logs each statement, and fails when its client cannot connect."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import session  # noqa: E402
from pipewright.profileguard import NotAllowed  # noqa: E402
from pipewright.readonly import NotReadOnly  # noqa: E402
from pipewright.roles import RoleRefused  # noqa: E402
from fakes import FakeDb  # noqa: E402


def db(role, secondary='{"roles":"","value":""}', secondary_err=None, **answers):
    return FakeDb({"current_role()": ([{"account": "A", "role": role}], None),
                   "current_secondary_roles()": ([], secondary_err) if secondary_err else ([{"secondary": secondary}], None),
                   **answers}, default=([], "no answer"))


def test_the_role_is_checked_before_anything_else():
    fake = db("ACCOUNTADMIN")
    with pytest.raises(RoleRefused, match="the role ACCOUNTADMIN is an admin role"):
        session.open({"connection": "c"}, None, adapter=fake)
    assert "current_role()" in fake.sent[0] and "current_account()" in fake.sent[0]    # the first statement, with the context
    assert fake.sent[1:] == ["select current_secondary_roles() as secondary"]           # then nothing but the role check
    with pytest.raises(RoleRefused, match="admin role SYSADMIN"):
        session.open({"connection": "c", "role": "VIEWER"}, None, adapter=db("VIEWER", '{"roles":"SYSADMIN","value":"ALL"}'))
    with pytest.raises(RoleRefused, match="SCOPE.yml names VIEWER"):
        session.open({"connection": "c", "role": "VIEWER"}, None, adapter=db("DEV_ETL_ROLE"))
    assert issubclass(RoleRefused, SystemExit)          # a script stops with the message, even if nothing catches it


def test_the_session_keeps_what_the_role_check_read_and_what_it_cannot_confirm(capsys):
    s = session.open({"connection": "c"}, None, adapter=db("VIEWER", secondary_err="unknown function"))
    assert (s.role, s.secondary, s.context, s.checked) == ("VIEWER", None, {"account": "A", "role": "VIEWER"}, True)
    assert s.notes == ["SCOPE.yml names no assessment role for connection c. The session role is VIEWER.",
                       "the secondary roles of connection c cannot be read"]
    s = session.open({"connection": "c", "role": "viewer"}, None, adapter=db("VIEWER", '{"roles":"ANALYST","value":"ALL"}'))
    assert s.notes == ["connection c has secondary roles: ANALYST. The session can do more than VIEWER."]
    assert "warning:" in capsys.readouterr().out


def test_each_statement_is_guarded_and_logged(tmp_path):
    log = tmp_path / "q.log"
    fake = db("VIEWER", **{"information_schema.tables": ([{"TABLE_NAME": "T"}], None), "show pipes": ([], "Insufficient privileges")})
    s = session.open({"connection": "c", "role": "VIEWER"}, log, adapter=fake)
    sent = len(fake.sent)
    with pytest.raises(NotReadOnly):
        s.query("drop table db.s.t")
    with pytest.raises(NotAllowed):
        s.profile("select count(*) from db.s.t")      # a plain string, not a statement from profileguard
    assert len(fake.sent) == sent                      # a refused statement is never sent
    assert s.query("select table_name from db.information_schema.tables") == ([{"TABLE_NAME": "T"}], None)
    assert s.query("show pipes in database db") == ([], "Insufficient privileges")   # a failed statement is a fact
    recs = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
    assert [(r["connection"], r["rows"], r["error"]) for r in recs[-2:]] == [("c", 1, None), ("c", None, "Insufficient privileges")]
    assert len(recs) == len(fake.sent)                # the role check statements are in the log too


def test_an_offline_session_replays_the_inventory_logs_nothing_and_is_not_checked(tmp_path):
    s = session.open({"connection": "c"}, tmp_path / "q.log", offline={"show tasks in database db": [[{"name": "T"}], None]})
    assert (s.engine, s.checked, s.role, s.context) == ("offline", False, None, None)
    assert s.notes == ["offline: the session role is not checked"]
    assert s.query("show  tasks in DATABASE db") == ([{"name": "T"}], None)
    assert s.query("show pipes in database db") == ([], "not in offline inventory")
    with pytest.raises(NotReadOnly):
        s.query("drop table db.s.t")
    assert not (tmp_path / "q.log").exists()


def snow(monkeypatch, role="VIEWER"):
    """The snow CLI, answering the role check."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd[-1])
        out = json.dumps([{"ROLE": role, "ACCOUNT": "A"}] if "current_role()" in cmd[-1] else [{"SECONDARY": '{"roles":""}'}])
        return subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.setattr(session.subprocess, "run", run)
    return calls


def test_the_cli_is_used_only_when_the_connector_is_not_installed(monkeypatch, tmp_path, capsys):
    snow(monkeypatch)
    monkeypatch.setattr(session, "clients", lambda: ["cli"])
    s = session.open({"connection": "c1", "role": "VIEWER"}, tmp_path / "q.log")
    assert isinstance(s._a, session.SnowflakeCLI) and s.role == "VIEWER"
    assert "snowflake-connector-python is not installed" in s.notes[0] and "warning:" in capsys.readouterr().out
    s.close()

    def refuse(conn, timeout):
        raise RuntimeError("Incorrect username or password was specified.")
    monkeypatch.setattr(session, "clients", lambda: ["connector", "cli"])
    monkeypatch.setattr(session, "SnowflakeConnector", refuse)
    with pytest.raises(session.ConnectError, match="the connector cannot connect .Incorrect username"):
        session.open({"connection": "c2"}, None)       # a bad password is not hidden behind the CLI
    monkeypatch.setattr(session, "clients", lambda: [])
    with pytest.raises(session.ConnectError, match="no Snowflake client"):
        session.open({"connection": "c3"}, None)
    with pytest.raises(session.ConnectError, match="no adapter for engine postgres"):
        session.open({"connection": "c4", "engine": "postgres"}, None)


def test_a_live_session_is_kept_until_it_is_closed(monkeypatch, tmp_path):
    calls = snow(monkeypatch)
    monkeypatch.setattr(session, "clients", lambda: ["cli"])
    cfg = {"connection": "kept", "client": "cli", "role": "VIEWER"}
    with session.open(cfg, tmp_path / "q.log") as s:
        assert session.open(cfg, tmp_path / "q.log") is s and len(calls) == 2    # one role check
        assert session.open(cfg, tmp_path / "q.log", timeout=60) is not s       # another timeout, another session
    assert session.open(cfg, tmp_path / "q.log") is not s                       # closed: the next open checks again
    assert len(calls) == 6
    session.close_all()


def test_the_cli_output_becomes_rows_or_the_error_line():
    assert session.parse_cli(0, 'note\n[{"NAME": "T", "Rows": 3}]', "") == ([{"name": "T", "rows": 3}], None, None)
    assert session.parse_cli(0, '{"NAME": "T"}', "") == ([{"name": "T"}], None, None)
    assert session.parse_cli(1, "", "starting\n002003 (42S02): SQL compilation error: Object does not exist\ndone")[1] \
        == "002003 (42S02): SQL compilation error: Object does not exist"
    assert session.parse_cli(1, "", "")[1] == "no output"
    assert session.parse_cli(0, "[not json", "")[1].startswith("json: ")
