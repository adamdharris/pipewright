"""A run must never use an admin role, and must use the assessment role that SCOPE.yml names."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preflight  # noqa: E402
from pipewright import session  # noqa: E402
from pipewright.roles import parse_secondary, refusal, write_grants  # noqa: E402
from fakes import FakeDb  # noqa: E402


def Fake(answers):
    return FakeDb(answers, default=([], "no answer"))


def role_answers(role, secondary='{"roles":"","value":""}', secondary_err=None):
    return {"current_role()": ([{"role": role}], None),
            "current_secondary_roles()": ([], secondary_err) if secondary_err else ([{"secondary": secondary}], None)}


def test_the_refusal_rules():
    assert refusal("ACCOUNTADMIN", [], None) == "the role ACCOUNTADMIN is an admin role"
    assert refusal("sysadmin", [], None) == "the role SYSADMIN is an admin role"
    assert refusal("VIEWER", ["ANALYST", "SECURITYADMIN"], None) == "the secondary roles include the admin role SECURITYADMIN"
    assert refusal("DEV_ETL_ROLE", [], "account_viewer_role") == "the role is DEV_ETL_ROLE, but SCOPE.yml names ACCOUNT_VIEWER_ROLE"
    assert refusal("", [], None) == "the session has no role"
    assert refusal("account_viewer_role", None, "ACCOUNT_VIEWER_ROLE") is None


def test_secondary_roles_are_parsed_or_unknown():
    assert parse_secondary('{"roles":"A,B","value":"ALL"}') == ["A", "B"]
    assert parse_secondary('{"roles":"","value":""}') == [] and parse_secondary(None) == []
    assert parse_secondary("not json") is None


def test_write_grants_and_inherited_roles():
    rows = [{"privilege": "OWNERSHIP", "granted_on": "TABLE", "name": "DB.S.T"}, {"privilege": "SELECT", "granted_on": "TABLE", "name": "DB.S.U"},
            {"privilege": "CREATE TABLE", "granted_on": "SCHEMA", "name": "DB.S"}, {"privilege": "USAGE", "granted_on": "ROLE", "name": "reader"}]
    writes, inherited = write_grants(rows)
    assert [w["privilege"] for w in writes] == ["OWNERSHIP", "CREATE TABLE"] and inherited == ["READER"]


def preflight_role(rows):
    db = session.open({"connection": "c", "role": "R"}, None, adapter=Fake({**role_answers("R"), "show grants to role": (rows, None)}))
    return preflight.role_check("c", "R", db)


def test_preflight_fails_a_role_with_write_grants_and_assess_is_not_ready():
    c = preflight_role([{"privilege": "OWNERSHIP", "granted_on": "TABLE", "name": "DB.S.T"}])
    assert c["id"] == "role:c" and c["status"] == "fail" and "can change pipeline objects" in c["found"]
    assert preflight_role([{"privilege": "USAGE", "granted_on": "ROLE", "name": "X"}])["status"] == "warn"
    assert preflight_role([{"privilege": "SELECT", "granted_on": "TABLE", "name": "DB.S.T"}])["status"] == "ok"
    pf = {"checks": [preflight.chk("python", "Python", "ok", ""), c]}
    r = preflight.readiness(pf, {"source_status": {"choice": "existing"}}, [])
    assert r["ASSESS"]["verdict"] == "not_ready" and "Assessment role for c" in r["ASSESS"]["why"]


def test_preflight_reports_a_refused_role_as_a_role_check(tmp_path):
    scope = {"seeds": {"keywords": ["x"]}, "databases": [{"connection": "c", "databases": ["DB"]}]}
    _, checks = preflight.db_checks(scope, tmp_path / "q.log", connect=lambda cfg, log: session.open(cfg, log, adapter=Fake(role_answers("ACCOUNTADMIN"))))
    assert [(x["id"], x["status"]) for x in checks] == [("role:c", "fail")] and "ACCOUNTADMIN" in checks[0]["found"]
