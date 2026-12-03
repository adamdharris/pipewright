"""A failed Git read must be recorded, and it must not look like an empty result."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discover_repos  # noqa: E402
from pipewright.core import EvidenceLog, Relevance, layout_path  # noqa: E402


def run_git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t", *args], check=True, capture_output=True)


def make_repo(path, branch_file=None):
    path.mkdir()
    run_git(path, "init", "-q", "-b", "main")
    (path / "a.sql").write_text("select 1;\n", encoding="utf-8")
    run_git(path, "add", "-A")
    run_git(path, "commit", "-q", "-m", "caf\u00e9 \u2713")
    if branch_file:
        run_git(path, "checkout", "-q", "-b", "feature")
        (path / branch_file[0]).write_text(branch_file[1], encoding="utf-8")
        run_git(path, "add", "-A")
        run_git(path, "commit", "-q", "-m", "branch")
        run_git(path, "update-ref", "refs/remotes/origin/feature", "feature")
        run_git(path, "checkout", "-q", "main")


def scanner(path, tmp_path, branches=()):
    log = EvidenceLog(tmp_path / "e.jsonl")
    cfg = {"name": "repo", "path": str(path), "branches": list(branches)}
    return discover_repos.RepoScanner(cfg, Relevance(["x"]), [], log), log


def test_git_output_is_decoded_as_utf_8(tmp_path):
    make_repo(tmp_path / "r")
    result = discover_repos.git_run(tmp_path / "r", "log", "-1", "--format=%s")
    assert result.ok and result.out.strip() == "caf\u00e9 \u2713"


def test_a_failed_read_is_not_an_empty_result(tmp_path):
    (tmp_path / "plain").mkdir()
    result = discover_repos.git_run(tmp_path / "plain", "log", "-1")
    assert not result.ok and result.error
    assert discover_repos.git(tmp_path / "plain", "log", "-1") == ""


def test_a_failed_read_gives_no_output_even_when_git_wrote_some(tmp_path):
    make_repo(tmp_path / "r")
    result = discover_repos.git_run(tmp_path / "r", "rev-parse", "origin/missing")
    assert not result.ok and result.out.strip() == "origin/missing"     # git exits 128, and still prints the name
    assert discover_repos.git(tmp_path / "r", "rev-parse", "origin/missing") == ""


def test_a_missing_git_program_is_a_failure(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(subprocess, "run", boom)
    result = discover_repos.git_run(tmp_path, "status")
    assert not result.ok and "FileNotFoundError" in result.error


def test_a_broken_repository_marks_discovery_incomplete(tmp_path):
    broken = tmp_path / "broken"
    (broken / ".git").mkdir(parents=True)
    (broken / "a.sql").write_text("select 1;\n", encoding="utf-8")
    sc, log = scanner(broken, tmp_path)
    info = sc.run()
    assert info["discovery_complete"] is False
    assert info["git_failures"] and all(f["command"].startswith("git ") for f in info["git_failures"])
    assert any(e.kind == "repo_git_failed" and e.relevant for e in log.items.values())


def test_a_healthy_repository_is_complete(tmp_path):
    make_repo(tmp_path / "r")
    sc, log = scanner(tmp_path / "r", tmp_path)
    info = sc.run()
    assert info["discovery_complete"] is True and info["git_failures"] == []
    assert not any(e.kind == "repo_git_failed" for e in log.items.values())


def test_discovery_exit_status_reports_failed_reads(tmp_path):
    broken = tmp_path / "broken"
    (broken / ".git").mkdir(parents=True)
    analysis = tmp_path / ".modernise" / "analysis" / "t"
    analysis.mkdir(parents=True)
    scope = {"system": "t", "seeds": {"keywords": ["x"]},
             "repositories": [{"name": "broken", "path": str(broken)}]}
    (analysis / "SCOPE.yml").write_text(json.dumps(scope), encoding="utf-8")
    assert discover_repos.main(["t", "--workspace", str(tmp_path)]) == 1
    inventory = json.loads((analysis / layout_path("repo_inventory.json")).read_text(encoding="utf-8"))
    assert inventory[0]["discovery_complete"] is False
    assert (analysis / layout_path("evidence") / "repo.jsonl").exists()


def test_a_missing_origin_is_not_a_failure(tmp_path):
    make_repo(tmp_path / "r")
    info = scanner(tmp_path / "r", tmp_path)[0].run()
    assert info["remote"] == "" and info["discovery_complete"] is True


def test_an_empty_branch_file_is_not_a_failed_read(tmp_path):
    make_repo(tmp_path / "r", ("empty.sql", ""))
    sc, log = scanner(tmp_path / "r", tmp_path, ["feature"])
    info = sc.run()
    assert info["discovery_complete"] is True
    scanned = [e for e in log.items.values() if e.kind == "repo_branch_scanned"]
    assert scanned and scanned[0].attrs["changed_files"] == 1


def test_a_failed_branch_file_read_is_recorded(tmp_path, monkeypatch):
    make_repo(tmp_path / "r", ("b.sql", "select 2;\n"))
    real = discover_repos.git_run

    def fail_show(repo, *args, **kw):
        return discover_repos.GitResult(False, "", "fatal: bad object") if args[:1] == ("show",) else real(repo, *args, **kw)
    monkeypatch.setattr(discover_repos, "git_run", fail_show)
    sc, log = scanner(tmp_path / "r", tmp_path, ["feature"])
    info = sc.run()
    assert info["discovery_complete"] is False
    assert [f["command"] for f in info["git_failures"]] == ["git show origin/feature:b.sql"]
