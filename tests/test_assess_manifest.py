"""The ASSESS exit status and run manifest must report a failed final render and an unreadable repository state."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import assess  # noqa: E402
from render_report import evidence_notes  # noqa: E402
from render_html import glance  # noqa: E402
from pipewright.core import layout_path  # noqa: E402
from pipewright.run import Run  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runfolder import make_run_folder  # noqa: E402

REAL_RUN = subprocess.run


def test_report_preserves_historical_errors_and_current_limitations(tmp_path):
    log = tmp_path / "db_queries.log"
    log.write_text(json.dumps({"at": "2026-10-20T15:04:07", "sql": "select * from access_history where query_start_time > dateadd(day, -90, current_timestamp())"}) + "\n", encoding="utf-8")
    run = {"steps": [{"stderr": ["UnicodeDecodeError"]}], "repositories": [{"name": "repo", "status": "dirty"}]}
    scope = {"report_limitations": [{"text": "Staff IDs still pass downstream.", "source": "source.md#controls"}]}
    text = "\n".join(evidence_notes(run, scope, log))
    assert "does not repair the evidence" in text
    assert "Working-copy evidence can differ for: repo" in text
    assert "2026-10-20T15:04:07" in text and "SHA-256" in text
    assert "dateadd(day, -90" in text
    assert "Staff IDs still pass downstream" in text and "source.md#controls" in text


def test_report_does_not_invent_missing_evidence_dates(tmp_path):
    text = "\n".join(evidence_notes({}, {}, tmp_path / "absent.log"))
    assert "boundaries: unknown" in text
    assert "does not prove deployment" in text


def test_summary_does_not_call_a_run_with_diagnostics_ready(tmp_path):
    files = {
        "run.json": {"ok": True, "scripts": [{"script": "discover_repos", "stderr": ["UnicodeDecodeError"]}]},
        "coverage.json": {"summary": {"unaccounted": 0}},
        "claims.validation.json": {"valid": True},
        "plan.validation.json": {"valid": True},
        "topology.target.json": {"nodes": [], "errors": []},
    }
    text = glance(Run(make_run_folder(tmp_path, files)))
    assert "Assessment evidence needs review" in text
    assert "All phases are valid" not in text and "Ready for BUILD" not in text
    assert "--skip-db" not in text


def setup(tmp_path, monkeypatch, final_render_rc, repo_path=None):
    d = tmp_path / ".modernise" / "analysis" / "t"
    d.mkdir(parents=True)
    repos = f"repositories:\n  - {{name: r, path: '{repo_path.as_posix()}'}}\n" if repo_path else "repositories: []\n"
    (d / "SCOPE.yml").write_text("system: t\nseeds: {keywords: [x]}\n" + repos, encoding="utf-8")
    renders = []

    def fake(cmd, *a, **k):
        if cmd[0] in ("git", "file"):
            return REAL_RUN(cmd, *a, **k)
        if Path(cmd[1]).name == "render_assessment.py":
            renders.append(cmd)
            if len(renders) == 2:           # the second render is the final one
                return subprocess.CompletedProcess(cmd, final_render_rc, "", "boom\n" if final_render_rc else "")
        return subprocess.CompletedProcess(cmd, 0, "ok\n", "")
    monkeypatch.setattr(subprocess, "run", fake)
    return d


def test_a_failed_final_render_fails_the_run(tmp_path, monkeypatch):
    d = setup(tmp_path, monkeypatch, 3)
    assert assess.main(["t", "--workspace", str(tmp_path)]) == 1
    run = json.loads((d / layout_path("run.json")).read_text(encoding="utf-8"))
    assert run["ok"] is False
    assert run["scripts"][-1] == {"script": "render_assessment_final", "status": "exit 3", "stderr": ["boom"]}


def test_a_successful_final_render_keeps_the_run_ok(tmp_path, monkeypatch):
    d = setup(tmp_path, monkeypatch, 0)
    assert assess.main(["t", "--workspace", str(tmp_path)]) == 0
    run = json.loads((d / layout_path("run.json")).read_text(encoding="utf-8"))
    assert run["ok"] is True and run["scripts"][-1]["script"] == "render_assessment"


def test_an_unreadable_repository_state_is_unknown_not_clean(tmp_path, monkeypatch):
    broken = tmp_path / "broken"
    (broken / ".git").mkdir(parents=True)
    d = setup(tmp_path, monkeypatch, 0, broken)
    assess.main(["t", "--workspace", str(tmp_path)])
    repo = json.loads((d / layout_path("run.json")).read_text(encoding="utf-8"))["repositories"][0]
    assert repo["status"] == "unknown" and repo["dirty_files"] == []


def test_dirty_files_are_listed(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        REAL_RUN(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "a.sql").write_text("select 1;\n", encoding="utf-8")
    REAL_RUN(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    REAL_RUN(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True, capture_output=True)
    assert assess.repo_state(repo) == ("clean", [])
    (repo / "a.sql").write_text("select 2;\n", encoding="utf-8")
    (repo / "new file.sql").write_text("select 3;\n", encoding="utf-8")
    assert assess.repo_state(repo) == ("dirty", ["a.sql", "new file.sql"])


def test_the_scripts_of_a_run_are_read_from_the_old_and_the_new_key():
    from pipewright.core import run_scripts
    assert run_scripts({"steps": [{"step": "discover_repos", "status": "ok"}]})[0]["script"] == "discover_repos"
    assert run_scripts({"scripts": [{"script": "build_model", "status": "ok"}]})[0]["script"] == "build_model"
    assert run_scripts({}) == []
