"""A grill-me session must checkpoint every round, roll back safely and keep its interview log."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from grill_session import Git, add_round, end, load, rollback, start  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def setup(tmp_path):
    repo = tmp_path / "ws"
    run = repo / ".modernise" / "analysis" / "sys"
    run.mkdir(parents=True)
    (run / "TARGET.yml").write_text("status: open\n", encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return run, Git(run)


def entry(item, verdict, record=None):
    return {"item": item, "question": f"{item}?", "recommended": "yes", "answer": "yes", "verdict": verdict, **({"record": record} if record else {})}


def test_rounds_commit_and_a_rollback_restores_the_files_but_keeps_the_log(tmp_path):
    run, g = setup(tmp_path)
    s = start(run, g, "phase 1", "data engineer", "T-A-1")
    assert s["id"] == "S-001" and s["checkpoint"]
    (run / "TARGET.yml").write_text("status: decided\n", encoding="utf-8")
    r1 = add_round(run, g, "S-001", [entry("T-A-1", "decided", "decisions/D-001.md")])
    assert r1["files"] == [".modernise/analysis/sys/TARGET.yml"]
    (run / "TARGET.yml").write_text("status: decided\nnote: round 2\n", encoding="utf-8")
    (run / "decisions").mkdir()
    (run / "decisions" / "D-002.md").write_text("# D-002\n", encoding="utf-8")
    add_round(run, g, "S-001", [entry("T-A-2", "decided", "decisions/D-002.md")])

    dry = rollback(run, g, "S-001", 2, "wrong answer", yes=False)
    assert dry.startswith("Dry run") and (run / "decisions" / "D-002.md").exists()

    rollback(run, g, "S-001", 2, "wrong answer", yes=True)
    assert (run / "TARGET.yml").read_text(encoding="utf-8") == "status: decided\n"
    assert not (run / "decisions" / "D-002.md").exists()
    s = load(run, "S-001")
    assert len(s["rounds"]) == 2 and s["rounds"][1]["rolled_back"] and not s["rounds"][0].get("rolled_back")
    md = next((run / "interviews").glob("S-001-*.md")).read_text(encoding="utf-8")
    assert "Rolled back" in md and "wrong answer" in md

    rollback(run, g, "S-001", None, "start again", yes=True)
    assert (run / "TARGET.yml").read_text(encoding="utf-8") == "status: open\n"
    end(run, g, "S-001", "nothing decided")
    log = git(run.parents[1], "log", "--format=%s")
    assert "grill S-001 start" in log and "round 1" in log and "rollback" in log and "end" in log
    assert json.loads((run / "interviews" / "S-001.json").read_text())["status"] == "closed"


def test_a_second_session_gets_the_next_number(tmp_path):
    run, g = setup(tmp_path)
    start(run, g, "phase 1", "x", None)
    assert start(run, g, "phase 2", "x", None)["id"] == "S-002"


def test_an_open_session_for_the_same_scope_is_continued_not_restarted(tmp_path):
    run, g = setup(tmp_path)
    start(run, g, "phase 1", "x", None)
    try:
        start(run, g, "phase 1", "x", None)
        raise AssertionError("a second open session for the same scope must stop")
    except SystemExit as e:
        assert "S-001 is still open" in str(e)
    assert start(run, g, "phase 1", "x", None, new=True)["id"] == "S-002"


def test_a_side_discussion_goes_into_the_log_and_decides_nothing(tmp_path):
    from grill_session import note
    run, g = setup(tmp_path)
    start(run, g, "phase 1", "x", None)
    note(run, "S-001", "The DBA prefers DCM for grants. Recommendation unchanged.", "T-OWN-1")
    s = load(run, "S-001")
    assert s["rounds"] == [] and s["notes"][0]["before_round"] == 1
    md = next((run / "interviews").glob("S-001-*.md")).read_text(encoding="utf-8")
    assert "## Side discussions" in md and "on T-OWN-1" in md
