#!/usr/bin/env python3
"""Land the legislation in an S3 bucket, then extract it to the four JSON Lines files that dbt loads.

usage: s3_steps.py land    [--bucket <name>] [--manifest <manifest.yml>]
       s3_steps.py extract [--bucket <name>] [--out <folder>]

land     puts each file of the sample in s3://<bucket>/raw/<jurisdiction>/<file name>, as it is.
extract  reads the raw files back from the bucket, parses them (parse.py), writes
         s3://<bucket>/extracted/<name>.jsonl, and a copy of each in --out for a local warehouse.

The bucket is LEGISLATION_BUCKET (default: example-legislation-landing). S3_ENDPOINT_URL points boto3 at a local S3
server, for example the one that run.py starts. Without it, boto3 uses AWS with your own credentials.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import parse  # noqa: E402

DEFAULT_MANIFEST = HERE.parent / "sample" / "manifest.yml"
DEFAULT_BUCKET = "example-legislation-landing"
RAW, EXTRACTED = "raw/", "extracted/"


def opt(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def client():
    import boto3
    return boto3.client("s3", endpoint_url=os.environ.get("S3_ENDPOINT_URL") or None,
                        region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-west-2"))


def ensure_bucket(s3, bucket: str) -> None:
    names = {b["Name"] for b in s3.list_buckets().get("Buckets", [])}
    if bucket not in names:
        region = s3.meta.region_name
        s3.create_bucket(Bucket=bucket, **({} if region == "us-east-1" else
                                           {"CreateBucketConfiguration": {"LocationConstraint": region}}))


def raw_key(source: dict) -> str:
    return f"{RAW}{source['jurisdiction']}/{Path(source['file']).name}"


def land(s3, bucket: str, manifest_path: Path = DEFAULT_MANIFEST) -> list[str]:
    """Put each sample file in the raw area of the bucket. Returns the keys."""
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    ensure_bucket(s3, bucket)
    keys = []
    for s in manifest["sources"]:
        key = raw_key(s)
        s3.put_object(Bucket=bucket, Key=key, Body=(manifest_path.parent / s["file"]).read_bytes(),
                      Metadata={"source-url": s["url"], "licence": s["licence"], "sha256": s.get("sha256", "")})
        keys.append(key)
    s3.put_object(Bucket=bucket, Key=f"{RAW}manifest.yml", Body=manifest_path.read_bytes())
    return keys


def extract(s3, bucket: str, out: Path) -> dict[str, int]:
    """Read the raw area back, parse it, and write the JSON Lines files to the bucket and to out."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        body = s3.get_object(Bucket=bucket, Key=f"{RAW}manifest.yml")["Body"].read()
        manifest = yaml.safe_load(body)
        for s in manifest["sources"]:                     # the raw files, laid out as the manifest names them
            f = work / s["file"]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(s3.get_object(Bucket=bucket, Key=raw_key(s))["Body"].read())
        (work / "manifest.yml").write_bytes(body)
        counts = parse.write(parse.parse(work / "manifest.yml"), out)
    for name in counts:
        s3.put_object(Bucket=bucket, Key=f"{EXTRACTED}{name}.jsonl", Body=(out / f"{name}.jsonl").read_bytes())
    return counts


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("land", "extract"):
        raise SystemExit(__doc__)
    bucket = opt(argv, "--bucket") or os.environ.get("LEGISLATION_BUCKET", DEFAULT_BUCKET)
    s3 = client()
    if argv[0] == "land":
        for k in land(s3, bucket, Path(opt(argv, "--manifest") or DEFAULT_MANIFEST)):
            print(f"s3://{bucket}/{k}")
    else:
        counts = extract(s3, bucket, Path(opt(argv, "--out") or "extracted"))
        print(", ".join(f"{n} {k}" for k, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
