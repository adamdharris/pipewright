"""The profile step must send nothing without an approval of this exact plan and the right role."""
import json
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.core import Evidence, Workspace, layout_path  # noqa: E402
from pipewright import profileguard as pg, session  # noqa: E402
from pipewright.roles import RoleRefused  # noqa: E402
from fakes import FakeDb  # noqa: E402
import profile_db  # noqa: E402

TYPES = {"ID": "NUMBER", "NAME": "TEXT", "OBJ_USER": "TEXT", "LOAD_TIME": "TIMESTAMP_NTZ"}
BASE = {"sensitivity": "official", "personal_columns": ["*_USER"], "batch_columns": ["LOAD_TIME"]}
APPROVED = {"enabled": True, "approved_by": "tester", "approved_on": "2026-10-21", "connection": "c-profile",
            "role": "ACCOUNT_DATA_VIEWER_ROLE"}


def workspace(tmp_path, profile):
    d = tmp_path / ".modernise" / "analysis" / "sys1"
    (d / layout_path("evidence")).mkdir(parents=True)
    scope = {"system": "sys1", "databases": [{"connection": "c-meta", "databases": ["DB"]}], "profile": profile}
    (d / "SCOPE.yml").write_text(yaml.safe_dump(scope), encoding="utf-8")
    recs = [Evidence("db", "db_table", "DB.S.T", "c-meta:DB.S.T", "rows=3",
                     {"row_count": 3, "columns": list(TYPES), "column_types": TYPES}, True),
            Evidence("db", "db_table", "DB.S.SKIP_ME", "c-meta:DB.S.SKIP_ME", "rows=1",
                     {"row_count": 1, "columns": ["X"], "column_types": {"X": "TEXT"}}, True)]
    (d / layout_path("evidence") / "db.jsonl").write_text("".join(json.dumps(asdict(e)) + "\n" for e in recs), encoding="utf-8")
    return Workspace(tmp_path, "sys1")


def args(tmp_path, *more):
    return ["sys1", "--workspace", str(tmp_path), *more]


def planned(ws):
    prof = profile_db.settings(ws.scope())
    tables = profile_db.scoped_tables(ws, prof)
    types, _ = profile_db.column_types(tables, None)
    policy = pg.Policy.from_scope(prof, types)
    stmts, _ = profile_db.plan(policy, tables, prof)
    return policy, stmts, profile_db.plan_hash(stmts)


def key(sql):
    return " ".join(sql.split()).lower()


def test_plan_writes_the_statements_and_sends_nothing(tmp_path):
    ws = workspace(tmp_path, {**BASE, "exclude": ["DB.S.SKIP_*"]})
    assert profile_db.main(args(tmp_path, "--plan")) == 0
    text = (ws.path("profile_plan.sql")).read_text(encoding="utf-8")
    _, stmts, phash = planned(ws)
    assert f"Plan hash: {phash}" in text and "Skipped: DB.S.SKIP_ME: excluded" in text
    assert len(stmts) == 2 and [s.kind for s in stmts] == ["table", "batch"]
    assert not (ws.path("evidence") / "profile.jsonl").exists() and not (ws.path("profile_queries.log")).exists()


def test_not_enabled_does_nothing(tmp_path):
    ws = workspace(tmp_path, BASE)
    assert profile_db.main(args(tmp_path)) == 0
    assert not (ws.path("evidence") / "profile.jsonl").exists()


def test_enabled_without_an_approval_stops(tmp_path):
    workspace(tmp_path, {**BASE, "enabled": True})
    with pytest.raises(SystemExit, match="approved_by"):
        profile_db.main(args(tmp_path))


def offline_file(tmp_path, answers):
    f = tmp_path / "offline.json"
    f.write_text(json.dumps(answers), encoding="utf-8")
    return str(f)


def test_a_wrong_role_stops_before_any_profile_statement(tmp_path):
    workspace(tmp_path, {**BASE, **APPROVED, "approved_plan": "x"})
    off = offline_file(tmp_path, {key("select current_role() as role"): [[{"role": "DEV_ETL_ROLE"}], None]})
    with pytest.raises(SystemExit, match="DEV_ETL_ROLE"):
        profile_db.main(args(tmp_path, "--offline", off))


