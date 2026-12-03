"""A source that the role cannot read must give an UNKNOWN, never "searched, none found"."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_claims import generate, validate  # noqa: E402
from pipewright import session, sources  # noqa: E402
from pipewright.core import EvidenceLog, Relevance  # noqa: E402
from discover_db import DBScanner  # noqa: E402
from run_checks import Ctx, not_readable  # noqa: E402
from fakes import FakeDb as Fake  # noqa: E402


DENIED = ([], "SQL access control error: Insufficient privileges")
CFG = {"connection": "c", "databases": ["DB"], "account_level": False}


def live(**answers):
    """A session whose role check passes, on a fake adapter."""
    return session.open(CFG, None, adapter=Fake({"current_role()": ([{"account": "A", "role": "viewer"}], None), **answers}))


def test_the_probe_reads_each_source_once_for_each_database():
    res = sources.probe(live(**{"account_usage.query_history": DENIED}), ["DB1", "DB2"])
    assert len(res) == 5 * 2 + 4                       # 5 database sources in 2 databases, and 4 account sources
    assert sources.unreadable(res) == {"query_history": ["account"]}
    assert sources.summary(res).startswith("the role cannot read: ACCOUNT_USAGE.QUERY_HISTORY (account)")
    assert sources.summary(sources.probe(live(), ["DB1"])) == "the role can read all 9 sources"


def scanner(db):
    return DBScanner(CFG, db, Relevance(["x"]), EvidenceLog(Path("unused.jsonl")), set())


def test_a_failed_show_is_not_searched_none_and_the_probe_is_evidence():
    fake = Fake({"current_role()": ([{"account": "A", "role": "viewer"}], None), "show pipes": DENIED,
                 "account_usage.access_history": DENIED})
    s = scanner(session.open(CFG, None, adapter=fake))
    s.run()
    ev = list(s.log.items.values())
    none = {e.subject: e.attrs for e in ev if e.kind == "searched_none"}
    assert "DB tasks" in none and none["DB tasks"]["seen_by_role"] == "VIEWER"     # an empty SHOW that ran: none found, by this role
    assert "DB pipes" not in none                                                     # a failed SHOW: no "none found"
    assert any(e.kind == "db_query_error" and e.subject == "DB pipes" for e in ev)    # build_claims makes an UNKNOWN of it
    probe = {e.subject: e.attrs for e in ev if e.kind == "db_source"}
    assert probe["show_pipes DB"]["readable"] is False and probe["access_history account"]["readable"] is False
    assert probe["show_tasks DB"]["readable"] is True and probe["show_tasks DB"]["role"] == "VIEWER"


def test_an_offline_replay_records_no_probe():
    s = scanner(session.open(CFG, None, offline={}))
    s.run()
    assert not [e for e in s.log.items.values() if e.kind == "db_source"]


def probe_ev(i, source, readable):
    return {"id": i, "kind": "db_source", "attrs": {"source": source, "readable": readable}}


MODEL = {"entities": [], "relations": []}


def test_a_check_that_needs_an_unreadable_source_does_not_run():
    c = Ctx(MODEL, [probe_ev("D-1", "show_tasks", False), probe_ev("D-2", "show_pipes", True)])
    r = not_readable(c, ["show_tasks", "show_pipes"])
    assert r["status"] == "not_applicable" and r["unreadable"] == ["show_tasks"] and r["evidence"] == ["D-1"]
    assert r["detail"] == "the role could not read: SHOW TASKS"
    assert not_readable(c, ["show_pipes"]) is None and not_readable(Ctx(MODEL, []), ["show_tasks"]) is None


def test_the_check_that_did_not_run_gives_a_valid_unknown():
    r = {"check": "no-orchestration", "title": "No orchestration", "status": "not_applicable", "subjects": [], "evidence": ["D-1"],
         "detail": "the role could not read: SHOW TASKS", "unreadable": ["show_tasks"]}
    checks = {"results": [r]}
    claims = [c for c in generate(MODEL, {"rows": []}, checks, [probe_ev("D-1", "show_tasks", False)]) if c["checks"] == ["no-orchestration"]]
    assert [c["id"] for c in claims] == ["U-no-orchestration-not-readable"]
    u = claims[0]
    assert u["class"] == "UNKNOWN" and "ACCOUNT_VIEWER_ROLE" in u["resolve_by"]
    assert u["statement"] == "No orchestration: not known, because the role could not read: SHOW TASKS."
    v = validate(claims, MODEL, {"D-1"}, checks)
    assert v["valid"] is True, v["errors"]
