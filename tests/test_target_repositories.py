"""The target repositories: the primary repository builds the pipeline, the supporting one makes the platform objects.
SCOPE.yml names them, a target component names the one that builds it, and the report shows both."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.targetview import target_view  # noqa: E402
from pipewright.core import target_repositories  # noqa: E402
from render_report import target_repository_lines  # noqa: E402
from test_target_and_approach import CURRENT  # noqa: E402
from test_plan import MODEL, target  # noqa: E402

SCOPE = {"target": {"repository": {"style": "dbt", "name": "acme-dbt", "ref": "ABC-1-run"},
                    "infrastructure": {"style": "terraform", "name": "acme-tf", "ref": "ABC-1-run"}}}


def test_the_primary_repository_comes_first_and_an_unnamed_target_is_left_out():
    assert [(r["role"], r["name"], r["style"]) for r in target_repositories(SCOPE)] == [("primary", "acme-dbt", "dbt"), ("supporting", "acme-tf", "terraform")]
    assert target_repositories({"target": {"repository": {"status": "undecided"}, "infrastructure": {"status": "none"}}}) == []
    assert target_repositories({}) == []


def test_a_component_names_a_target_repository_of_the_scope():
    t = target()
    t["topology"] = {"nodes": [{"id": "a", "name": "a", "layer": "raw", "items": [], "repository": ["acme-dbt", "acme-tf"]},
                               {"id": "b", "name": "b", "layer": "raw", "items": [], "repository": "acme-tf"},
                               {"id": "c", "name": "c", "layer": "raw", "items": [], "repository": ["other"]}], "flows": []}
    tv, errs = target_view(t, MODEL, CURRENT, SCOPE)
    assert [n["repositories"] for n in tv["nodes"]] == [["acme-dbt", "acme-tf"], ["acme-tf"], ["other"]]   # a name is a list of one
    assert errs == ["target node c: repository other is not a target repository of SCOPE.yml (acme-dbt, acme-tf)"]
    _, no_scope = target_view(t, MODEL, CURRENT)   # with no scope, the names are not checked
    assert no_scope == []


def test_the_report_lists_each_target_repository_with_what_it_builds():
    nodes = [{"name": "load_raw() and the source", "label": "raw load", "items": ["T-LOAD-1"], "repositories": ["acme-dbt"]},
             {"name": "raw tables, with batches", "items": ["T-RAW-1"], "repositories": ["acme-dbt", "acme-tf"]},
             {"name": "stage", "items": ["T-LAND-3"], "repositories": ["acme-tf"]},
             {"name": "orchestration", "items": ["T-ORC-1"], "repositories": []}]
    text = "\n".join(target_repository_lines(target_repositories(SCOPE), nodes))
    rows = [line for line in text.splitlines() if line.startswith("| primary") or line.startswith("| supporting")]
    # the label when a component has one; a repository listed later is "also needed", not the main builder
    assert rows[0] == "| primary: builds the pipeline | `acme-dbt` | dbt | `ABC-1-run` | raw load; raw tables, with batches | - |"
    assert rows[1] == "| supporting: makes the platform objects | `acme-tf` | terraform | `ABC-1-run` | stage | raw tables, with batches |"
    assert "No target repository is named for: orchestration." in text
    assert target_repository_lines([], nodes) == []
