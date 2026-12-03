"""S3 writes in code must link to the stage location through the Terraform that sets the bucket."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_model  # noqa: E402
import discover_repos  # noqa: E402
from discover_repos import hcl_values, s3_writes, top_level_assignments  # noqa: E402
from pipewright.core import Evidence, EvidenceLog, Workspace  # noqa: E402

SERVICE = '''
from ..constants import S3_BUCKET

def put_file(bucket: str, key: str = None, body=b""):
    pass

def process(feed_type):
    key = f"legislation/rss/{feed_type}/{feed_type}.xml"
    put_file(bucket=S3_BUCKET, key=key, body=b"x")
    s3.get_object(Bucket=S3_BUCKET, Key=key)
'''
CONSTANTS = 'import os\nS3_BUCKET = os.environ["S3_BUCKET"]\n'
LAMBDA = '''
resource "aws_lambda_function" "writer" {
  function_name = "writer"
  s3_key        = "${local.prefix}/FeedWriter-${local.version}.zip"
  handler       = "fn.index.handler"
  environment {
    variables = {
      S3_BUCKET = local.bucket_name
    }
  }
}
'''
LOCALS = '''
locals {
  bucket_name = local.workspace["environment"] == "dev" ? "raw-bucket" : "raw-bucket-${local.workspace["environment"]}"
  feeds = [{
    name = "nested"
  }]
}
'''
SCHEDULE = '''
resource "aws_scheduler_schedule" "feeds" {
  for_each            = { for f in local.feeds : f.name => f }
  schedule_expression = "cron(5 1 * * ? *)"
  target {
    arn   = aws_lambda_function.writer.arn
    input = jsonencode({ data_source = "legislation" })
  }
}
'''
OTHER_SCHEDULE = '''
resource "aws_scheduler_schedule" "other" {
  schedule_expression = "cron(0 2 * * ? *)"
  target {
    arn   = aws_lambda_function.writer.arn
    input = jsonencode({ data_source = "permits" })
  }
}
'''


def test_a_write_call_gives_the_bucket_name_and_the_key_prefix():
    (w,) = s3_writes(SERVICE)
    assert (w["call"], w["bucket_expr"], w["key_prefix"]) == ("put_file", "S3_BUCKET", "legislation/rss/")


def test_a_literal_bucket_is_kept():
    (w,) = s3_writes('s3.put_object(Bucket="my-bucket", Key=f"a/{x}")')
    assert (w["bucket"], w["key_prefix"]) == ("my-bucket", "a/")


def test_a_ternary_gives_both_branches_and_ignores_the_condition():
    assert hcl_values(LOCALS.splitlines()[2].split("=", 1)[1]) == ["raw-bucket", 'raw-bucket-${local.workspace["environment"]}']
    assert hcl_values("local.x") == []


def test_nested_block_entries_are_not_top_level():
    body = LOCALS.split("{", 1)[1].rsplit("}", 1)[0]
    assert [n for _, n, _ in top_level_assignments(body)] == ["bucket_name", "feeds"]


def test_terraform_lines_point_at_the_keyword_not_the_blank_lines_before_it(tmp_path):
    from pipewright.core import Relevance
    log = EvidenceLog(tmp_path / "e.jsonl")
    text = "locals {\n  a = 1\n}\n\n\n" + SCHEDULE.lstrip("\n")
    discover_repos.RepoScanner({"name": "repo", "path": str(tmp_path)}, Relevance(["legislation"]), [], log).scan("t.tf", "terraform", text)
    lines = {e.kind: int(e.location.rsplit(":", 1)[1]) for e in log.items.values() if e.subject == "aws_scheduler_schedule.feeds"}
    assert lines == {"tf_resource": 6, "tf_schedule_target": 6}


def test_the_model_links_code_schedule_and_stage(tmp_path):
    repo = tmp_path / "repo"
    for rel, text in {"service/FeedWriter/fn/services/legislation.py": SERVICE, "service/FeedWriter/fn/constants.py": CONSTANTS,
                      "terraform/lambda.tf": LAMBDA, "terraform/locals.tf": LOCALS, "terraform/scheduler_legislation.tf": SCHEDULE,
                      "terraform/scheduler_other.tf": OTHER_SCHEDULE}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    ws = Workspace(tmp_path, "t")
    ws.dir.mkdir(parents=True)
    (ws.dir / "SCOPE.yml").write_text(f"system: t\nseeds: {{keywords: [legislation]}}\nrepositories:\n  - {{name: repo, path: '{repo.as_posix()}'}}\n",
                                      encoding="utf-8")
    ws.path("evidence").mkdir()
    db = EvidenceLog(ws.path("evidence", "db.jsonl"))
    db.add(Evidence("db", "db_stage", "DB.RAW.S3_LEGISLATION", "conn:DB.RAW.S3_LEGISLATION", "", {"url": "s3://raw-bucket/legislation/"}, True))
    db.write()
    assert discover_repos.main(["t", "--workspace", str(tmp_path)]) == 0
    assert build_model.main(["t", "--workspace", str(tmp_path)]) == 0         # 0: no record is unaccounted
    model, coverage = (json.loads(ws.path(f).read_text(encoding="utf-8")) for f in ("model.json", "coverage.json"))
    R = {r["id"]: r for r in model["relations"]}
    op = "op:s3write:repo:service/FeedWriter/fn/services/legislation.py"
    assert R[f"writes:{op}->loc:s3://raw-bucket/legislation"]["confidence"] == "resolved"
    assert R[f"runs:tf:repo:aws_lambda_function.writer->{op}"]["confidence"] == "inferred"
    assert R["runs:tf:repo:aws_scheduler_schedule.feeds->tf:repo:aws_lambda_function.writer"]["confidence"] == "observed"
    assert not any("aws_scheduler_schedule.other" in r for r in R)     # names no seed: another source of the same function
    assert coverage["summary"]["unaccounted"] == 0
