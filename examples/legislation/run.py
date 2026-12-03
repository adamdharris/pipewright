#!/usr/bin/env python3
"""Run the legislation pipeline end to end on your own computer: S3 landing, extract, dbt, and the graph load.

usage: python examples/legislation/run.py [--keep-s3]

1. Starts a local S3 server (moto) unless S3_ENDPOINT_URL names one, and lands the sample in the bucket.
2. Extracts the raw files from the bucket into acts, provisions, citations and amendments (JSON Lines).
3. Runs dbt build on DuckDB: the source models load the raw tables, the marts make the graph tables.
4. Loads Neo4j when NEO4J_URI is set. Otherwise it writes the load to .demo/load.cypher.jsonl.

Everything it writes is in examples/legislation/.demo/. It needs: pip install boto3 "moto[server]" dbt-duckdb neo4j.
--keep-s3 keeps the local S3 server running at the end, until you press Enter.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEMO = HERE / ".demo"
sys.path.insert(0, str(HERE / "pipeline"))
sys.path.insert(0, str(HERE / "graph"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def local_s3():
    """A moto S3 server on 127.0.0.1, and the environment that points boto3 at it."""
    from moto.server import ThreadedMotoServer
    port = free_port()
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=port, verbose=False)
    server.start()
    os.environ["S3_ENDPOINT_URL"] = f"http://127.0.0.1:{port}"
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        os.environ.setdefault(k, "demo")
    os.environ.setdefault("AWS_DEFAULT_REGION", "eu-west-2")
    for k in ("NO_PROXY", "no_proxy"):                   # a proxy must not get the requests to the local server
        os.environ[k] = ",".join(x for x in [os.environ.get(k, ""), "127.0.0.1", "localhost"] if x)
    return server


def dbt_build() -> None:
    env = {**os.environ, "LEGISLATION_EXTRACTED_DIR": str(DEMO / "extracted"), "LEGISLATION_DUCKDB": str(DEMO / "legislation.duckdb")}
    cmd = [sys.executable, "-m", "dbt.cli.main", "build", "--project-dir", str(HERE / "dbt"), "--profiles-dir", str(HERE / "dbt" / "local"),
           "--target-path", str(DEMO / "dbt-target"), "--log-path", str(DEMO / "dbt-logs")]
    subprocess.run(cmd, env=env, check=True)


def main(argv: list[str]) -> int:
    import load_neo4j
    import s3_steps
    DEMO.mkdir(exist_ok=True)
    server = None if os.environ.get("S3_ENDPOINT_URL") else local_s3()
    try:
        s3 = s3_steps.client()
        bucket = os.environ.get("LEGISLATION_BUCKET", s3_steps.DEFAULT_BUCKET)
        keys = s3_steps.land(s3, bucket)
        print(f"1 land     {len(keys)} files in s3://{bucket}/{s3_steps.RAW} ({os.environ['S3_ENDPOINT_URL']})")
        counts = s3_steps.extract(s3, bucket, DEMO / "extracted")
        print("2 extract  " + ", ".join(f"{n} {k}" for k, n in counts.items()))
        print("3 dbt build")
        dbt_build()
        print("4 graph")
        load_neo4j.main(["--duckdb", str(DEMO / "legislation.duckdb")])
        if server and "--keep-s3" in argv:
            input(f"The local S3 server is at {os.environ['S3_ENDPOINT_URL']}. Press Enter to stop it. ")
    finally:
        if server:
            server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
