"""The target files at their git ref (pipewright/refsnap.py), and a dbt model that ASSESS finds deployed counts as built."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.refsnap import DONE, at_refs, describe  # noqa: E402
from pipewright.targetview import built_by, model_schema, target_operations  # noqa: E402
from runfolder import ent  # noqa: E402

LAYERS = ["source", "landing", "ingestion", "raw", "transform", "serve", "consume", "operate"]
PROJECT = "name: p\nmodels:\n  p:\n    source:\n      +schema: SRC\n      +materialized: view\n"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(autouse=True)
def snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPEWRIGHT_SNAPSHOTS", str(tmp_path / "snapshots"))


def dbt_repo(tmp: Path) -> Path:
    """A dbt repo: main has src_a; the checked-out branch work also has src_b and a changed src_a."""
    repo = tmp / "dbt"
    (repo / "models" / "source").mkdir(parents=True)
    git(repo.parent, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    (repo / "dbt_project.yml").write_text(PROJECT, encoding="utf-8")
    (repo / "models" / "source" / "src_a.sql").write_text("select 1 from {{ source('raw', 'A') }}", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main")
    git(repo, "switch", "-q", "-c", "work")
    (repo / "models" / "source" / "src_a.sql").write_text("select 2 from {{ source('raw', 'A2') }}", encoding="utf-8")
    (repo / "models" / "source" / "src_b.sql").write_text("select 1 from {{ source('raw', 'B') }}", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work")
    return repo


def scope(repo: Path, ref: str | None) -> dict:
    t = {"name": "dbt", "path": str(repo)} | ({"ref": ref} if ref else {})
    return {"repositories": [], "target": {"repository": t}}


COMPS = [{"id": "tn-src", "name": "SRC", "layer": "transform",
          "files": ["dbt:models/source/src_a.sql", "dbt:models/source/src_b.sql"]}]


def test_the_target_is_read_at_its_ref_not_from_the_checked_out_branch(tmp_path):
    # catches: a map that shows the branch that a person has checked out, not the ref that SCOPE.yml names
    repo = dbt_repo(tmp_path)
    tscope, read = at_refs(scope(repo, "main"))
    assert read[0]["read"] == "git" and read[0]["resolved"] == "main" and read[0]["commit"] == git(repo, "rev-parse", "main")[:12]
    ops = target_operations(COMPS, tscope, None, LAYERS)
    assert [n["name"] for n in ops["nodes"] if n["type"] == "operation"] == ["build src_a"]
    assert ops["missing"] == ["dbt:models/source/src_b.sql"]
    assert next(n for n in ops["nodes"] if n["type"] == "operation")["sources"] == ["raw.A"]
    assert scope(repo, "main")["target"]["repository"]["path"] == str(repo)   # the scope of the caller is not changed


def test_the_ref_of_the_branch_reads_the_branch(tmp_path):
    # catches: a snapshot that always reads the default branch
    repo = dbt_repo(tmp_path)
    tscope, _ = at_refs(scope(repo, "work"))
    ops = target_operations(COMPS, tscope, None, LAYERS)
    assert [n["name"] for n in ops["nodes"] if n["type"] == "operation"] == ["build src_a", "build src_b"]


def test_an_unknown_ref_or_no_ref_keeps_the_working_copy_and_says_why(tmp_path):
    # catches: a map that silently shows nothing, or a crash, when the ref is not fetched
    repo = dbt_repo(tmp_path)
    for ref, why in (("feature-x", "git does not know the ref feature-x"), (None, "no ref in SCOPE.yml")):
        tscope, read = at_refs(scope(repo, ref))
        assert tscope["target"]["repository"]["path"] == str(repo)
        assert read[0]["read"] == "working copy" and read[0]["why"].startswith(why)
        assert describe(read)[0].startswith("dbt: read from the working copy")


def test_a_ref_that_only_the_remote_has_is_read(tmp_path):
    # catches: a branch that is pushed but not checked out locally, for example the main of a fresh clone
    repo = dbt_repo(tmp_path)
    git(repo, "update-ref", "refs/remotes/origin/release", "main")
    _, read = at_refs(scope(repo, "release"))
    assert read[0]["resolved"] == "origin/release"


def test_the_snapshot_is_made_once_for_each_commit(tmp_path):
    # catches: a git archive on every MAP and render, or a half-written snapshot that is used
    repo = dbt_repo(tmp_path)
    tscope, _ = at_refs(scope(repo, "main"))
    snap = Path(tscope["target"]["repository"]["path"])
    assert (snap / DONE).is_file()
    (snap / "marker").write_text("x", encoding="utf-8")
    tscope2, _ = at_refs(scope(repo, "main"))
    assert Path(tscope2["target"]["repository"]["path"]) == snap and (snap / "marker").exists()


def test_a_model_is_built_when_assess_finds_it_deployed_in_its_layer_schema(tmp_path):
    # catches: a deployed SRC view that stays "proposed" because the target repository is not a scanned repository,
    # and a CI or personal build (CI_PR_12_SRC) that counts as the deployed model
    repo = dbt_repo(tmp_path)
    tscope, _ = at_refs(scope(repo, "main"))
    model = {"entities": [ent("obj:DEV_DB.CI_PR_12_SRC.SRC_A", "view", "SRC_A", fq="DEV_DB.CI_PR_12_SRC.SRC_A")]}
    ops = target_operations(COMPS[:1], tscope, model, LAYERS)
    assert next(n for n in ops["nodes"] if n["type"] == "operation")["status"] == "proposed"
    model["entities"].append(ent("obj:DEV_DB.SRC.SRC_A", "view", "SRC_A", fq="DEV_DB.SRC.SRC_A"))
    op = next(n for n in target_operations(COMPS[:1], tscope, model, LAYERS)["nodes"] if n["type"] == "operation")
    assert op["status"] == "built" and op["built_by"] == ["obj:DEV_DB.SRC.SRC_A"]


def test_a_table_of_the_same_name_that_the_old_pipeline_builds_is_not_the_new_model(tmp_path):
    # catches: src_legislation_history shown as built because the current pipeline has a table of that name in SRC,
    # also in a database where ASSESS recorded no writer (the old model is built into several environments)
    repo = dbt_repo(tmp_path)
    tscope, _ = at_refs(scope(repo, "main"))
    model = {"entities": [ent("obj:DEV_DB.SRC.SRC_A", "table", "SRC_A", fq="DEV_DB.SRC.SRC_A"),
                          ent("obj:TEST_DB.SRC.SRC_A", "table", "SRC_A", fq="TEST_DB.SRC.SRC_A"),
                          ent("op:build:old-repo:src_a", "operation", "build src_a")],
             "relations": [{"id": "w", "type": "writes", "from": "op:build:old-repo:src_a", "to": "obj:DEV_DB.SRC.SRC_A"}]}
    op = next(n for n in target_operations(COMPS[:1], tscope, model, LAYERS)["nodes"] if n["type"] == "operation")
    assert op["status"] == "proposed"
    model["entities"].pop()            # the old model is retired: the deployed relation that no one else writes counts
    op = next(n for n in target_operations(COMPS[:1], tscope, model, LAYERS)["nodes"] if n["type"] == "operation")
    assert op["status"] == "built" and op["built_by"] == ["obj:TEST_DB.SRC.SRC_A"]


def test_an_interrupted_snapshot_is_made_again(tmp_path):
    # catches: a folder from a stopped extract that is read as a complete snapshot
    repo = dbt_repo(tmp_path)
    tscope, _ = at_refs(scope(repo, "main"))
    snap = Path(tscope["target"]["repository"]["path"])
    (snap / DONE).unlink()
    (snap / "models" / "source" / "src_a.sql").unlink()
    at_refs(scope(repo, "main"))
    assert (snap / DONE).is_file() and (snap / "models" / "source" / "src_a.sql").is_file()


def test_the_schema_of_a_model_is_the_deepest_folder_that_sets_it():
    # catches: the +schema of a parent folder that hides the +schema of a subfolder
    project = {"name": "p", "models": {"p": {"+schema": "X", "source": {"+schema": "SRC", "leg": {"+schema": "LEG"}}, "stage": {}}}}
    assert model_schema(project, "models/source/leg/src_a.sql", "models") == "LEG"
    assert model_schema(project, "models/source/src_a.sql", "models") == "SRC"
    assert model_schema(project, "models/stage/stg_a.sql", "models") == "X"
    assert model_schema({"name": "p"}, "models/a.sql", "models") is None
    assert built_by({"entities": [ent("obj:D.SRC.A", "table", "A", fq="D.SRC.A")]}, "dbt", "a") == []   # no schema: no relation match


def test_a_deployed_model_in_the_schema_that_dbt_names_by_default_is_built(tmp_path):
    # catches: a +schema name used as it is, where a project with dbt's default generate_schema_name deploys into
    # <target schema>_<custom>; a CI build schema with another prefix still does not count
    from pipewright.targetview import deployed_schemas
    project = {"name": "p", "profile": "p"}
    assert deployed_schemas(tmp_path, project, "SRC") == ["SRC"]                       # no profile: the target schema is not known
    (tmp_path / "profiles.yml").write_text("p:\n  target: dev\n  outputs:\n    dev:\n      schema: analytics\n", encoding="utf-8")
    assert deployed_schemas(tmp_path, project, "SRC") == ["SRC", "ANALYTICS_SRC"]
    (tmp_path / "macros").mkdir()
    (tmp_path / "macros" / "schema.sql").write_text("{% macro generate_schema_name(custom_schema_name, node) %}{% endmacro %}", encoding="utf-8")
    assert deployed_schemas(tmp_path, project, "SRC") == ["SRC"]                       # the project names its schemas itself
    model = {"entities": [ent("obj:D.ANALYTICS_SRC.A", "view", "A", fq="D.ANALYTICS_SRC.A"),
                          ent("obj:D.CI_PR_1_SRC.A", "view", "A", fq="D.CI_PR_1_SRC.A")]}
    assert built_by(model, "dbt", "a", ["SRC", "ANALYTICS_SRC"]) == ["obj:D.ANALYTICS_SRC.A"]
