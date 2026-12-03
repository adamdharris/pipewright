"""The Terraform repository of the target, the clone of a missing repository, and the Jira ticket of the plan."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preflight  # noqa: E402
from pipewright.core import clone_path, github_repo, layout_path, repo_paths, run_branch  # noqa: E402
from grill_session import Git  # noqa: E402
from test_target_repo import repo, write  # noqa: E402

RUN = "ABC-1480-leg-modernisation-run"


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=True).stdout.strip()


def results(ws: Path) -> dict:
    pf = json.loads((ws / ".modernise" / "analysis" / "leg" / layout_path("preflight.json")).read_text(encoding="utf-8"))
    return {c["id"]: c for c in pf["checks"]}


def scope_of(ws: Path) -> dict:
    return yaml.safe_load((ws / ".modernise" / "analysis" / "leg" / "SCOPE.yml").read_text(encoding="utf-8"))


def check(*argv: str) -> None:
    assert preflight.main(["check", "leg", *argv, "--keywords", "legislation", "--skip-db"]) == 0


def test_a_github_url_goes_to_the_folder_of_its_organisation(tmp_path):
    assert github_repo("https://github.com/example-org/platform-terraform.git") == ("example-org", "platform-terraform")
    assert clone_path("https://github.com/example-org/platform-terraform", tmp_path) == tmp_path / "example-org" / "platform-terraform"
    assert clone_path("git@github.com:example-org/PLATFORM_SNOWFLAKE.git", tmp_path) == tmp_path / "example-org" / "PLATFORM_SNOWFLAKE"
    with pytest.raises(ValueError):
        clone_path("C:/not/a/url", tmp_path)


def test_the_ticket_names_the_run_branch_and_a_missing_branch_gives_the_command(tmp_path):
    target = repo(tmp_path / "leg-dbt", {})
    check("--ticket", "abc-1480", "--target-repo", str(target))
    s = scope_of(target)
    assert s["ticket"] == "ABC-1480" and s["target"]["repository"]["ref"] == RUN == run_branch("ABC-1480", "leg")
    r = results(target)
    assert r["ticket"]["status"] == "ok" and r["target_repo"]["status"] == "warn"
    assert f"switch -c {RUN}" in r["target_repo"]["fix"]


def require_ticket(tmp_path, monkeypatch, **ticket):
    """A content pack whose conventions require a ticket, as a team that names its branches by ticket does."""
    write(tmp_path / "pack" / "conventions.yml", yaml.safe_dump({"ticket": {"required": True, **ticket}}))
    monkeypatch.setenv("PIPEWRIGHT_PACKS", str(tmp_path / "pack"))


def test_a_bad_ticket_is_a_grill_me_problem_and_a_missing_one_is_not_by_default():
    assert preflight.ticket_check({"ticket": "1480"})["status"] == "fail"
    rd = preflight.readiness({"checks": [preflight.ticket_check({"ticket": "1480"})]}, {}, [])
    assert rd["grill-me"]["verdict"] == "not_ready" and rd["ASSESS"]["verdict"] != "not_ready"
    missing = preflight.ticket_check({})
    assert missing["status"] == "ok" and "do not require" in missing["found"]
    assert "Jira" not in str(missing)


def test_conventions_that_require_a_ticket_make_a_missing_one_a_grill_me_gap(tmp_path, monkeypatch):
    require_ticket(tmp_path, monkeypatch, label="Jira key")
    missing = preflight.ticket_check({})
    assert missing["status"] == "warn" and "need a Jira key" in missing["fix"]
    rd = preflight.readiness({"checks": [missing]}, {}, [])
    assert "no ticket for the commits" in rd["grill-me"]["why"]
    assert preflight.ticket_check({"ticket": "ABC-1"})["status"] == "ok"          # the pattern is still the default one


def test_conventions_set_the_ticket_pattern_and_the_run_branch(tmp_path, monkeypatch):
    write(tmp_path / "pack" / "conventions.yml", yaml.safe_dump({"ticket": {"pattern": r"#\d+", "example": "#12"},
                                                                "run_branch": "run/{system}/{ticket}"}))
    monkeypatch.setenv("PIPEWRIGHT_PACKS", str(tmp_path / "pack"))
    assert preflight.ticket_check({"ticket": "#42"})["status"] == "ok"
    bad = preflight.ticket_check({"ticket": "ABC-1"})
    assert bad["status"] == "fail" and "#12" in bad["fix"]
    assert run_branch("#42", "leg") == "run/leg/#42" and run_branch(None, "leg") is None


def test_a_shared_terraform_repository_is_current_and_target(tmp_path):
    target = repo(tmp_path / "leg-dbt", {})
    infra = repo(tmp_path / "cloudinfra", {"main.tf": "", "modules/db/main.tf": "", "README.md": ""})
    git(infra, "branch", RUN)
    check("--ticket", "ABC-1480", "--target-repo", str(target), "--target-ref", "main", "--target-infra", str(infra), "--repo", str(infra))
    s = scope_of(target)
    assert s["target"]["infrastructure"] == {"style": "terraform", "name": "cloudinfra", "path": infra.resolve().as_posix(), "ref": RUN}
    assert [r["name"] for r in s["repositories"]] == ["cloudinfra"]
    r = results(target)
    assert r["target_repo"]["status"] == "ok"                       # a Terraform repository that is current is allowed
    assert r["target_infra"]["status"] == "ok" and r["target_infra"]["found"] == (
        f"cloudinfra, branch {RUN}; scaffolded: 2 files, 2 Terraform files; also a current repository: ASSESS reads its branch main as the current state")
    git(infra, "switch", "-q", RUN)                                 # the target branch is now the current state too
    check("--target-repo", str(target))
    r = results(target)["target_infra"]
    assert r["status"] == "warn" and "current state and the target are the same" in r["found"]


def test_a_missing_repository_is_cloned_only_with_clone(tmp_path):
    origin = repo(tmp_path / "origin", {"main.tf": ""})
    bare = tmp_path / "cloudinfra.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(origin), str(bare)], check=True)
    ws = repo(tmp_path / "leg-dbt", {})
    dest = tmp_path / "org" / "cloudinfra"
    write(ws / ".modernise" / "analysis" / "leg" / "SCOPE.yml", yaml.safe_dump({
        "system": "leg", "ticket": "ABC-1480", "seeds": {"keywords": ["legislation"]},
        "repositories": [{"name": "cloudinfra", "path": dest.as_posix()}],          # a shared platform repository: current too
        "target": {"repository": {"name": "leg-dbt", "path": ws.as_posix()},
                   "infrastructure": {"style": "terraform", "name": "cloudinfra", "url": bare.as_posix(), "path": dest.as_posix()}}}))
    check("--workspace", str(ws))
    r = results(ws)["target_infra"]
    assert r["status"] == "fail" and "--clone" in r["fix"] and not dest.exists()
    check("--workspace", str(ws), "--clone")
    r = results(ws)
    assert (dest / "main.tf").is_file() and r["target_infra"]["status"] == "ok"
    assert r["repositories"]["status"] == "ok"            # the clone comes before the checks, so the current repository is found


def test_a_target_url_that_is_not_there_stops_before_the_workspace_is_made(tmp_path):
    url = "https://github.com/example-org/leg-model-dbt"
    with pytest.raises(SystemExit, match="Run again with --clone"):
        preflight.main(["check", "leg", "--target-repo", url, "--clone-root", str(tmp_path), "--keywords", "legislation"])
    assert not (tmp_path / "example-org").exists()


def test_the_draft_scope_and_the_references_name_both_target_repositories(tmp_path):
    s = preflight.cli_scope("leg", ["leg", "--keywords", "legislation", "--ticket", "ABC-1480", "--clone-root", str(tmp_path),
                                    "--target-repo", "https://github.com/example-org/leg-dbt",
                                    "--target-infra", "https://github.com/example-org/platform-terraform"])
    loaded = yaml.safe_load(preflight.scope_text(s, []))
    assert loaded["ticket"] == "ABC-1480"
    infra = loaded["target"]["infrastructure"]
    assert infra["url"] == "https://github.com/example-org/platform-terraform" and infra["ref"] == RUN
    assert Path(infra["path"]) == (tmp_path / "example-org" / "platform-terraform").resolve()
    assert set(repo_paths(loaded)) == {"leg-dbt", "platform-terraform"}
    assert preflight.cli_scope("leg", ["leg", "--keywords", "x", "--target-infra", "none"])["target"]["infrastructure"] == {"status": "none"}


def test_grill_me_starts_each_commit_message_with_the_ticket(tmp_path):
    ws = repo(tmp_path / "leg-dbt", {})
    g = Git(ws, "ABC-1480")
    write(ws / "a.txt", "a")
    g.commit([ws / "a.txt"], "grill S-001 start: phase 1")
    write(ws / "b.txt", "b")
    g.commit([ws / "b.txt"], "ABC-1480 grill S-001 end")
    assert git(ws, "log", "-2", "--format=%s").splitlines() == ["ABC-1480 grill S-001 end", "ABC-1480 grill S-001 start: phase 1"]
