"""preflight check --repair: it makes only the mechanical fixes, it keeps every comment of SCOPE.yml,
and without --yes it changes nothing."""
import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preflight  # noqa: E402
from pipewright.core import layout_path  # noqa: E402
from pipewright import scopeedit  # noqa: E402
from test_target_infra import git  # noqa: E402
from test_target_repo import repo, write  # noqa: E402

SCOPE = """# Scope for one modernisation run.
system: leg
title: Legislation

seeds:
  # a comment that the repair keeps
  keywords: [legislation]

repositories:
  - name: leg-model
    path: {model}
    role_hint: current pipeline
  # the target repository, listed as current by mistake
  - name: leg-dbt
    path: {dbt}
    role_hint: target repo for the rebuild

target:
  file: TARGET.yml

# Content paths: a comment after the target block.
content_paths: []
"""


def acme_like(tmp_path) -> tuple[Path, Path, Path]:
    """A workspace that is listed in repositories, as the second-system SCOPE.yml was."""
    dbt = repo(tmp_path / "leg-dbt", {"dbt_project.yml": "name: leg\n"})
    git(dbt, "switch", "-q", "-c", "ABC-1480-leg-run")
    model = repo(tmp_path / "leg-model", {"load.sql": "select 1;\n"})
    f = write(dbt / ".modernise" / "analysis" / "leg" / "SCOPE.yml", SCOPE.format(model=model.as_posix(), dbt=dbt.as_posix()))
    return dbt, model, f


def repair(ws: Path, *argv: str) -> int:
    return preflight.main(["check", "leg", "--workspace", str(ws), "--repair", "--skip-db", *argv])


def test_the_text_edits_keep_every_other_line():
    text = SCOPE.format(model="C:/m", dbt="C:/d")
    out = scopeedit.remove_list_item(text, "repositories", "leg-dbt")
    assert "leg-dbt" not in out and "  # the target repository, listed as current by mistake" in out and "leg-model" in out
    out = scopeedit.set_target_block(out, "repository", {"name": "leg-dbt", "url": "https://github.com/o/leg-dbt"}, ["the run lives here"])
    assert '    url: "https://github.com/o/leg-dbt"\n' in out
    assert out.index("  repository:") < out.index("# Content paths: a comment after the target block.")
    out = scopeedit.set_target_block(out, "repository", {"name": "other"}, ["the run lives here"])
    assert out.count("  repository:") == 1 and out.count("  # the run lives here") == 1 and "    name: other" in out
    out = scopeedit.set_top_key(out, "ticket", "ABC-1", "the Jira key")
    assert out.index("ticket: ABC-1") > out.index("title: Legislation") and "# the Jira key" in out
    assert scopeedit.set_top_key(out, "ticket", "ABC-2").count("ticket:") == 1
    assert scopeedit.remove_list_item("repositories:\n  - name: a\n    path: x\n", "repositories", "a") == "repositories: []\n"
    with pytest.raises(scopeedit.EditError):
        scopeedit.set_target_block("target: {file: TARGET.yml}\n", "repository", {"name": "x"}, [])


def test_a_dry_run_shows_the_fix_and_changes_nothing(tmp_path, capsys):
    dbt, _, f = acme_like(tmp_path)
    before = f.read_bytes()
    assert repair(dbt, "--ticket", "ABC-1480") == 0
    out = capsys.readouterr().out
    assert "-  - name: leg-dbt" in out and "+  repository:" in out and "+ticket: ABC-1480" in out
    assert "Dry run: nothing changed" in out and f.read_bytes() == before
    assert not (f.parent / layout_path("preflight.json")).exists()


def test_yes_applies_the_fix_keeps_the_comments_and_runs_the_check(tmp_path):
    dbt, _, f = acme_like(tmp_path)
    assert repair(dbt, "--ticket", "ABC-1480", "--yes") == 0
    text = f.read_text(encoding="utf-8")
    s = yaml.safe_load(text)
    assert [r["name"] for r in s["repositories"]] == ["leg-model"] and s["ticket"] == "ABC-1480"
    assert s["target"]["repository"] == {"style": "dbt", "name": "leg-dbt", "path": dbt.as_posix(), "ref": "ABC-1480-leg-run"}
    for comment in ("  # a comment that the repair keeps", "  # the target repository, listed as current by mistake",
                    "# Content paths: a comment after the target block."):
        assert comment in text
    pf = json.loads((f.parent / layout_path("preflight.json")).read_text(encoding="utf-8"))
    assert next(c for c in pf["checks"] if c["id"] == "target_repo")["status"] == "ok"
    assert repair(dbt) == 0 and f.read_text(encoding="utf-8") == text         # a second repair has nothing to do


def test_the_ticket_and_the_infrastructure_come_only_from_the_arguments(tmp_path, capsys):
    dbt, _, f = acme_like(tmp_path)
    repair(dbt, "--yes")
    s = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert "ticket" not in s and "infrastructure" not in s["target"]
    out = capsys.readouterr().out
    assert "note: SCOPE.yml names no Terraform repository" in out and "names no ticket" not in out   # a ticket is not required
    with pytest.raises(SystemExit, match="not a ticket key"):
        repair(dbt, "--ticket", "1480")


def test_the_run_branch_is_made_from_dev_and_dev_from_main_without_a_checkout(tmp_path, capsys):
    dbt, _, f = acme_like(tmp_path)
    infra = repo(tmp_path / "cloudinfra", {"README.md": ""})
    assert repair(dbt, "--ticket", "ABC-1480", "--target-infra", str(infra), "--base", "dev") == 0
    assert "would run: git -C" in capsys.readouterr().out and git(infra, "branch", "--list", "dev") == ""
    assert repair(dbt, "--ticket", "ABC-1480", "--target-infra", str(infra), "--base", "dev", "--yes") == 1   # no dev, no --create-base
    assert "base branch dev is not there" in capsys.readouterr().out
    assert repair(dbt, "--base", "dev", "--create-base", "--yes") == 0
    s = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert s["target"]["infrastructure"]["ref"] == "ABC-1480-leg-run"           # the run branch of the target repository
    assert git(infra, "rev-parse", "dev") == git(infra, "rev-parse", "main") == git(infra, "rev-parse", "ABC-1480-leg-run")
    assert git(infra, "branch", "--show-current") == "main"


def test_a_role_hint_that_says_target_is_reported_not_changed(tmp_path, capsys):
    dbt, model, f = acme_like(tmp_path)
    text = f.read_text(encoding="utf-8").replace("role_hint: current pipeline", "role_hint: target repo for Snowflake")
    f.write_text(text, encoding="utf-8")
    repair(dbt, "--ticket", "ABC-1480")
    out = capsys.readouterr().out
    assert 'note: repositories: the role_hint of leg-model says "target repo for Snowflake"' in out
    assert "role_hint of leg-dbt" not in out             # the repair moves leg-dbt, so its role_hint goes with it
