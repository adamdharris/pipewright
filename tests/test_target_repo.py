"""The run lives in its target repository. A repository is current or target, not both, and ASSESS must not
read the target as the current pipeline."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import assess  # noqa: E402
import preflight  # noqa: E402
from pipewright.core import Workspace, current_and_target, layout_path, repo_paths  # noqa: E402
from pipewright import runs  # noqa: E402
from pipewright.mapview import proposal_files  # noqa: E402


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def repo(path: Path, files: dict[str, str]) -> Path:
    """A git repository on branch main, with one commit of the files."""
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    for rel, text in files.items():
        write(path / rel, text)
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "init"],
                   check=True)
    return path


def check(argv: list[str]) -> None:
    assert preflight.main(["check", "leg", *argv, "--keywords", "legislation", "--skip-db"]) == 0


def target_result(ws: Path) -> dict:
    pf = json.loads((ws / ".modernise" / "analysis" / "leg" / layout_path("preflight.json")).read_text(encoding="utf-8"))
    return next(c for c in pf["checks"] if c["id"] == "target_repo")


def test_the_target_repository_is_the_workspace_and_stays_out_of_the_current_repositories(tmp_path):
    target = repo(tmp_path / "leg-dbt", {"README.md": "# x\n"})
    current = repo(tmp_path / "leg-model", {"load.sql": "select 1;\n"})
    check(["--target-repo", str(target), "--repo", str(current), "--repo", str(target)])
    scope = yaml.safe_load((target / ".modernise" / "analysis" / "leg" / "SCOPE.yml").read_text(encoding="utf-8"))
    assert scope["target"]["repository"] == {"style": "dbt", "name": "leg-dbt", "path": target.resolve().as_posix(), "ref": "main"}
    assert [r["name"] for r in scope["repositories"]] == ["leg-model"]
    r = target_result(target)
    assert r["status"] == "ok" and r["found"] == "leg-dbt, branch main; green field: no files yet"
    assert runs.runs() == {"leg": (target / ".modernise" / "analysis" / "leg").resolve()}


def test_a_scaffolded_target_is_reported_with_its_dbt_project(tmp_path):
    target = repo(tmp_path / "leg-dbt", {"dbt_project.yml": "name: leg\n", "models/staging/_sources.yml": "version: 2\n",
                                          ".modernise/analysis/leg/PLAN.md": "# plan\n"})
    check(["--target-repo", str(target), "--target-ref", "main"])
    assert target_result(target)["found"] == "leg-dbt, branch main; scaffolded: 2 files, a dbt project"


def test_a_target_that_is_not_there_yet_waits_in_a_holding_workspace(tmp_path):
    with pytest.raises(SystemExit, match="holding workspace"):
        preflight.main(["check", "leg", "--target-repo", "undecided", "--keywords", "legislation"])
    hold = tmp_path / "hold"
    check(["--target-repo", "new:org/leg-dbt", "--workspace", str(hold)])
    scope = yaml.safe_load((hold / ".modernise" / "analysis" / "leg" / "SCOPE.yml").read_text(encoding="utf-8"))
    assert scope["target"]["repository"] == {"status": "to_create", "name": "leg-dbt", "org": "org"}
    r = target_result(hold)
    assert r["status"] == "warn" and r["found"].startswith("to be created: org/leg-dbt. The run waits in the holding workspace")
    write(tmp_path / "a.json", json.dumps({"source_status": "New source"}))
    preflight.main(["report", "leg", "--workspace", str(hold), "--answers", str(tmp_path / "a.json")])
    rd = json.loads((hold / ".modernise" / "analysis" / "leg" / layout_path("preflight.json")).read_text(encoding="utf-8"))["readiness"]
    assert "open: target repository" in rd["PLAN"]["why"] and rd["ASSESS"]["verdict"] != "not_ready"


def test_the_workspace_and_the_target_repository_must_be_the_same_folder(tmp_path):
    target = repo(tmp_path / "leg-dbt", {})
    with pytest.raises(SystemExit, match="is not the target repository"):
        preflight.main(["check", "leg", "--target-repo", str(target), "--workspace", str(tmp_path / "elsewhere")])
    elsewhere = tmp_path / "elsewhere"
    write(elsewhere / ".modernise" / "analysis" / "leg" / "SCOPE.yml", yaml.safe_dump(
        {"system": "leg", "seeds": {"keywords": ["legislation"]}, "target": {"repository": {"name": "leg-dbt", "path": target.as_posix()}}}))
    preflight.main(["check", "leg", "--workspace", str(elsewhere), "--skip-db"])
    r = target_result(elsewhere)
    assert r["status"] == "fail" and "not in the target repository" in r["found"] and "Move .modernise/analysis/leg" in r["fix"]


def test_a_repository_is_current_or_target_not_both(tmp_path):
    t = {"name": "leg-dbt", "path": (tmp_path / "leg-dbt").as_posix()}
    assert current_and_target({"repositories": [{"name": "leg-dbt", "path": "C:/other/leg-dbt"}], "target": {"repository": t}}) == ["leg-dbt"]
    assert current_and_target({"repositories": [{"name": "copy", "path": t["path"]}], "target": {"repository": t}}) == ["copy"]
    # the second-system case: no target.repository, but the workspace is in repositories
    acme = {"repositories": [{"name": "acme-dbt", "path": (tmp_path / "acme-dbt").as_posix()}, {"name": "acme-model", "path": "C:/acme-model"}]}
    assert current_and_target(acme, tmp_path / "acme-dbt") == ["acme-dbt"] and current_and_target(acme) == []


def test_preflight_fails_and_assess_stops_when_the_workspace_is_a_current_repository(tmp_path):
    ws = repo(tmp_path / "acme-dbt", {})
    scope = {"system": "acme", "seeds": {"keywords": ["acme"]}, "repositories": [{"name": "acme-dbt", "path": ws.as_posix()}]}
    write(ws / ".modernise" / "analysis" / "acme" / "SCOPE.yml", yaml.safe_dump(scope))
    preflight.main(["check", "acme", "--workspace", str(ws), "--skip-db"])
    pf = json.loads((ws / ".modernise" / "analysis" / "acme" / layout_path("preflight.json")).read_text(encoding="utf-8"))
    assert next(c for c in pf["checks"] if c["id"] == "target_repo")["status"] == "fail"
    with pytest.raises(SystemExit, match="current or target, not both"):
        assess.main(["acme", "--workspace", str(ws)])


def test_a_proposal_file_resolves_through_the_target_repository(tmp_path):
    target = tmp_path / "leg-dbt"
    write(target / "models" / "staging" / "_sources.yml", "version: 2\n")
    scope = {"repositories": [], "target": {"repository": {"name": "leg-dbt", "path": target.as_posix()}}}
    assert repo_paths(scope) == {"leg-dbt": target}
    f = proposal_files(scope, ["leg-dbt:models/staging/_sources.yml"])["leg-dbt:models/staging/_sources.yml"]
    assert f["text"] == "version: 2\n" and not f.get("missing")


def test_the_draft_scope_names_the_target_repository_for_the_person(tmp_path):
    s = preflight.cli_scope("leg", ["--keywords", "legislation", "--target-repo", "undecided"])
    text = preflight.scope_text(s, [])
    assert yaml.safe_load(text)["target"] == {"file": "TARGET.yml", "repository": {"status": "undecided"}}
    assert "A repository is current or target, not both" in text
    assert Workspace(tmp_path, "leg").dir == tmp_path / ".modernise" / "analysis" / "leg"
