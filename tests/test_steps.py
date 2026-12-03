"""The steps of an operation come only from the model and the evidence, in the order that the data moves."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.core import layout_path  # noqa: E402
from pipewright.links import Linker  # noqa: E402
from pipewright.steps import Stories  # noqa: E402

EVIDENCE = [
    {"id": "R-w", "source": "repo", "kind": "s3_write", "location": "repo:svc/W/write.py:18", "attrs": {"call": "put_file", "key_template": 'f"legislation/rss/{x}.xml"'}},
    {"id": "R-e", "source": "repo", "kind": "py_env_read", "location": "repo:svc/W/constants.py:8", "attrs": {"env": "S3_BUCKET"}},
    {"id": "R-l", "source": "repo", "kind": "tf_lambda_env", "location": "repo:tf/lambda.tf:32", "attrs": {"var": "S3_BUCKET", "value": "local.bucket", "lambda": "w"}},
    {"id": "R-s", "source": "repo", "kind": "tf_schedule_target", "location": "repo:tf/sched.tf:31", "attrs": {}},
    {"id": "D-1", "source": "db", "kind": "db_stage", "location": "conn:DB1.STG.S3_X", "attrs": {}},
]


def model():
    ent = lambda i, t, n, **a: {"id": i, "type": t, "name": n, "attrs": a, "evidence": []}  # noqa: E731
    return {"context": {}, "entities": [
        ent("tf:sched", "infrastructure_resource", "aws_scheduler_schedule.feeds", resource_type="aws_scheduler_schedule", schedule_expression="each.value.expression"),
        ent("tf:lambda", "infrastructure_resource", "aws_lambda_function.w", resource_type="aws_lambda_function", function_name="w", handler="fn.handler"),
        ent("file:w", "code_file", "write.py"), ent("op:w", "operation", "write s3 legislation/rss/", op_kind="file_write"),
        ent("loc:s3", "external_location", "s3://raw/legislation"),
        ent("obj:A", "stage", "S3_X", fq="DB1.STG.S3_X"), ent("obj:B", "stage", "S3_X", fq="DB2.STG.S3_X"),
        ent("op:b", "operation", "build t", op_kind="dbt_build"), ent("obj:T", "table", "T", fq="DB1.INT.T")],
        "relations": [
        {"type": "runs", "from": "tf:sched", "to": "tf:lambda", "confidence": "observed", "evidence": ["R-s"]},
        {"type": "runs", "from": "tf:lambda", "to": "op:w", "confidence": "inferred", "evidence": ["R-l"]},
        {"type": "implements", "from": "file:w", "to": "op:w", "confidence": "observed", "evidence": ["R-w"]},
        {"type": "writes", "from": "op:w", "to": "loc:s3", "confidence": "resolved", "evidence": ["R-w", "R-l", "R-e"]},
        {"type": "points_to", "from": "obj:A", "to": "loc:s3", "confidence": "observed", "evidence": ["D-1"]},
        {"type": "points_to", "from": "obj:B", "to": "loc:s3", "confidence": "observed", "evidence": ["D-1"]},
        {"type": "writes", "from": "op:b", "to": "obj:T", "confidence": "resolved", "evidence": []}]}


def stories(tmp_path):
    (tmp_path / layout_path("evidence")).mkdir(parents=True)
    (tmp_path / layout_path("evidence") / "repo.jsonl").write_text("\n".join(json.dumps(e) for e in EVIDENCE), encoding="utf-8")
    m = model()
    return Stories(Linker(tmp_path, m, {"repositories": [{"name": "repo", "head": "abc123"}]}, inventory=[{"name": "repo", "remote": "https://github.com/org/repo.git"}]))


def test_the_steps_follow_the_data_from_the_schedule_to_the_stages(tmp_path):
    s = stories(tmp_path).of({"id": "op:w", "type": "operation"})
    texts = [x["text"] for x in s["steps"]]
    assert texts[0].startswith("The schedule feeds starts the Lambda function w")
    assert texts[1].startswith("The Lambda function w runs this code")
    assert [x for x in texts if "environment variable" in x][0] == texts[3]          # the bucket name before the write call
    assert texts[-1] == "DB1.STG.S3_X, DB2.STG.S3_X read that location."             # full names where the short names are the same
    assert s["steps"][1]["confidence"] == "inferred"
    assert s["steps"][0]["url"] == "https://github.com/org/repo/blob/abc123/tf/sched.tf#L31"
    assert s["summary"].startswith("The schedule feeds starts the Lambda function w, and that runs it.")


def test_an_operation_that_nothing_runs_says_so(tmp_path):
    st = stories(tmp_path)
    assert st.of({"id": "op:b", "type": "operation"})["summary"].startswith("Nothing in the evidence runs it.")
    assert st.of({"id": "obj:T", "type": "table"}) is None
