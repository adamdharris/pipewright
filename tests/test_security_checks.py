"""The access and secret checks must compare only what the scan read, and must never report a secret value."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_checks import Ctx, grants_in_code_vs_database, secret_file_in_git, write_access_outside_pipeline_roles  # noqa: E402


def ent(i, t, name=None, evidence=(), **a):
    return {"id": i, "type": t, "name": name or i.split(":", 1)[1], "status": "exists", "attrs": a, "evidence": list(evidence)}


def grant(role, priv, to, ev):
    return {"id": f"g:{role}:{priv}:{to}", "type": "granted", "from": f"role:{role}", "to": to, "confidence": "observed",
            "evidence": [ev], "attrs": {"privilege": priv}}


MODEL = {
    "context": {"role": "ETL_ROLE"},
    "entities": [ent("role:ETL_ROLE", "role", evidence=["D-role-etl"]), ent("role:READER", "role"), ent("role:ACCOUNTADMIN", "role"),
                 ent("db:DB", "database"), ent("schema:DB.RAW", "schema"), ent("schema:DB.OLD", "schema"),
                 ent("obj:DB.RAW.T", "table"), ent("env:dev", "environment", "dev", role="DEV_ROLE"), ent("repo:r1", "repository")],
    "relations": [grant("ETL_ROLE", "OWNERSHIP", "obj:DB.RAW.T", "D-role-grant"),
                  grant("ETL_ROLE", "USAGE", "schema:DB.RAW", "D-schema-grant"),
                  grant("READER", "USAGE", "schema:DB.RAW", "D-schema-grant-2"),
                  grant("ACCOUNTADMIN", "OWNERSHIP", "schema:DB.OLD", "D-schema-grant-3")],
}
DB_EVIDENCE = [{"id": "D-role-etl", "kind": "db_role"}, {"id": "D-role-grant", "kind": "db_role_grant"},
               {"id": "D-schema-grant", "kind": "db_grant"}, {"id": "D-schema-grant-2", "kind": "db_grant"},
               {"id": "D-schema-grant-3", "kind": "db_grant"}]


def code_grant(i, role, privileges, on):
    return {"id": i, "kind": "grant", "relevant": True, "subject": role, "location": f"r1:grants.sql:{i[-1]}",
            "attrs": {"privileges": privileges, "on": on, "file_kind": "sql"}}


def test_a_code_grant_is_compared_only_where_the_scan_read_the_grants():
    ev = DB_EVIDENCE + [
        code_grant("G-1", "etl_role", "ownership", "table DB.RAW.T"),            # matches: the role was read
        code_grant("G-2", "ETL_ROLE", "insert, ownership", "DB.RAW.T"),        # no type: a table. INSERT is missing
        code_grant("G-3", "READER", "usage", "schema DB.RAW"),                  # matches: the schema grants were read
        code_grant("G-4", "READER", "select", "table DB.RAW.T"),                # READER was not read: not compared
        code_grant("G-5", "ETL_ROLE", "select", "all tables in schema DB.RAW"),  # not compared
        code_grant("G-6", "ETL_ROLE", "select", '"SRC"."SALES"'),               # not in the database model
        code_grant("G-7", "ETL_ROLE", "all privileges", "schema DB.RAW")]
    r = grants_in_code_vs_database(Ctx(MODEL, ev))
    assert r["status"] == "fired" and r["items"] == [{"role": "ETL_ROLE", "privilege": "INSERT", "object": "DB.RAW.T", "at": "r1:grants.sql:2"}]
    assert r["evidence"] == ["G-2"] and r["subjects"] == ["obj:DB.RAW.T", "role:ETL_ROLE"]
    assert r["detail"].startswith("privileges granted in code but not in the database: 1; matching: 3")
    for part in ("all or future grants 1", "all privileges 1", "grants of the role or the object not read 1", "object not in the database model 1"):
        assert part in r["detail"]


def test_no_comparable_code_grant_is_not_applicable():
    r = grants_in_code_vs_database(Ctx(MODEL, DB_EVIDENCE + [code_grant("G-1", "READER", "select", "table DB.RAW.T")]))
    assert r["status"] == "not_applicable" and "grants of the role or the object not read 1" in r["detail"]


def test_ownership_outside_the_pipeline_roles_fires():
    r = write_access_outside_pipeline_roles(Ctx(MODEL, DB_EVIDENCE))
    assert r["status"] == "fired"
    assert r["items"] == [{"role": "ACCOUNTADMIN", "privilege": "OWNERSHIP", "object": "DB.OLD", "type": "schema"}]   # USAGE is not write
    assert r["detail"].endswith("(DEV_ROLE, ETL_ROLE): 1, to ACCOUNTADMIN") and r["evidence"] == ["D-schema-grant-3"]


def test_no_pipeline_role_is_not_applicable():
    model = {**MODEL, "context": {}, "entities": [e for e in MODEL["entities"] if e["type"] != "environment"]}
    assert write_access_outside_pipeline_roles(Ctx(model, DB_EVIDENCE))["status"] == "not_applicable"


def secret(i, path, tracked, keys):
    return {"id": i, "kind": "secret_file", "relevant": True, "subject": path, "location": f"r1:{path}:0",
            "excerpt": f"secret-type file; keys: {', '.join(keys)}", "attrs": {"tracked": tracked, "key_names": keys}}


def test_only_a_tracked_secret_file_fires_and_no_key_name_is_reported():
    untracked = [secret("S-1", ".env", False, ["DB_PASSWORD"])]
    r = secret_file_in_git(Ctx(MODEL, untracked))
    assert r["status"] == "pass" and r["detail"].endswith("working copies: 1")
    r = secret_file_in_git(Ctx(MODEL, untracked + [secret("S-2", "conf/creds.json", True, ["API_TOKEN", "USER"])]))
    assert r["status"] == "fired" and r["evidence"] == ["S-2"] and r["subjects"] == ["repo:r1"]
    assert r["items"] == [{"repository": "r1", "path": "conf/creds.json", "keys": 2}]
    assert "API_TOKEN" not in str(r) and "DB_PASSWORD" not in str(r)
