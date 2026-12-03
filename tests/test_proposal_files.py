"""The proposal files of target components: found in a repository or a search root, never outside their folder."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.mapview import proposal_files  # noqa: E402


def test_files_are_found_in_a_repository_or_under_a_search_root(tmp_path):
    (tmp_path / "repo" / "load").mkdir(parents=True)
    (tmp_path / "repo" / "load" / "load_raw.sql").write_text("select 1;\nselect 2;\n", encoding="utf-8")
    (tmp_path / "root" / "docs" / "metadata").mkdir(parents=True)
    (tmp_path / "root" / "docs" / "metadata" / "load_config.yml").write_text("tables: []", encoding="utf-8")
    scope = {"repositories": [{"name": "acme-dbt", "path": str(tmp_path / "repo")}], "search_roots": [str(tmp_path / "root")]}
    out = proposal_files(scope, ["acme-dbt:load/load_raw.sql", "docs:metadata/load_config.yml", "docs:metadata/load_config.yml"])
    assert list(out) == ["acme-dbt:load/load_raw.sql", "docs:metadata/load_config.yml"]
    sql = out["acme-dbt:load/load_raw.sql"]
    assert (sql["name"], sql["folder"], sql["dir"], sql["lines"], sql["truncated"]) == ("load_raw.sql", "acme-dbt", "load", 2, False)
    assert sql["text"].startswith("select 1;")
    assert out["docs:metadata/load_config.yml"]["lines"] == 1


def test_a_missing_file_or_a_path_out_of_its_folder_is_not_read(tmp_path):
    (tmp_path / "root" / "docs").mkdir(parents=True)
    (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
    scope = {"search_roots": [str(tmp_path / "root")]}
    out = proposal_files(scope, ["docs:none.sql", "docs:../../secret.txt", "nofolder", "docs:"])
    assert all(v.get("missing") and "text" not in v for v in out.values())


def test_the_dbt_project_of_a_proposal_file_lists_what_dbt_reads(tmp_path):
    from pipewright.mapview import dbt_project_files
    repo = tmp_path / "repo"
    for d in ["models/staging/acme", "models/marts", "macros/load", "seeds", "target/compiled", "models/.hidden", "notes"]:
        (repo / d).mkdir(parents=True)
    for f in ["dbt_project.yml", "profiles.yml.example", "README.md", "models/staging/acme/_gen__sources.yml", "macros/load/load_raw.sql",
              "seeds/map.csv", "seeds/.gitkeep", "target/compiled/x.sql", "models/.hidden/y.sql", "notes/z.sql", "macros/load/logo.png"]:
        (repo / f).write_text("name: p\n" if f == "dbt_project.yml" else "x\n", encoding="utf-8")
    (tmp_path / "plain").mkdir()
    scope = {"repositories": [{"name": "dbt", "path": str(repo)}, {"name": "plain", "path": str(tmp_path / "plain")}]}
    files, dirs = dbt_project_files(scope, ["dbt:macros/load/load_raw.sql", "plain:a.sql"])
    assert sorted(files) == ["dbt:dbt_project.yml", "dbt:macros/load/load_raw.sql", "dbt:models/staging/acme/_gen__sources.yml",
                             "dbt:profiles.yml.example", "dbt:seeds/map.csv"]   # no README, target, dotfile, other folder or image
    assert "dbt:models/marts" in dirs and "dbt:models/staging/acme" in dirs and not any("target" in d or "hidden" in d for d in dirs)


def test_the_resource_paths_come_from_dbt_project_yml(tmp_path):
    from pipewright.mapview import dbt_project_files
    repo = tmp_path / "repo"
    (repo / "transform").mkdir(parents=True)
    (repo / "models").mkdir()
    (repo / "dbt_project.yml").write_text("name: p\nmodel-paths: [transform]\nmacro-paths: [../outside]\n", encoding="utf-8")
    (repo / "transform" / "a.sql").write_text("select 1", encoding="utf-8")
    (repo / "models" / "b.sql").write_text("select 2", encoding="utf-8")
    files, _ = dbt_project_files({"repositories": [{"name": "dbt", "path": str(repo)}]}, ["dbt:dbt_project.yml"])
    assert files == ["dbt:dbt_project.yml", "dbt:transform/a.sql"]   # not models/, and nothing outside the repository


def test_the_dbt_project_of_the_target_repository_is_found(tmp_path):
    from pipewright.mapview import dbt_project_files
    repo = tmp_path / "target"
    (repo / "macros").mkdir(parents=True)
    (repo / "dbt_project.yml").write_text("name: p\n", encoding="utf-8")
    (repo / "macros" / "load_raw.sql").write_text("x\n", encoding="utf-8")
    scope = {"target": {"repository": {"name": "acme-dbt", "path": str(repo)}}}   # not in repositories
    files, _ = dbt_project_files(scope, ["acme-dbt:dbt_project.yml"])
    assert files == ["acme-dbt:dbt_project.yml", "acme-dbt:macros/load_raw.sql"]
