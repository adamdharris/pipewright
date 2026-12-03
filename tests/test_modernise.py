"""modernise.py runs the steps in order: all, the stale ones, from one step, or one step only. --list runs nothing,
so that /pipewright:run can ask the person before ASSESS queries the database."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import modernise  # noqa: E402


def labels(steps):
    return list(dict.fromkeys(step for step, _ in steps))


def test_from_and_only_pick_the_steps():
    assert labels(modernise.steps_from("map")) == ["MAP", "PLAN", "REPORT"]
    assert [s for _, s in modernise.steps_only("report")] == ["render_report.py", "render_topology_html.py", "render_html.py"]
    assert labels(modernise.stale_steps({"from": "plan"})) == ["PLAN", "REPORT"] and modernise.stale_steps({}) == []
    with pytest.raises(SystemExit, match="not a step"):
        modernise.steps_from("build")


def test_one_step_option_only(tmp_path):
    with pytest.raises(SystemExit, match="give one of"):
        modernise.main(["x", "--workspace", str(tmp_path), "--from", "map", "--only", "report"])


def test_list_runs_nothing_and_says_when_assess_queries_the_database(tmp_path, monkeypatch, capsys):
    def no_run(*a, **k):
        raise AssertionError("--list must run no step")
    monkeypatch.setattr(subprocess, "run", no_run)
    assert modernise.main(["x", "--workspace", str(tmp_path), "--list"]) == 0
    assert "steps: ASSESS, MAP, PLAN, REPORT; ASSESS queries the database" in capsys.readouterr().out
    assert modernise.main(["x", "--workspace", str(tmp_path), "--only", "report", "--list"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("steps: REPORT\n") and "database" not in out


def test_only_runs_that_step_and_stops_at_a_failure(tmp_path, monkeypatch, capsys):
    ran = []

    def fake(args, **k):
        ran.append(Path(args[1]).name)
        return subprocess.CompletedProcess(args, 1 if ran[-1] == "render_topology_html.py" else 0, "done\n", "")
    monkeypatch.setattr(subprocess, "run", fake)
    assert modernise.main(["x", "--workspace", str(tmp_path), "--only", "report"]) == 1
    assert ran == ["render_report.py", "render_topology_html.py"]
