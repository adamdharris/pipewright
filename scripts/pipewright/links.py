"""Links from a map node to its source: GitHub, the AWS console and Snowsight.

The links are a view of facts in the model, the run manifest and the evidence locations.
They hold no credentials and they do not check access: the source system decides who can
open them. A Git link opens the commit that discovery read, so it shows the code that the
evidence cites. An AWS console link opens in the account that the person is signed in to.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from .core import github_repo, read_evidence

SNOWSIGHT_KINDS = {"table", "view", "stage"}
SCHEDULE_TYPES = ("aws_scheduler_schedule", "aws_cloudwatch_event_target")


def github(remote: str | None, commit: str | None, path: str | None = None, line: int | None = None) -> str | None:
    org_name = github_repo(remote)
    if not org_name:
        return None
    base, ref = f"https://github.com/{org_name[0]}/{org_name[1]}", quote(commit or "HEAD", safe="")
    if not path:
        return f"{base}/tree/{ref}"
    return f"{base}/blob/{ref}/{quote(path)}" + (f"#L{line}" if line else "")


def aws_region(scope: dict | None, context: dict | None) -> str | None:
    """SCOPE.yml aws.region, else the AWS region of the Snowflake account, for example AWS_AP_SOUTHEAST_2."""
    r = ((scope or {}).get("aws") or {}).get("region")
    if r:
        return r
    m = re.fullmatch(r"AWS_([A-Z]+_[A-Z]+_\d+)", str((context or {}).get("region") or ""))
    return m.group(1).lower().replace("_", "-") if m else None


def console(region: str | None) -> str:
    return f"https://{region}.console.aws.amazon.com" if region else "https://console.aws.amazon.com"


def s3_console(url: str | None, region: str | None) -> str | None:
    m = re.match(r"s3://([a-z0-9.\-]+)/?(.*)$", url or "")
    if not m:
        return None
    prefix = m.group(2).strip("/")
    return (f"{console(region)}/s3/buckets/{m.group(1)}?" + (f"region={region}&" if region else "")
            + (f"prefix={quote(prefix + '/')}&" if prefix else "") + "tab=objects")


def lambda_console(name: str | None, region: str | None) -> str | None:
    if not name or "${" in name:
        return None
    return f"{console(region)}/lambda/home" + (f"?region={region}" if region else "") + f"#/functions/{quote(name)}"


def scheduler_console(region: str | None) -> str:
    return f"{console(region)}/scheduler/home" + (f"?region={region}" if region else "") + "#schedules"


def snowsight_home(context: dict | None, page: str = "#/workspaces") -> str | None:
    """A Snowsight page of the account, for example the Workspaces, where a person runs a query.
    Only AWS regions are mapped; the account is the locator."""
    acct, reg = (context or {}).get("account"), str((context or {}).get("region") or "")
    m = re.fullmatch(r"AWS_([A-Z]+_[A-Z]+_\d+)", reg)
    return f"https://app.snowflake.com/{m.group(1).lower().replace('_', '-')}/{acct.lower()}/{page}" if acct and m else None


def snowsight(context: dict | None, fq: str | None, kind: str) -> str | None:
    """The Snowsight page of an object."""
    parts = (fq or "").split(".")
    if len(parts) != 3:
        return None
    db, schema, name = (quote(p, safe="") for p in parts)
    return snowsight_home(context, f"#/data/databases/{db}/schemas/{schema}" + (f"/{kind}/{name}" if kind in SNOWSIGHT_KINDS else ""))


class Linker:
    """The links of each node. It also holds the evidence of the run by id, and the relations by
    (type, to) and (type, from), for the other views of the map."""

    def __init__(self, d: Path, model: dict, run: dict, scope: dict | None = None, inventory: list[dict] = ()):
        self.E = {e["id"]: e for e in model["entities"]}
        self.ev = {e["id"]: e for e in read_evidence(d)}
        self.to: dict[tuple, list[dict]] = {}
        self.of: dict[tuple, list[dict]] = {}
        for r in model["relations"]:
            self.to.setdefault((r["type"], r["to"]), []).append(r)
            self.of.setdefault((r["type"], r["from"]), []).append(r)
        self.ctx = model.get("context") or {}
        self.region = aws_region(scope, self.ctx)
        inv = {r["name"]: r for r in inventory}   # repo_inventory.json: the remote of each repository
        self.repos = {r["name"]: {"remote": inv.get(r["name"], {}).get("remote"), "head": r.get("head"), "branches": r.get("extra_branches") or {},
                                  "path": r.get("path"), "status": r.get("status"), "dirty_files": r.get("dirty_files")}
                      for r in run.get("repositories", [])}
        self.pushed: dict[tuple, bool] = {}

    def on_remote(self, base: str, commit: str) -> bool:
        """Whether a remote branch in the local copy holds the commit. GitHub cannot show a commit that was not pushed."""
        k = (base, commit)
        if k not in self.pushed:
            path = (self.repos.get(base) or {}).get("path")
            try:
                out = subprocess.run(["git", "-C", path, "branch", "-r", "--contains", commit], capture_output=True, text=True, timeout=30).stdout
            except Exception:
                out = ""
            self.pushed[k] = bool(out.strip())
        return self.pushed[k]

    def line(self, evidence: list[str], repo: str, path: str) -> int | None:
        for x in evidence:
            parts = (self.ev.get(x) or {}).get("location", "").split(":")
            if len(parts) >= 3 and parts[0] == repo and ":".join(parts[1:-1]) == path and parts[-1].isdigit() and int(parts[-1]):
                return int(parts[-1])
        return None

    def working_copy_warning(self, r: dict, path: str) -> str | None:
        """Evidence is read from the working copy; a link opens the commit. Say so when the two can differ."""
        status, dirty = r.get("status"), r.get("dirty_files")
        if status == "unknown":
            return "the state of the working copy could not be read, so this committed version can differ from the evidence"
        if status != "dirty":
            return None
        if dirty is not None and not any(path == d or path.endswith("/" + d) or d.endswith("/" + path) or (d.endswith("/") and path.startswith(d)) for d in dirty):
            return None
        return "WARNING: the evidence came from a working copy with uncommitted changes, so this committed version can differ from it"

    def code(self, repo: str, path: str, evidence: list[str], label: str | None = None) -> dict | None:
        base, _, branch = repo.partition("@")
        r = self.repos.get(base) or {}
        commit = r["branches"].get(branch) if branch else r.get("head")
        line = self.line(evidence, repo, path)
        url = github(r.get("remote"), commit, path, line)
        name = label or f"{path.rsplit('/', 1)[-1]}{f' line {line}' if line else ''}"
        note = f"{base} at commit {commit}" if commit else base
        if url and commit and r.get("path") and not self.on_remote(base, commit):
            note += "; this commit is on no remote branch of the local copy, so GitHub can fail to show it"
        warning = None if branch else self.working_copy_warning(r, path)     # a branch is read from its ref, not the working copy
        if url and warning:
            note += "; " + warning
        return {"label": name, "url": url, "system": "GitHub", "note": note} if url else None

    def links(self, node: dict) -> list[dict]:
        nid, typ = node["id"], node["type"]
        e = self.E.get(nid, {})
        a = e.get("attrs", {})
        out = []
        if typ == "operation":
            ev = (node.get("evidence") or []) + [x for r in self.to.get(("implements", nid), []) for x in r["evidence"]]
            for c in node.get("implemented_by") or []:
                repo = c["repo"] + (f"@{c['branch']}" if c.get("branch") else "")
                out.append(self.code(repo, c["path"], ev))
            out += self.runners(nid, set())
        elif typ == "external_location":
            url = e.get("name") or node.get("name")
            u = s3_console(url, self.region)
            out.append(u and {"label": f"{str(url).removeprefix('s3://').rstrip('/')}/ in the S3 console", "url": u, "system": "AWS",
                              "note": "bucket and prefix; opens in the account you are signed in to"})
        elif typ == "code_file":
            out.append(self.code(a.get("repo", ""), a.get("path", ""), e.get("evidence") or []))
        elif typ in ("table", "view", "stage", "procedure", "function", "task", "pipe", "stream", "file_format"):
            fq = node.get("fq") or a.get("fq")
            u = snowsight(self.ctx, fq, typ)
            name, kind = str(fq or "").rsplit(".", 1)[-1], typ.replace("_", " ")
            if typ in SNOWSIGHT_KINDS:        # the link opens the object page
                label = f"{kind.capitalize()} {name} in Snowsight"
            else:                             # the link opens the schema: the object page needs more than the name
                label = f"Schema {str(fq).rsplit('.', 1)[0]} in Snowsight (find the {kind} {name})"
            out.append(u and {"label": label, "url": u, "system": "Snowflake", "note": f"{fq} · account {self.ctx.get('account')}"})
        elif typ == "integration":
            # a storage integration names the IAM role that it uses; IAM is global, so the link needs no region
            arn = re.match(r"arn:aws:iam::(\d{12}):role/(.+)$", str(a.get("storage_aws_role_arn") or ""))
            out.append(arn and {"label": f"IAM role {arn.group(2)} in the AWS console", "system": "AWS",
                                "url": f"https://console.aws.amazon.com/iam/home#/roles/details/{quote(arn.group(2), safe='')}",
                                "note": f"account {arn.group(1)}, from the role ARN; opens in the account you are signed in to"})
            for r in self.to.get(("trusts", nid), []):
                src = self.E.get(r["from"], {})
                sa = src.get("attrs", {})
                if sa.get("repo") and sa.get("path"):
                    c = self.code(sa["repo"], sa["path"], src.get("evidence") or [], label=f"Terraform for {src.get('name')}")
                    out.append(c and dict(c, note=c["note"] + f"; the link to this integration is {r['confidence']}"))
        # the code that defines the object, for example its CREATE statement
        for r in self.to.get(("defines", nid), [])[:3]:
            f = self.E.get(r["from"], {})
            fa = f.get("attrs", {})
            if f.get("type") == "code_file" and fa.get("repo") and fa.get("path"):
                repo = fa["repo"] + (f"@{fa['branch']}" if fa.get("branch") else "")
                c = self.code(repo, fa["path"], r.get("evidence") or [])
                out.append(c and dict(c, label=f"Definition in {c['label']}",
                                      note=c["note"] + ("" if r["confidence"] == "observed" else f"; the link is {r['confidence']}")))
        return [x for x in out if x]

    def runners(self, nid: str, seen: set) -> list[dict]:
        """The Lambda functions and schedules that run a node, and the Terraform that declares them."""
        out = []
        for r in self.to.get(("runs", nid), []):
            src = self.E.get(r["from"])
            if not src or src["id"] in seen:
                continue
            seen.add(src["id"])
            a = src.get("attrs", {})
            if a.get("resource_type") == "aws_lambda_function":
                u = lambda_console(a.get("function_name"), self.region)
                out.append(u and {"label": f"Lambda {a.get('function_name')} in the console", "url": u, "system": "AWS",
                                  "note": "opens in the account you are signed in to" + ("" if r["confidence"] == "observed" else f"; the link to this code is {r['confidence']}")})
            elif a.get("resource_type") in SCHEDULE_TYPES:
                out.append({"label": "EventBridge schedules in the console", "url": scheduler_console(self.region), "system": "AWS",
                            "note": f"find {src['name']}; opens in the account you are signed in to"})
            if a.get("repo") and a.get("path"):
                out.append(self.code(a["repo"], a["path"], src.get("evidence") or [], label=f"Terraform for {src['name']}"))
            out += self.runners(src["id"], seen)
        return out