def test_the_profile_session_is_opened_with_the_profile_role_log_and_timeout(tmp_path, monkeypatch):
    workspace(tmp_path, {**BASE, **APPROVED, "approved_plan": "x"})
    fake = FakeDb({"current_role()": ([{"account": "A", "role": "DEV_ETL_ROLE"}], None)})
    opened, real = [], session.open

    def open_on_fake(cfg, log, **kw):
        opened.append((cfg, Path(log).name, kw))
        return real(cfg, log, adapter=fake, **kw)
    monkeypatch.setattr(session, "open", open_on_fake)
    with pytest.raises(RoleRefused, match="the role is DEV_ETL_ROLE, but SCOPE.yml names ACCOUNT_DATA_VIEWER_ROLE"):
        profile_db.main(args(tmp_path))
    assert opened == [({"connection": "c-profile", "client": "connector", "role": "ACCOUNT_DATA_VIEWER_ROLE"},
                       "profile_queries.log", {"timeout": profile_db.DEFAULTS["limits"]["statement_timeout_s"]})]
    assert all("current_" in s for s in fake.sent)                 # only the role check was sent


def test_a_changed_plan_stops(tmp_path):
    workspace(tmp_path, {**BASE, **APPROVED, "approved_plan": "0000000000000000"})
    off = offline_file(tmp_path, {key("select current_role() as role"): [[{"role": "ACCOUNT_DATA_VIEWER_ROLE"}], None]})
    with pytest.raises(SystemExit, match="plan changed"):
        profile_db.main(args(tmp_path, "--offline", off))


def test_an_approved_run_keeps_aggregates_only(tmp_path):
    ws = workspace(tmp_path, {**BASE, **APPROVED, "exclude": ["DB.S.SKIP_*"]})
    policy, stmts, phash = planned(ws)
    scope = yaml.safe_load((ws.dir / "SCOPE.yml").read_text(encoding="utf-8"))
    scope["profile"]["approved_plan"] = phash
    (ws.dir / "SCOPE.yml").write_text(yaml.safe_dump(scope), encoding="utf-8")
    value = {"rows": 3, "hash": 123, "nulls": 0, "distinct": 3, "min_len": 1, "max_len": 5, "blanks": 0}
    answers = {key("select current_role() as role"): [[{"role": "ACCOUNT_DATA_VIEWER_ROLE"}], None]}
    for s in stmts:
        if s.kind == "table":
            # ID and OBJ_USER look like keys; NAME and LOAD_TIME do not
            answers[key(pg.verify(s))] = [[{a: (2 if m == "distinct" and c in ("NAME", "LOAD_TIME") else value.get(m, 0))
                                            for a, (c, m) in s.aliases.items()}], None]
        else:
            answers[key(pg.verify(s))] = [[{"batch": "2026-10-01 10:00:00", "n_rows": 2}, {"batch": "2026-09-01 10:00:00", "n_rows": 1}], None]
    k = pg.key_statement(pg.KeySpec("DB.S.T", ("ID",)), policy)
    answers[key(pg.verify(k))] = [[{"n_rows": 3, "n_distinct": 3, "n_null": 0}], None]
    assert profile_db.main(args(tmp_path, "--offline", offline_file(tmp_path, answers))) == 0

    ev = [json.loads(l) for l in (ws.path("evidence") / "profile.jsonl").read_text(encoding="utf-8").splitlines()]
    by = {}
    for e in ev:
        by.setdefault(e["kind"], []).append(e)
    t = by["profile_table"][0]["attrs"]
    assert t["rows"] == 3 and t["content_hash"] == "123" and t["hash_leaves_out"] == ["OBJ_USER"]
    user = next(e for e in by["profile_column"] if e["subject"] == "DB.S.T.OBJ_USER")["attrs"]
    assert user["personal"] and user["hash"] is None and user["patterns"] == {} and user["min_len"] is None
    idk = next(e for e in by["profile_key"] if e["attrs"]["columns"] == ["ID"])["attrs"]
    assert idk["unique"] and idk["exact"]
    b = by["profile_batch"][0]["attrs"]
    assert b["newest"] == "2026-10-01 10:00:00" and b["gap_days"] == {"min": 30.0, "median": 30.0, "max": 30.0}
    assert by["profile_skipped"][0]["subject"] == "DB.S.SKIP_ME"
    search = by["profile_search"][0]["attrs"]
    assert search["approved_plan"] == phash and search["role"] == "ACCOUNT_DATA_VIEWER_ROLE"
    # the keys that failed in the offline file are errors, not results
    assert search["errors"] >= 1
    assert all(e["source"] == "db" and e["relevant"] for e in ev)
