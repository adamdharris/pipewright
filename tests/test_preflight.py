"""The preflight must find prior work, check the answer on the source status against it, stay read-only,
keep every answer word for word, and never overwrite a scope."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preflight  # noqa: E402
from pipewright.core import layout_path  # noqa: E402
from pipewright import session  # noqa: E402


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def tree(tmp: Path) -> Path:
    root = tmp / "root"
    repo = root / "org" / "loader"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    write(repo / "load.sql", "-- loads legislation\ncopy into raw.raw_legislation_xml from @stg;\n")
    write(repo / "terraform" / "s3.tf", 'bucket = "legislation"\n')
    write(repo / ".venv" / "lib.py", "legislation = 1\n")                 # skipped folder
    write(repo / ".env", "LEGISLATION_TOKEN=abc\n")                        # secret file
    write(repo / "fixtures" / "legislation" / "sec.31.xml", '<?xml version="1.0"?>\n<clause xmlns="urn:x">text</clause>\n')
    write(root / "notes" / "design.md", "The source is api.example.gov.au.\n")
    write(root / "notes" / "other.md", "A legislative note.\n")              # 'legislative' is not the whole word 'legislation'
    wt = root / "loader-wt"
    write(wt / ".git", "gitdir: elsewhere\n")                              # a worktree
    write(wt / "load.sql", "legislation\n")
    return root


def scope(root: Path, **kw) -> dict:
    s = {"system": "leg", "title": "Legislation", "seeds": {"keywords": ["legislation"], "hints": ["api.example.gov.au"]},
         "source": {"samples": []}, "repositories": [], "databases": [], "search_roots": [root.as_posix()], "target": {"file": "TARGET.yml"}}
    s.update(kw)
    return s


def test_search_groups_hits_by_repository_and_skips_worktrees_venvs_and_secrets(tmp_path):
    root = tree(tmp_path)
    pw = preflight.search_prior_work(scope(root), [tmp_path / "ws"])
    by = {g["name"]: g for g in pw["groups"]}
    assert set(by) == {"org/loader", "notes"}
    loader = by["org/loader"]
    assert loader["git"] and loader["files"] == {"code": 1, "infra": 1, "doc": 0, "data": 1}
    assert loader["locations"][0]["role"] == "infra"
    sql = next(h for h in loader["locations"] if h["path"] == "load.sql")
    assert sql["line"] == 2                                   # the code line, not the comment
    assert by["notes"]["files"]["doc"] == 1 and not by["notes"]["git"]   # found by the hint only
    assert pw["worktrees_skipped"] == ["loader-wt"] and pw["data_files_total"] == 1
    assert preflight.proposals(pw) == [loader]


def test_samples_take_one_file_for_each_folder_and_type():
    files = [{"path": p} for p in ("b/x1.csv", "b/x2.csv", "b/y.parquet", "c/s.xml", "c/t.xml")]
    assert preflight.pick_samples(files, 5) == ["b/x1.csv", "b/y.parquet", "c/s.xml"]


def test_sample_profile_reads_the_root_element_without_parsing(tmp_path):
    p = preflight.profile_sample(write(tmp_path / "a.xml", '<?xml version="1.0"?>\n<!-- c -->\n<act:doc xmlns:act="urn:act" id="1"><x/></act:doc>'))
    assert p["format"] == "xml" and p["root"] == "act:doc" and p["namespace"] == "urn:act" and p["encoding"] == "utf-8"
    assert preflight.profile_sample(tmp_path / "missing.xml") == {"path": (tmp_path / "missing.xml").as_posix(), "exists": False}


class FakeAdapter:
    """Answers the statements that the session guarded."""
    engine = "fake"

    def __init__(self):
        self.sent = []

    def send(self, sql):
        self.sent.append(sql)
        if sql.startswith("select current_secondary_roles()"):
            return [{"secondary": '{"roles":""}'}], None, None
        if sql.startswith("select"):
            return [{"account": "ACC", "role": "R"}], None, None
        if sql.startswith("show objects"):
            return [{"database_name": "DEV", "schema_name": "RAW", "name": "RAW_LEGISLATION_XML", "kind": "TABLE", "rows": 5},
                    {"database_name": "DEV", "schema_name": "RAW", "name": "LEGISLATIONS", "kind": "TABLE"}], None, None
        return [], "Insufficient privileges" if sql.startswith("show integrations") else None, None

    def close(self):
        pass


def test_database_search_is_read_only_and_matches_whole_words(tmp_path):
    fake = FakeAdapter()
    s = scope(tmp_path, databases=[{"connection": "c", "role": "R", "databases": ["DEV"]}])
    conns, checks = preflight.db_checks(s, tmp_path / "q.log", connect=lambda cfg, log: session.open(cfg, log, adapter=fake))
    assert len(fake.sent) == 15                                # the role check (2), the grants of the role, 9 source probes, three searches
    assert [o["name"] for o in conns[0]["objects"]] == ["DEV.RAW.RAW_LEGISLATION_XML"]
    assert conns[0]["objects"][0]["in_scope_db"] is True
    assert checks[0]["status"] == "warn" and "1 statements refused" in checks[0]["found"]
    assert checks[1]["id"] == "role:c" and checks[1]["status"] == "ok"      # the fake role R has no write grants
    assert checks[2]["id"] == "sources:c" and checks[2]["status"] == "ok" and checks[2]["found"] == "the role can read all 9 sources"


def test_the_client_check_uses_the_rule_of_the_session(monkeypatch, tmp_path):
    def check(have, *dbs):
        monkeypatch.setattr(session, "clients", lambda: have)
        return next(c for c in preflight.tool_checks({"databases": list(dbs)}) if c["id"] == "db_client")
    c = check(["connector", "cli"], {"connection": "a"}, {"connection": "b", "client": "cli"})
    assert c["status"] == "ok" and c["found"] == "a: snowflake-connector-python; b: snow CLI"
    c = check(["cli"], {"connection": "a"})
    assert c["status"] == "warn" and "a: snow CLI (connection a: snowflake-connector-python is not installed" in c["found"]
    c = check(["connector"], {"connection": "a"}, {"connection": "b", "client": "cli"})
    assert c["status"] == "fail" and c["found"] == "a: snowflake-connector-python; b: no client"   # open() would refuse b too
    with pytest.raises(session.ConnectError, match="no Snowflake client"):
        session.open({"connection": "b", "client": "cli"}, None)


def test_choice_follows_the_option_label_and_keeps_other_answers():
    q = next(x for x in preflight.load_questions() if x["id"] == "source_status")
    assert preflight.choice_of(q, "Earlier attempt (Recommended). It is in cvo.") == "poc"       # the label before 26 Oct 2026
    assert preflight.choice_of(q, "Proof of concept") == "poc"
    assert preflight.choice_of(q, "Don’t know") == "unknown"
    assert preflight.choice_of(q, "It was tried in 2024") == "other"
    assert preflight.choice_of(q, "  ") is None


def test_every_question_fits_the_question_tool():
    qs = preflight.load_questions()
    assert len(qs) == 8 and len({q["id"] for q in qs}) == 8
    for pop in preflight.popups(qs):
        assert len(pop) <= 4
    for q in qs:
        assert len(q["header"]) <= 12 and 2 <= len(q["options"]) <= 4
        assert any(o["key"] == "unknown" for o in q["options"])


def pf_with(groups, objects=None):
    return {"prior_work": {"searched": True, "groups": groups},
            "database": [{"ok": objects is not None, "objects": objects or []}]}


def test_the_status_answer_is_checked_against_the_evidence():
    code = [{"files": {"code": 2, "infra": 0, "doc": 0, "data": 0}}]
    new = {"source_status": {"choice": "new"}}
    assert preflight.cross_check(new, pf_with(code))[0]["severity"] == "conflict"
    assert preflight.cross_check(new, pf_with([], [])) == []
    old = {"source_status": {"choice": "prior_attempt"}}
    assert preflight.cross_check(old, pf_with([], []))[0]["severity"] == "conflict"
    assert preflight.cross_check(old, pf_with(code)) == []


def test_check_drafts_a_scope_once_and_report_keeps_answers_word_for_word(tmp_path):
    root = tree(tmp_path)
    ws = tmp_path / "ws"
    base = ["leg", "--workspace", str(ws)]
    assert preflight.main(["check", *base, "--keywords", "legislation", "--search-root", str(root), "--skip-db"]) == 0
    sf = ws / ".modernise" / "analysis" / "leg" / "SCOPE.yml"
    text = sf.read_text(encoding="utf-8")
    assert "keywords: [legislation]" in text and "#   path:" in text and "repositories: []" in text
    preflight.main(["check", *base, "--keywords", "other"])
    assert sf.read_text(encoding="utf-8") == text                # never overwritten

    answer = "Earlier attempt\nA dbt prototype exists. Do not trust the history load."
    write(tmp_path / "a.json", json.dumps({"source_status": answer, "decision_owner": "Don't know"}))
    assert preflight.main(["report", *base, "--answers", str(tmp_path / "a.json"), "--by", "data engineer"]) == 0
    md = (ws / ".modernise" / "analysis" / "leg" / "PREFLIGHT.md").read_text(encoding="utf-8")
    assert md.count("### ") == 8 and md.count("**Open item:**") == 7                 # 6 questions and the follow-up of question 1
    assert "> A dbt prototype exists. Do not trust the history load." in md
    assert "Ready with gaps" in md and "PLAN | Not ready" in md          # no TARGET.yml
    assert sf.read_text(encoding="utf-8").rstrip().endswith("source_status: poc")
    pf = json.loads((ws / ".modernise" / "analysis" / "leg" / layout_path("preflight.json")).read_text(encoding="utf-8"))
    assert pf["answers"]["items"]["decision_owner"]["choice"] == "unknown"

    preflight.main(["check", *base])                                  # a new check keeps the answers
    assert "answers" in json.loads((ws / ".modernise" / "analysis" / "leg" / layout_path("preflight.json")).read_text(encoding="utf-8"))
    preflight.main(["report", *base])                                 # no file: the kept answers are used again
    md2 = (ws / ".modernise" / "analysis" / "leg" / "PREFLIGHT.md").read_text(encoding="utf-8")
    assert "> A dbt prototype exists. Do not trust the history load." in md2 and "data engineer" in md2


def test_unknown_answer_ids_are_refused(tmp_path):
    root = tree(tmp_path)
    ws = tmp_path / "ws"
    preflight.main(["check", "leg", "--workspace", str(ws), "--keywords", "legislation", "--search-root", str(root)])
    write(tmp_path / "a.json", json.dumps({"scope": "x"}))
    try:
        preflight.main(["report", "leg", "--workspace", str(ws), "--answers", str(tmp_path / "a.json")])
    except SystemExit as e:
        assert "unknown question ids" in str(e)
    else:
        raise AssertionError("an unknown id must stop the report")
