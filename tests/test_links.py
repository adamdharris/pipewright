"""Source links must point at the scanned commit, carry no credentials, and skip names they cannot build."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.core import layout_path  # noqa: E402
from pipewright.links import Linker, aws_region, github, lambda_console, s3_console, snowsight  # noqa: E402


def test_github_links_pin_the_commit_and_the_line():
    assert github("https://github.com/org/repo.git", "abc123", "src/a b.py", 7) == "https://github.com/org/repo/blob/abc123/src/a%20b.py#L7"
    assert github("git@github.com:org/repo.git", "abc123") == "https://github.com/org/repo/tree/abc123"


def test_a_user_name_in_the_remote_does_not_reach_the_link():
    assert github("https://someone@github.com/org/repo.git", "abc") == "https://github.com/org/repo/tree/abc"
    assert github("https://gitlab.example/org/repo.git", "abc") is None


def test_the_region_comes_from_the_scope_then_from_snowflake():
    assert aws_region({"aws": {"region": "us-east-1"}}, {"region": "AWS_AP_SOUTHEAST_2"}) == "us-east-1"
    assert aws_region({}, {"region": "AWS_AP_SOUTHEAST_2"}) == "ap-southeast-2"
    assert aws_region({}, {"region": "AZURE_AUSTRALIAEAST"}) is None


def test_console_links_for_a_bucket_prefix_and_a_function():
    assert s3_console("s3://raw-bucket/legislation", "ap-southeast-2") == \
        "https://ap-southeast-2.console.aws.amazon.com/s3/buckets/raw-bucket?region=ap-southeast-2&prefix=legislation/&tab=objects"
    assert lambda_console("writer", "ap-southeast-2").endswith("/lambda/home?region=ap-southeast-2#/functions/writer")
    assert lambda_console("writer-${each.key}", "ap-southeast-2") is None


def test_snowsight_links_need_an_aws_account_and_a_full_name():
    ctx = {"account": "WM01634", "region": "AWS_AP_SOUTHEAST_2"}
    assert snowsight(ctx, "DB.RAW.T", "table") == "https://app.snowflake.com/ap-southeast-2/wm01634/#/data/databases/DB/schemas/RAW/table/T"
    assert snowsight(ctx, "T", "table") is None


INVENTORY = [{"name": "repo", "remote": "https://github.com/org/repo.git"}]


def test_an_operation_links_its_code_its_function_and_its_schedule(tmp_path):
    (tmp_path / layout_path("evidence")).mkdir(parents=True)
    (tmp_path / layout_path("evidence") / "repo.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"id": "R-1", "location": "repo:svc/w.py:18"}, {"id": "R-2", "location": "repo:tf/lambda.tf:1"},
        {"id": "R-3", "location": "repo:tf/sched.tf:30"}]), encoding="utf-8")
    model = {"context": {"region": "AWS_AP_SOUTHEAST_2"},
             "entities": [{"id": "op:w", "type": "operation", "name": "write", "attrs": {}, "evidence": ["R-1"]},
                          {"id": "tf:repo:aws_lambda_function.w", "type": "infrastructure_resource", "name": "aws_lambda_function.w", "evidence": ["R-2"],
                           "attrs": {"resource_type": "aws_lambda_function", "function_name": "w", "repo": "repo", "path": "tf/lambda.tf"}},
                          {"id": "tf:repo:aws_scheduler_schedule.s", "type": "infrastructure_resource", "name": "aws_scheduler_schedule.s", "evidence": ["R-3"],
                           "attrs": {"resource_type": "aws_scheduler_schedule", "repo": "repo", "path": "tf/sched.tf"}}],
             "relations": [{"type": "runs", "from": "tf:repo:aws_lambda_function.w", "to": "op:w", "confidence": "inferred", "evidence": ["R-2"]},
                           {"type": "runs", "from": "tf:repo:aws_scheduler_schedule.s", "to": "tf:repo:aws_lambda_function.w", "confidence": "observed", "evidence": ["R-3"]}]}
    run = {"repositories": [{"name": "repo", "head": "abc123"}]}
    links = Linker(tmp_path, model, run, inventory=INVENTORY).links({"id": "op:w", "type": "operation", "evidence": ["R-1"],
                                               "implemented_by": [{"repo": "repo", "path": "svc/w.py"}]})
    urls = [x["url"] for x in links]
    assert urls[0] == "https://github.com/org/repo/blob/abc123/svc/w.py#L18"
    assert any(u.endswith("#/functions/w") for u in urls) and any(u.endswith("tf/sched.tf#L30") for u in urls)
    assert all(u.startswith("https://") for u in urls)


def _linker(tmp_path, repo):
    (tmp_path / layout_path("evidence")).mkdir(parents=True)
    model = {"context": {}, "entities": [], "relations": []}
    return Linker(tmp_path, model, {"repositories": [dict({"name": "repo", "head": "abc123"}, **repo)]}, inventory=INVENTORY)


def test_a_link_to_a_dirty_working_copy_warns_that_it_shows_the_commit(tmp_path):
    link = _linker(tmp_path, {"status": "dirty", "dirty_files": ["svc/w.py"]}).code("repo", "svc/w.py", [])
    assert link["url"].startswith("https://github.com/org/repo/blob/abc123/")
    assert "WARNING" in link["note"] and "uncommitted" in link["note"]


def test_an_unchanged_file_in_a_dirty_repository_has_no_warning_when_the_changed_files_are_known(tmp_path):
    assert "WARNING" not in _linker(tmp_path, {"status": "dirty", "dirty_files": ["other.py"]}).code("repo", "svc/w.py", [])["note"]


def test_a_dirty_repository_without_a_file_list_warns_for_every_link(tmp_path):
    assert "WARNING" in _linker(tmp_path, {"status": "dirty"}).code("repo", "svc/w.py", [])["note"]


def test_an_unreadable_working_copy_state_is_said(tmp_path):
    assert "could not be read" in _linker(tmp_path, {"status": "unknown", "dirty_files": []}).code("repo", "a.py", [])["note"]


def test_a_clean_working_copy_has_no_warning(tmp_path):
    assert "WARNING" not in _linker(tmp_path, {"status": "clean", "dirty_files": []}).code("repo", "a.py", [])["note"]


def test_a_branch_link_has_no_working_copy_warning(tmp_path):
    linker = _linker(tmp_path, {"status": "dirty", "dirty_files": ["a.py"], "extra_branches": {"feature": "def456"}})
    assert "WARNING" not in linker.code("repo@feature", "a.py", [])["note"]
