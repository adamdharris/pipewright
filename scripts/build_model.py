#!/usr/bin/env python3
"""ASSESS: build the current-state model and the coverage ledger from evidence.

usage: build_model.py <system> [--workspace <dir>]

Reads   .modernise/analysis/<system>/raw/evidence/*.jsonl, repo_inventory.json
Writes  .modernise/analysis/<system>/data/model.json      entities and relations, each citing evidence
        .modernise/analysis/<system>/data/coverage.json   every relevant evidence record: used, unresolved, excluded or context

Model rules
  * Data objects and operations are entities. An operation (load, build, publish,
    view definition) reads and writes data objects. Code implements operations.
  * A relation exists only when evidence supports it. It records the resolution method
    and a confidence: observed, resolved (through configuration) or inferred (name match).
  * Layers are labels with a stated basis. They are not facts.
  * Nothing is dropped without a record: every relevant evidence record gets a
    coverage status. A record left without one is reported as "unaccounted".
"""
from __future__ import annotations

import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import COMMENT_RE, folder_of, grant_entity, norm_name, read_evidence, workspace_from_args  # noqa: E402
from pipewright import sqlscan  # noqa: E402
from pipewright.run import Run  # noqa: E402

CONF_RANK = {"observed": 3, "resolved": 2, "inferred": 1}
DB_KINDS = {"db_table": "table", "db_view": "view", "db_stage": "stage", "db_procedure": "procedure", "db_function": "function",
            "db_task": "task", "db_pipe": "pipe", "db_file_format": "file_format", "db_stream": "stream",
            "db_dynamic_table": "dynamic_table", "db_secret": "secret"}
DATA_TYPES = {"table", "view", "dynamic_table", "stream", "declared_object"}
FLOW_RELATIONS = {"reads", "writes", "points_to", "uses", "implements", "defines", "declares_source", "depends_on"}


# ------------------------------------------------------------------ model store

class Model:
    def __init__(self, evidence: list[dict]):
        self.entities: dict[str, dict] = {}
        self.relations: dict[str, dict] = {}
        self.ev = {e["id"]: e for e in evidence}
        self.cov: dict[str, dict] = {}

    # coverage
    def used(self, eid: str, ref: str):
        c = self.cov.setdefault(eid, {"status": "used", "refs": []})
        if c["status"] != "used":
            c.update(status="used", refs=[])
            c.pop("reason", None)
        if ref not in c["refs"]:
            c["refs"].append(ref)

    def mark(self, eid: str, status: str, reason: str):
        if self.cov.get(eid, {}).get("status") == "used":
            return
        self.cov[eid] = {"status": status, "reason": reason}

    # entities and relations
    def entity(self, eid_: str, etype: str, name: str, evidence: str | None = None, status: str = "exists", **attrs) -> dict:
        e = self.entities.get(eid_)
        if not e:
            e = self.entities[eid_] = {"id": eid_, "type": etype, "name": name, "status": status, "attrs": {}, "evidence": []}
        elif e["status"] != "exists" and status == "exists":
            e["status"] = "exists"
        e["attrs"].update({k: v for k, v in attrs.items() if v not in (None, "", [], {})})
        if evidence:
            if evidence not in e["evidence"]:
                e["evidence"].append(evidence)
            self.used(evidence, eid_)
        return e

    def relation(self, rtype: str, src: str, dst: str, evidence: str, confidence: str, method: str, **attrs) -> str | None:
        if src not in self.entities or dst not in self.entities or src == dst:
            return None
        rid = f"{rtype}:{src}->{dst}"
        r = self.relations.get(rid)
        if not r:
            r = self.relations[rid] = {"id": rid, "type": rtype, "from": src, "to": dst, "confidence": confidence,
                                       "resolution": [], "evidence": [], "attrs": {}}
        if CONF_RANK[confidence] > CONF_RANK[r["confidence"]]:
            r["confidence"] = confidence
        if method not in r["resolution"]:
            r["resolution"].append(method)
        if evidence not in r["evidence"]:
            r["evidence"].append(evidence)
        r["attrs"].update({k: v for k, v in attrs.items() if v not in (None, "", [], {})})
        self.used(evidence, rid)
        return rid


# ------------------------------------------------------------------ name resolution

def dbt_context(evidence: list[dict]) -> dict:
    """Per repo: the dbt default target (database, schema), the project folder, its model paths and the folder schemas.

    `folders` maps the top-level model folders to the schema that dbt builds them into. A +schema is a custom schema
    name: dbt's own generate_schema_name builds into "<target schema>_<custom>". Only a project that defines its own
    generate_schema_name macro (`schema_override`) can build into the custom name as it is written."""
    ctx: dict[str, dict] = {}
    overrides = set()
    for e in evidence:
        a = e.get("attrs") or {}
        repo = e["location"].split(":", 1)[0]
        if e["kind"] == "db_connection_profile" and a.get("is_default_target"):
            ctx.setdefault(repo, {}).update(database=(a.get("database") or "").upper(), schema=(a.get("schema") or "").upper(), profile_evidence=e["id"])
        if e["kind"] == "dbt_project":
            mc = (a.get("models_config") or {}).get(a.get("name"), {}) or {}
            path = e["location"].split(":")[1] if e["location"].count(":") >= 1 else ""
            root = path.rsplit("/", 1)[0] if "/" in path else ""
            ctx.setdefault(repo, {}).update(project=a.get("name"), project_dir=root, models_config=mc,
                                            model_paths=[str(p).strip("/") for p in a.get("model_paths") or ["models"]],
                                            project_evidence=e["id"])
        if e["kind"] == "dbt_macro_def" and e["subject"] == "generate_schema_name":
            path = e["location"].split(":")[1] if e["location"].count(":") >= 1 else ""
            if not re.search(r"(^|/)(dbt_packages|dbt_modules)/", path):   # a package macro does not name the schemas of the project
                overrides.add((repo, path))
    for repo, c in ctx.items():
        if "project" not in c:
            continue
        d = c["project_dir"]
        c["schema_override"] = any(r == repo and (not d or p.startswith(d + "/")) for r, p in overrides)
        c["folders"] = {f: folder_schema(c, [f]) for f, x in c["models_config"].items() if isinstance(x, dict) and x.get("+schema")}
    return ctx


def folder_schemas(c: dict, folders: list[str]) -> list[str]:
    """The schemas that dbt can build a model of the folder path `folders` (under the model path) into, most likely
    first, upper case: from the deepest +schema of dbt_project.yml, or the default target schema.

    dbt's own generate_schema_name gives "<target schema>_<custom>"; a project with its own macro usually gives the
    custom name as it is. The other form comes second, for a macro that the scan cannot see (in a package)."""
    cfg, custom = c.get("models_config") or {}, None
    for f in folders:
        cfg = cfg.get(f) if isinstance(cfg, dict) else None
        if not isinstance(cfg, dict):
            break
        custom = cfg.get("+schema") or cfg.get("schema") or custom
    default = c.get("schema") or None
    if not custom:
        return [default] if default else []
    custom = str(custom).strip().upper()
    if not default:
        return [custom]
    both = [f"{default}_{custom}", custom]
    return both[::-1] if c.get("schema_override") else both


def folder_schema(c: dict, folders: list[str]) -> str | None:
    """The most likely schema of folder_schemas."""
    return next(iter(folder_schemas(c, folders)), None)


def model_folders(c: dict, path: str) -> list[str] | None:
    """The folders of a model file below its model path, from a repository path. The dbt project can be in a subfolder
    of the repository (dbt/dbt_project.yml): the path is read relative to it. None when the file is not under a model path."""
    d = c.get("project_dir") or ""
    if d:
        if not path.startswith(d + "/"):
            return None
        path = path[len(d) + 1:]
    for mp in c.get("model_paths") or ["models"]:
        if path.startswith(mp + "/"):
            return path[len(mp) + 1:].split("/")[:-1]
    return None


class Resolver:
    def __init__(self, objects: dict[str, str], ctx: dict):
        self.objs = objects                       # FQ -> entity id
        self.ctx = ctx
        self.by_tail = defaultdict(list)
        for fq in objects:
            p = fq.split(".")
            self.by_tail[p[-1]].append(fq)
            self.by_tail[".".join(p[-2:])].append(fq)

    def render(self, name: str, repo: str) -> tuple[str, bool]:
        c = self.ctx.get(repo) or {}
        out, templated = name.lstrip("@").strip(), "{{" in name
        out = re.sub(r"\{\{\s*target\.database\s*\}\}", c.get("database") or "{{target.database}}", out)
        out = re.sub(r"\{\{\s*target\.schema\s*\}\}", c.get("schema") or "{{target.schema}}", out)
        out = re.sub(r"/.*$", "", out)            # stage path after the stage name
        return norm_name(out), templated

    def resolve(self, name: str, repo: str) -> tuple[str | None, str, str, str]:
        """(fq or None, confidence, method, rendered name). A miss gives the reason in `method`."""
        rendered, templated = self.render(name, repo)
        if "{" in rendered:
            return None, "", f"template cannot be resolved: {name}", rendered
        parts = rendered.split(".")
        c = self.ctx.get(repo) or {}
        if len(parts) == 2 and c.get("database"):
            parts = [c["database"]] + parts
            method = "dbt profile default database"
        else:
            method = "dbt profile target" if templated else "exact name"
        if len(parts) == 3:
            fq = ".".join(parts)
            if fq in self.objs:
                return fq, ("observed" if method == "exact name" else "resolved"), method, fq
            return None, "", f"no object {fq} in the scanned databases", fq
        cands = sorted(set(self.by_tail.get(rendered, [])))
        if len(cands) == 1:
            return cands[0], "inferred", "unique name match", rendered
        return None, "", (f"{len(cands)} objects named {rendered}" if cands else f"no object named {rendered} in the scanned databases"), rendered


# ------------------------------------------------------------------ build

def repo_of(e: dict) -> str:
    return e["location"].split(":", 1)[0]


def file_of(e: dict) -> tuple[str, str]:
    parts = e["location"].split(":")
    return parts[0], parts[1] if len(parts) > 2 else "."


def role_policies(role: dict, evidence: list[dict]) -> list[dict]:
    """The Terraform policies with actions that the repository of an IAM role resource attaches to it, or puts inline."""
    repo = repo_of(role)
    tf = [e for e in evidence if e["kind"] == "tf_resource" and repo_of(e) == repo]
    ref = role["subject"]
    names = {e["attrs"].get("policy_ref") for e in tf if e["attrs"].get("role_ref") == ref and e["attrs"].get("type") == "aws_iam_role_policy_attachment"}
    return sorted((e for e in tf if e["attrs"].get("actions") and (e["subject"] in names or (
        e["attrs"].get("type") == "aws_iam_role_policy" and e["attrs"].get("role_ref") == ref))), key=lambda e: e["subject"])


S3_LINK_KINDS = ("py_env_read", "tf_lambda_env", "tf_local", "tf_schedule_target")


def bucket_pattern(name: str) -> re.Pattern:
    """A bucket name from Terraform, where each ${...} placeholder can be any text."""
    return re.compile(".+".join(re.escape(p) for p in re.split(r"\$\{[^}]*\}", name)))


# "@db.schema.stage/path" in a load statement: the stage name, and the path of the files that it reads
STAGE_PATH = re.compile(r'@"?([A-Za-z_][\w$]*(?:"?\."?[A-Za-z_][\w$]*){0,2})"?(/[^\s\'")\];,]*)?')


NOT_A_READ = re.compile(r"(?i)\b(list|ls|remove|rm)\s+@")      # these read file names, or delete files, not content


def _landing_reads(m: Model, evidence: list[dict]) -> None:
    """Mark each folder of a stage listing: "named" when a path in code names it, "maybe" when a reference
    gives no path (a PATTERN or FILES option on another line can select any folder), else "no".
    The evidence keeps one line, so a path on the next line is not seen. Comments do not count."""
    stages = {x["attrs"]["fq"].upper(): x for x in m.entities.values()
              if x["type"] == "stage" and x["attrs"].get("fq") and (x["attrs"].get("landing") or {}).get("folders") is not None}
    if not stages:
        return
    reads = defaultdict(set)
    for e in evidence:
        x = e.get("excerpt") or ""
        if (e["kind"] not in ("stage_ref", "copy_into", "consumer_reference") or "@" not in x or COMMENT_RE.match(x)
                or (e.get("attrs") or {}).get("usage") == "comment" or NOT_A_READ.search(x)):
            continue
        for name, path in STAGE_PATH.findall(x):
            parts = name.replace('"', "").upper().split(".")
            # an unqualified name can match the same stage in more than one database; they list the same files
            for fq in [fq for fq in stages if fq.split(".")[-len(parts):] == parts]:
                reads[fq].add(path.lstrip("/"))
    for fq, x in stages.items():
        land, paths = x["attrs"]["landing"], sorted(reads.get(fq, set()))
        land["paths_read"] = paths[:60]
        for f in land["folders"]:
            named = any(p and ((p.endswith("/") and (f["folder"] + "/").startswith(p)) or (not p.endswith("/") and folder_of(p) == f["folder"]))
                        for p in paths)
            f["read_by_code"] = "named" if named else "maybe" if "" in paths else "no"


def s3_writes(m: Model, rel: list[dict], evidence: list[dict], file_entity) -> None:
    """Link S3 write calls in code to the external locations that stages read."""
    def by_repo(kind):
        out = defaultdict(list)
        for x in evidence:
            if x["kind"] == kind:
                out[file_of(x)[0].split("@", 1)[0]].append(x)
        return out
    env_reads, lambda_env, tf_locals, schedules = (by_repo(k) for k in S3_LINK_KINDS)
    locs = {x["name"].rstrip("/"): x["id"] for x in m.entities.values() if x["type"] == "external_location"}
    for e in rel:
        if e["kind"] != "s3_write":
            continue
        a = e.get("attrs") or {}
        repo, path = file_of(e)
        base = repo.split("@", 1)[0]
        prefix = (a.get("key_prefix") or "").strip("/")
        if not prefix:
            m.mark(e["id"], "unresolved", "S3 write: the object key has no fixed start in the code")
            continue
        links, own, conf = [], [], "observed"
        if a.get("bucket"):
            buckets, how = [a["bucket"]], f"bucket {a['bucket']} in the code"
        else:
            # the environment read nearest to this file: each service folder has its own constants
            same = [x for x in env_reads[base] if x["subject"] == a.get("bucket_expr")]
            env = max(same, key=lambda x: len(os.path.commonprefix([file_of(x)[1], path])), default=None)
            setters = [x for x in lambda_env[base] if env and x["attrs"].get("var") == env["attrs"].get("env")]
            # the Lambda function whose code artifact has the name of a folder in the path of this file
            own = [x for x in setters if x["attrs"].get("artifact") in path.split("/")]
            buckets = []
            for x in own or setters:
                vals = x["attrs"].get("values") or []
                local = next((t for t in tf_locals[base] if t["subject"] == x["attrs"].get("ref")), None)
                if not vals and local:
                    vals = local["attrs"].get("values") or []
                    links.append(local["id"])
                buckets += vals
                links.append(x["id"])
            if not buckets:
                m.mark(e["id"], "unresolved", f"S3 write: no Terraform in {base} sets the bucket {a.get('bucket_expr')}")
                continue
            links.append(env["id"])
            conf = "resolved"
            how = (f"bucket from {env['attrs']['env']}, set by "
                   + ", ".join(sorted({f"aws_lambda_function.{x['attrs']['lambda']}" for x in own or setters})) + " in Terraform")
        targets = {}
        for b in dict.fromkeys(buckets):
            for url, lid in locs.items():
                u = re.match(r"s3://([^/]+)/?(.*)$", url)
                if not (u and bucket_pattern(b).fullmatch(u.group(1))):
                    continue
                lp = u.group(2).strip("/")
                if not lp or prefix == lp or prefix.startswith(lp + "/"):
                    targets[lid] = conf                  # the files land inside the location
                elif lp.startswith(prefix):
                    targets.setdefault(lid, "inferred")  # the location is one part of what the code writes
        if not targets:
            m.mark(e["id"], "context", "S3 write to a location that no scanned stage reads")
            continue
        op = f"op:s3write:{repo}:{path}"
        m.entity(op, "operation", f"write s3 {prefix}/", e["id"], op_kind="file_write", language="python")
        m.relation("implements", file_entity(e), op, e["id"], "observed", "code that writes objects to S3")
        for lid, c in targets.items():
            method = f"S3 write with key {a.get('key_template') or prefix}; {how}"
            for ev in [e["id"]] + links:
                m.relation("writes", op, lid, ev, c, method)
        # the schedules that run the Lambda function of this code
        for lam in own:
            la = lam["attrs"]
            lrepo, lpath = file_of(lam)
            lid = f"tf:{lrepo}:aws_lambda_function.{la['lambda']}"
            m.entity(lid, "infrastructure_resource", f"aws_lambda_function.{la['lambda']}", lam["id"], resource_type="aws_lambda_function",
                     repo=base, path=lpath, function_name=la.get("function_name"), handler=la.get("handler"))
            m.relation("runs", lid, op, lam["id"], "inferred", f"a Lambda code artifact name ({la.get('artifact')}) that is a folder in the path of the file")
            # one function can serve many sources: keep the schedules whose definition names a seed
            for s in schedules[base]:
                if s["attrs"].get("target") == la["lambda"] and s.get("relevant"):
                    srepo, spath = file_of(s)
                    sid = f"tf:{srepo}:{s['subject']}"
                    m.entity(sid, "infrastructure_resource", s["subject"], s["id"], resource_type=s["attrs"].get("resource_type"), repo=base,
                             path=spath, schedule_expression=s["attrs"].get("schedule_expression"))
                    m.relation("runs", sid, lid, s["id"], "observed", "the schedule target is the Lambda function")
    for e in rel:
        if e["kind"] in S3_LINK_KINDS:
            m.mark(e["id"], "context", "S3 write resolution: no write uses it")


def build(evidence: list[dict], system: str, inventory=()) -> tuple[dict, dict]:
    """The current-state model and the coverage of a run, from its evidence records and its repository inventory.

    It reads no files. Every relevant record gets a coverage status; a record that no rule handles is unaccounted.
    """
    m = Model(evidence)
    rel = [e for e in evidence if e.get("relevant")]
    inventory = {r["name"]: r for r in inventory}

    # --- repositories and environments --------------------------------------------
    for e in rel:
        a = e.get("attrs") or {}
        if e["kind"] == "repo_meta":
            inv = inventory.get(e["subject"], {})
            m.entity(f"repo:{e['subject']}", "repository", e["subject"], e["id"], remote=a.get("remote"), branch=a.get("branch"),
                     last_commit=a.get("last_commit"), role_hint=inv.get("role_hint"), files=inv.get("file_count"))
        elif e["kind"] == "repo_missing":
            m.entity(f"repo:{e['subject']}", "repository", e["subject"], e["id"], status="missing", note=e["excerpt"])
    for name, inv in inventory.items():
        if f"repo:{name}" not in m.entities and inv.get("exists"):
            m.entity(f"repo:{name}", "repository", name, None, status="exists", git=False, files=inv.get("file_count"))
    for e in rel:
        if e["kind"] in ("repo_branch", "repo_branch_scanned"):
            base = e["subject"].split("@", 1)[0]
            if f"repo:{base}" in m.entities:
                m.entities[f"repo:{base}"]["attrs"].setdefault("branches", {})[e["subject"].split("@", 1)[1]] = e["excerpt"]
                m.used(e["id"], f"repo:{base}")

    # --- database objects ------------------------------------------------------------
    objects: dict[str, str] = {}
    for e in rel:
        a = e.get("attrs") or {}
        if e["kind"] in DB_KINDS:
            fq = e["subject"].upper()
            db, schema, name = fq.split(".")
            m.entity(f"db:{db}", "database", db)
            m.entity(f"schema:{db}.{schema}", "schema", f"{db}.{schema}")
            oid = f"obj:{fq}"
            m.entity(oid, DB_KINDS[e["kind"]], name, e["id"], fq=fq, database=db, schema=schema,
                     rows=a.get("row_count"), bytes=a.get("bytes"), created=a.get("created") or a.get("created_on"),
                     last_altered=a.get("last_altered"), columns=a.get("columns"), url=a.get("url"),
                     storage_integration=a.get("storage_integration"), owner=a.get("owner"), found_by=a.get("found_by"),
                     retention_days=a.get("retention_time"), table_type=a.get("table_type"))
            m.relation("contains", f"db:{db}", f"schema:{db}.{schema}", e["id"], "observed", "metadata")
            m.relation("contains", f"schema:{db}.{schema}", oid, e["id"], "observed", "metadata")
            objects[fq] = oid
        elif e["kind"] == "db_schema":
            db, schema = e["subject"].upper().split(".")
            m.entity(f"db:{db}", "database", db)
            m.entity(f"schema:{db}.{schema}", "schema", f"{db}.{schema}", e["id"], created=a.get("created_on"), retention_days=a.get("retention_time"))
            m.relation("contains", f"db:{db}", f"schema:{db}.{schema}", e["id"], "observed", "metadata")
        elif e["kind"] == "db_integration":
            m.entity(f"int:{e['subject'].upper()}", "integration", e["subject"], e["id"], **{k: v for k, v in a.items() if k != "comment"})
        elif e["kind"] == "db_role":
            m.entity(f"role:{e['subject'].upper()}", "role", e["subject"], e["id"], via=a.get("via"), grants_total=a.get("grants_total"))
        elif e["kind"] == "db_context":
            m.context = dict(a, evidence=e["id"])
            m.mark(e["id"], "context", "database session context (run manifest)")
    ctx = dbt_context(evidence)
    res = Resolver(objects, ctx)

    for e in rel:
        a = e.get("attrs") or {}
        k = e["kind"]
        if k == "db_stage":
            sid = f"obj:{e['subject'].upper()}"
            if a.get("url"):
                url = a["url"].rstrip("/")
                m.entity(f"loc:{url}", "external_location", url, e["id"])
                m.relation("points_to", sid, f"loc:{url}", e["id"], "observed", "stage URL")
            if a.get("storage_integration"):
                iid = f"int:{a['storage_integration'].upper()}"
                m.entity(iid, "integration", a["storage_integration"], None, status=m.entities.get(iid, {}).get("status", "named_only"))
                m.relation("uses", sid, iid, e["id"], "observed", "stage storage integration")
        elif k == "landing_listing":
            sid = f"obj:{e['subject'].upper()}"
            if sid in m.entities:
                m.entities[sid]["attrs"]["landing"] = {x: a.get(x) for x in ("files", "bytes", "newest", "oldest", "distinct_names", "file_names",
                                                                             "days_with_files", "folders", "folders_total")}
                m.used(e["id"], sid)
        elif k == "db_view_definition":
            vid = f"obj:{e['subject'].upper()}"
            if vid not in m.entities:
                m.mark(e["id"], "unresolved", "view not in the model")
                continue
            op = f"op:view:{e['subject'].upper()}"
            m.entity(op, "operation", f"define {m.entities[vid]['name']}", e["id"], op_kind="view_definition")
            m.relation("writes", op, vid, e["id"], "observed", "view definition")
            for s in sqlscan.scan_sql(a.get("definition", "")):
                if s.kind != "reads":
                    continue
                fq, conf, method, rendered = res.resolve(s.subject, "")
                if fq:
                    m.relation("reads", op, objects[fq], e["id"], conf, f"view definition; {method}")
        elif k == "db_dependency":
            r = a
            src = "obj:" + f"{r['referencing_database']}.{r['referencing_schema']}.{r['referencing_object_name']}".upper()
            dst = "obj:" + f"{r['referenced_database']}.{r['referenced_schema']}.{r['referenced_object_name']}".upper()
            if not m.relation("depends_on", src, dst, e["id"], "observed", "object dependencies"):
                m.mark(e["id"], "unresolved", "an object of the dependency is not in the model")
        elif k == "db_access_summary":
            oid = f"obj:{e['subject'].upper()}"
            if oid in m.entities:
                m.entities[oid]["attrs"].update(reads_90d=a.get("queries"), last_read=a.get("last_read"))
                m.used(e["id"], oid)
            else:
                m.mark(e["id"], "excluded", "read history for an object outside the model")
        elif k == "db_load_history":
            oid = f"obj:{e['subject'].upper()}"
            if oid in m.entities:
                m.entities[oid]["attrs"].update(last_load=a.get("last_load"), load_files_14d=a.get("files"))
                m.used(e["id"], oid)
        elif k in ("db_grant", "db_role_grant"):
            role = (a.get("grantee") or a.get("role") or "").upper()
            target = a.get("schema") or a.get("object") or ""
            gon = (a.get("granted_on") or ("SCHEMA" if a.get("schema") else "")).upper()
            tid = grant_entity(gon, target, m.entities)
            if not tid:
                m.mark(e["id"], "excluded", f"grant on {gon.lower() or 'object'} {target} outside the model")
                continue
            m.entity(f"role:{role}", "role", role, None, status=m.entities.get(f"role:{role}", {}).get("status", "exists"))
            m.relation("granted", f"role:{role}", tid, e["id"], "observed", "grant metadata", privilege=a.get("privilege"))

    # --- environments (dbt profiles, DCM targets) ------------------------------------
    for e in rel:
        a = e.get("attrs") or {}
        if e["kind"] == "db_connection_profile":
            env = f"env:{e['subject']}"
            m.entity(env, "environment", e["subject"], e["id"], database=a.get("database"), role=a.get("role"),
                     warehouse=a.get("warehouse"), default=a.get("is_default_target"), via="dbt profile")
            db = (a.get("database") or "").upper()
            if db:
                m.entity(f"db:{db}", "database", db, None, status=m.entities.get(f"db:{db}", {}).get("status", "not_scanned"))
                m.relation("targets", env, f"db:{db}", e["id"], "observed", "dbt profile")
            if a.get("role"):
                m.entity(f"role:{str(a['role']).upper()}", "role", str(a["role"]).upper(), None, status=m.entities.get(f"role:{str(a['role']).upper()}", {}).get("status", "named_only"))
                m.relation("uses", env, f"role:{str(a['role']).upper()}", e["id"], "observed", "dbt profile role")
        elif e["kind"] == "dcm_target":
            m.entity(f"env:dcm:{repo_of(e)}:{e['subject']}", "deployment_target", e["subject"], e["id"], account=a.get("account"), project=a.get("project"), repo=repo_of(e))

    # --- repository code -------------------------------------------------------------
    def file_entity(e: dict, ftype: str = "code_file") -> str:
        repo, path = file_of(e)
        base = repo.split("@", 1)[0]
        fid = f"file:{repo}:{path}"
        outside = bool((e.get("attrs") or {}).get("outside_scope"))
        if f"repo:{base}" not in m.entities:
            m.entity(f"repo:{base}", "repository", base, None, status="outside_scope" if outside else "exists")
        f = m.entity(fid, ftype, path.rsplit("/", 1)[-1], None, repo=base, path=path, branch=repo.split("@", 1)[1] if "@" in repo else None,
                     file_kind=(e.get("attrs") or {}).get("file_kind"), outside_scope=outside or None)
        if ftype == "dbt_model":
            f["type"] = "dbt_model"
        m.relation("contains", f"repo:{base}", fid, e["id"], "observed", "file in repository")
        return fid

    def target_entity(name: str, repo: str, e: dict, otype: str = "declared_object") -> tuple[str | None, str, str]:
        fq, conf, method, rendered = res.resolve(name, repo)
        if fq:
            return objects[fq], conf, method
        parts = rendered.split(".")
        if "{" in rendered or len(parts) < 2:
            return None, "", method
        if len(parts) == 2 and ctx.get(repo, {}).get("database"):
            parts = [ctx[repo]["database"]] + parts
        did = f"decl:{'.'.join(parts)}"
        schema_known = any(x["type"] == "schema" and x["name"].split(".")[-1] == parts[-2] for x in m.entities.values())
        if not schema_known and len(parts) == 2:
            # The schema exists in no scanned database: a structure of another system, for example a source.
            did = f"ext:struct:{'.'.join(parts)}"
            cols = (e.get("attrs") or {}).get("columns")
            m.entity(did, "external_structure", parts[-1], None, status="not_in_scanned_databases", fq=".".join(parts),
                     schema=parts[-2], columns=cols, note="schema not found in any scanned database")
            return did, "observed", "definition of a structure outside the scanned databases"
        m.entity(did, otype, parts[-1], None, status="not_in_database", fq=".".join(parts), note=method)
        return did, "observed", f"declared in code; {method}"

    # dbt projects and models
    for e in rel:
        if e["kind"] == "dbt_project":
            repo = repo_of(e)
            pid = f"dbt:{repo}:{e['subject']}"
            m.entity(pid, "dbt_project", e["subject"], e["id"], repo=repo, folders=ctx.get(repo, {}).get("folders"),
                     default_database=ctx.get(repo, {}).get("database"), default_schema=ctx.get(repo, {}).get("schema"))
            if f"repo:{repo}" in m.entities:
                m.relation("contains", f"repo:{repo}", pid, e["id"], "observed", "dbt_project.yml")
    projects = {repo_of(e): f"dbt:{repo_of(e)}:{e['subject']}" for e in rel if e["kind"] == "dbt_project"}
    model_ops: dict[tuple, str] = {}
    model_files: set[tuple] = set()
    by_file: dict[tuple, list[dict]] = defaultdict(list)
    for e in rel:
        if e["source"] == "repo" and e["location"].count(":") >= 2 and not (e.get("attrs") or {}).get("outside_scope"):
            by_file[file_of(e)].append(e)
    for (repo, path), es in by_file.items():
        fk = (es[0].get("attrs") or {}).get("file_kind")
        c = ctx.get(repo, {})
        folders = model_folders(c, path) if repo in projects else None
        is_model = fk in ("dbt_model_sql", "dbt_model_py") or (folders is not None and path.endswith(".py"))
        if not is_model:
            continue
        model = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        fid = file_entity(es[0], "dbt_model")
        op = f"op:build:{repo}:{model}"
        m.entity(op, "operation", f"build {model}", es[0]["id"], op_kind="dbt_build", language="python" if path.endswith(".py") else "sql")
        m.relation("implements", fid, op, es[0]["id"], "observed", "dbt model file")
        if repo in projects:
            m.relation("contains", projects[repo], fid, es[0]["id"], "observed", "model in dbt project")
        under_models = folders is not None or (repo not in projects and path.startswith("models/"))
        if folders is None:                       # a model file outside the model paths of the project: its first folder
            folders = path.split("/")[1:2] if path.count("/") >= 2 else []
        folder = "/".join(folders)
        # the schema that dbt names, or else the other form of the name when only that one is in the database
        schemas = folder_schemas(c, folders)
        schema = next((x for x in schemas if f"{c.get('database')}.{x}.{model.upper()}" in objects), schemas[0] if schemas else None)
        if c.get("database") and schema:          # dbt Python models also materialise a table
            fq = f"{c['database']}.{schema}.{model.upper()}"
            if fq in objects:
                m.relation("writes", op, objects[fq], c.get("project_evidence"), "resolved", f"dbt materialisation: schema {schema} for folder {folder}")
            else:
                did = f"decl:{fq}"
                m.entity(did, "declared_object", model.upper(), None, status="not_in_database", fq=fq, note="dbt model output not found")
                m.relation("writes", op, did, c.get("project_evidence"), "resolved", "dbt materialisation")
        model_ops[(repo, model)] = op
        if under_models:                          # its source() and ref() calls are reads of this build
            model_files.add((repo, path))

    sources = {}
    for e in rel:
        if e["kind"] == "dbt_source_def":
            a = e["attrs"]
            repo = repo_of(e)
            name = f"{a.get('database') or '{{ target.database }}'}.{a.get('schema') or a.get('source')}.{a.get('identifier') or a.get('table')}"
            fq, conf, method, rendered = res.resolve(name, repo)
            if fq and repo in projects:
                m.relation("declares_source", projects[repo], objects[fq], e["id"], conf, f"dbt source; {method}", source=e["subject"])
                sources[(repo, e["subject"].lower())] = (objects[fq], conf, method)
            else:
                m.mark(e["id"], "unresolved", f"dbt source {e['subject']}: {method}")

    hooks = [e for e in evidence if e["kind"] == "dbt_hook" and (e.get("attrs") or {}).get("runs") is not False]

    def bound_targets(b: dict | None, repo: str) -> list[tuple[str, str, str]]:
        """The objects that a Jinja target bound to source() or ref() names: (entity, confidence, method).
        An argument that is a macro parameter is read from each model hook that calls the macro with a literal value."""
        if not b:
            return []
        calls = [(b["args"], "Jinja variable")]
        if b.get("macro"):
            calls = []
            for h in hooks:
                if repo_of(h) == repo and b["macro"] in (h["attrs"].get("macros") or []):
                    for given in sqlscan.macro_call_args(h["attrs"].get("value") or "", b["macro"]):
                        args = [(given[x["param"]] if x["param"] < len(given) else None) if isinstance(x, dict) else x for x in b["args"]]
                        calls.append((args, f"macro {b['macro']} called in a model hook"))
        out = set()
        for args, via in calls:
            if not all(isinstance(x, str) for x in args):
                continue
            if b["call"] == "source" and len(args) == 2:
                s = sources.get((repo, f"{args[0]}.{args[1]}".lower()))
                if s:
                    out.add((s[0], "resolved", f"{via}: source('{args[0]}', '{args[1]}'); {s[2]}"))
            elif b["call"] == "ref" and args:
                tgt_op = model_ops.get((repo, args[-1]))
                out |= {(r["to"], "resolved", f"{via}: ref('{args[-1]}')") for r in m.relations.values()
                        if tgt_op and r["from"] == tgt_op and r["type"] == "writes"}
        return sorted(out)

    graph_ids: dict[str, str] = {}
    for (repo, path), es in by_file.items():
        op = None
        model = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if (repo, path) in model_files:
            op = model_ops[(repo, model)]
        for e in es:
            k, a = e["kind"], e.get("attrs") or {}
            if k in ("dbt_source", "dbt_source_py"):
                s = sources.get((repo, e["subject"].lower()))
                if op and s:
                    m.relation("reads", op, s[0], e["id"], s[1], f"dbt source(); {s[2]}")
                else:
                    m.mark(e["id"], "unresolved", f"source({e['subject']}) has no resolved source definition" if op else "source() outside a model")
            elif k in ("dbt_ref", "dbt_ref_py"):
                tgt_op = model_ops.get((repo, e["subject"]))
                if op and tgt_op:
                    outs = [r["to"] for r in m.relations.values() if r["from"] == tgt_op and r["type"] == "writes"]
                    for o in outs or [tgt_op]:
                        m.relation("reads", op, o, e["id"], "observed", f"dbt ref({e['subject']})")
                else:
                    m.mark(e["id"], "unresolved", f"ref({e['subject']}): no model with this name")
            elif k == "copy_into":
                fid = file_entity(e, "code_file")
                lop = f"op:load:{e['id']}"
                tgt, conf, method = target_entity(e["subject"], repo, e)
                m.entity(lop, "operation", f"load {e['subject'].split('.')[-1]}", e["id"], op_kind="load", mode=a.get("mode"),
                         options=a.get("options"), stage_paths=a.get("stage_paths"), metadata_columns=a.get("metadata_columns"),
                         transform=a.get("transform"), line=e["location"].rsplit(":", 1)[-1])
                m.relation("implements", fid, lop, e["id"], "observed", "COPY INTO in file")
                bound = [] if tgt else bound_targets(a.get("target_binding"), repo)
                if tgt:
                    m.relation("writes", lop, tgt, e["id"], conf, f"COPY INTO target; {method}")
                elif bound:
                    for btgt, bconf, bmethod in bound:
                        m.relation("writes", lop, btgt, e["id"], bconf, f"COPY INTO target {e['subject']}; {bmethod}")
                else:
                    m.mark(e["id"], "unresolved", f"load target {e['subject']}: {method}")
                for st in a.get("stages") or []:
                    sfq, sconf, smethod, _ = res.resolve(st, repo)
                    if sfq:
                        m.relation("reads", lop, objects[sfq], e["id"], sconf, f"COPY FROM stage; {smethod}")
                    else:
                        m.mark(e["id"], "unresolved", f"stage @{st}: {smethod}") if not tgt else None
                        m.entity(f"decl:@{st}", "declared_object", st, None, status="not_in_database", note=smethod)
                        m.relation("reads", lop, f"decl:@{st}", e["id"], "observed", f"COPY FROM stage; {smethod}")
            elif k == "ddl":
                ot = a.get("object_type", "")
                fid = file_entity(e, "dbt_model" if op else "code_file")
                if ot in ("role", "database role"):
                    rid = f"role:{norm_name(e['subject'])}"
                    m.entity(rid, "role", norm_name(e["subject"]), None, status=m.entities.get(rid, {}).get("status", "declared_only"))
                    m.relation("defines", fid, rid, e["id"], "observed", "CREATE ROLE")
                    continue
                if ot in ("schema", "database"):
                    rendered, _ = res.render(e["subject"], repo)
                    sid = f"schema:{rendered}" if ot == "schema" else f"db:{rendered}"
                    if sid in m.entities:
                        m.relation("defines", fid, sid, e["id"], "observed", f"CREATE {ot.upper()}")
                    else:
                        cands = [x for x in m.entities if x.startswith("schema:") and x.endswith("." + rendered.split(".")[-1])] if ot == "schema" else []
                        if len(cands) == 1:
                            m.relation("defines", fid, cands[0], e["id"], "inferred", f"CREATE SCHEMA; unique name match")
                        else:
                            m.mark(e["id"], "unresolved", f"CREATE {ot.upper()} {e['subject']}: {len(cands)} matching {ot}s in the model")
                    continue
                if "integration" in ot:
                    iid = f"int:{norm_name(e['subject'])}"
                    if iid in m.entities:
                        m.relation("defines", fid, iid, e["id"], "observed", f"CREATE {ot.upper()}")
                    else:
                        m.mark(e["id"], "excluded", f"integration {e['subject']} not in the model")
                    continue
                tgt, conf, method = target_entity(e["subject"], repo, e)
                if tgt:
                    m.relation("defines", fid, tgt, e["id"], conf, f"CREATE {ot.upper()}; {method}", mode=e["excerpt"][:60])
                    if op and ot == "table":       # a table that a pipeline model creates for its own use
                        m.relation("writes", op, tgt, e["id"], conf, f"CREATE TABLE in model code; {method}")
                else:
                    m.mark(e["id"], "unresolved", f"CREATE {ot.upper()} {e['subject']}: {method}")
            elif k in ("dml_write", "drop"):
                fid = file_entity(e, "dbt_model" if op else "code_file")
                tgt, conf, method = target_entity(e["subject"], repo, e)
                if tgt:
                    m.relation("writes" if k == "dml_write" else "drops", op or fid, tgt, e["id"], conf, f"{a.get('verb', 'drop')}; {method}")
                else:
                    m.mark(e["id"], "unresolved", f"{k} {e['subject']}: {method}")
            elif k in ("reads", "table_read"):
                src = op
                if not src:
                    src = file_entity(e, "code_file")
                fq, conf, method, rendered = res.resolve(e["subject"], repo)
                if fq:
                    m.relation("reads", src, objects[fq], e["id"], conf, f"read in code; {method}")
                elif "{" in rendered:
                    m.mark(e["id"], "unresolved", f"read {e['subject']}: {method}")
                else:
                    m.mark(e["id"], "unresolved", f"read {e['subject']}: {method}")
            elif k == "stage_ref":
                covered = any(x["kind"] == "copy_into" and e["subject"] in ((x.get("attrs") or {}).get("stages") or []) for x in es)
                if covered:
                    m.mark(e["id"], "context", "the COPY INTO in the same file uses this stage")
                    continue
                sfq, sconf, smethod, _ = res.resolve(e["subject"], repo)
                if sfq:
                    fid = file_entity(e, "dbt_model" if op else "code_file")
                    m.relation("references", op or fid, objects[sfq], e["id"], sconf, f"stage reference; {smethod}")
                else:
                    m.mark(e["id"], "unresolved", f"stage @{e['subject']}: {smethod}")
            elif k in ("graph_write", "graph_driver") or (k == "py_import" and e["subject"] == "neo4j"):
                gid = f"ext:graph:{repo}"
                if gid not in graph_ids:
                    graph_ids[gid] = gid
                    m.entity(gid, "external_system", "Graph database", None, system_kind="graph database", configured_in=repo)
                is_app = a.get("file_kind") == "streamlit_app"
                if k == "graph_write" and not op and not is_app:
                    # A script that writes the graph (a loader run on its own) is a load of the graph: one operation per file.
                    fid = file_entity(e, "code_file")
                    gop = f"op:graph_load:{repo}:{path}"
                    if gop not in m.entities:
                        m.entity(gop, "operation", f"load graph ({path.rsplit('/', 1)[-1]})", e["id"], op_kind="graph_load",
                                 language="python" if path.endswith(".py") else None)
                        m.relation("implements", fid, gop, e["id"], "observed", "graph statements in a script")
                    rid = m.relation("writes", gop, gid, e["id"], "observed", f"graph statement {e['subject']}")
                    if "DETACH" in e["subject"].upper():
                        m.relations[rid]["attrs"]["full_reload"] = True
                elif k == "graph_write" and op:
                    rid = m.relation("writes", op, gid, e["id"], "observed", f"graph statement {e['subject']}")
                    if "DETACH" in e["subject"].upper() or e["subject"].upper().startswith("CREATE ("):
                        m.relations[rid]["attrs"]["full_reload"] = m.relations[rid]["attrs"].get("full_reload") or "DETACH" in e["subject"].upper()
                elif is_app:
                    fid = file_entity(e, "application")
                    m.relation("reads", fid, gid, e["id"], "observed", "application uses the graph driver")
                elif op:
                    m.relation("uses", op, gid, e["id"], "observed", "graph driver in model")
                else:
                    fid = file_entity(e, "code_file")
                    m.relation("uses", fid, gid, e["id"], "observed", "graph driver in code")
            elif k in ("conflict_marker", "select_star", "dbt_materialized", "dbt_macro_def", "dbt_hook"):
                if op or k != "dbt_macro_def":
                    tgt_ = op or file_entity(e, "code_file")
                    m.entities[tgt_]["attrs"].setdefault("signals", Counter())[k] += 1
                m.mark(e["id"], "context", f"{k} signal kept as an attribute for checks")
            elif k == "py_import":
                m.mark(e["id"], "context", "library import")

    # --- configuration references ------------------------------------------------------
    for e in rel:
        if e["kind"] != "config_ref":
            continue
        a, repo = e["attrs"], repo_of(e)
        owner = projects.get(repo) or f"repo:{repo}"
        rt = a.get("ref_type")
        name = e["subject"].upper()
        if rt in ("uri", "url"):
            gid = f"ext:graph:{repo}"
            if gid in m.entities and re.search(r"(?i)neo4j|bolt", e["subject"]):
                m.entities[gid]["attrs"].setdefault("endpoints", {})[a.get("key")] = e["subject"]
                m.used(e["id"], gid)
            else:
                m.mark(e["id"], "context", "endpoint in configuration")
            continue
        if rt == "integration":
            tid = f"int:{name}"
        elif rt == "function":
            fq, conf, method, _ = res.resolve(e["subject"], repo)
            tid = objects.get(fq) if fq else None
        elif rt == "role":
            tid = f"role:{name}"
        else:
            m.mark(e["id"], "context", f"{rt} named in configuration")
            continue
        if tid and tid in m.entities:
            m.relation("configures", owner, tid, e["id"], "observed", f"configuration key {a.get('key')}", key=a.get("key"))
            gid = f"ext:graph:{repo}"
            if gid in m.entities and re.search(r"(?i)neo4j", a.get("key", "")):
                m.relation("reached_via", gid, tid, e["id"], "resolved", f"configuration key {a.get('key')}")
        else:
            m.entity(f"cfg:{name}", rt or "configured_object", e["subject"], None, status="named_only", note="named in configuration, not found in the database")
            m.relation("configures", owner, f"cfg:{name}", e["id"], "observed", f"configuration key {a.get('key')}")

    # --- objects outside the scoped repositories (reverse lookup) ------------------------
    for e in rel:
        a = e.get("attrs") or {}
        if e["kind"] in ("external_reference", "consumer_reference"):
            tid = objects.get(e["subject"].upper())
            if not tid:
                m.mark(e["id"], "unresolved", "lookup object not in the model")
                continue
            if a.get("usage") == "comment" and not a.get("defines"):
                m.mark(e["id"], "context", "named only in comments in a repository outside the scope")
                continue
            fid = file_entity(e, "code_file")
            # a bare name can be another object with the same name: the relation is inferred
            conf = "inferred" if a.get("match") == "name" else "observed"
            how = {"qualified-3": "full name", "qualified-2": "schema and name", "name": "name only"}.get(a.get("match"), "name")
            if a.get("defines"):
                m.relation("defines", fid, tid, e["id"], conf, f"CREATE in a repository outside the scope ({how})")
            elif a.get("usage") == "grant":
                # a grant gives access; it does not read the data, so it does not extend the lineage
                m.relation("references", fid, tid, e["id"], conf, f"GRANT or REVOKE only, in a repository outside the scope ({how})")
            else:
                m.relation("reads", fid, tid, e["id"], conf, f"named in a repository outside the scope ({how})")
        elif e["kind"] == "db_reader":
            tid = objects.get(e["subject"].upper())
            if not tid:
                m.mark(e["id"], "unresolved", "read object not in the model")
                continue
            cid = f"client:{a.get('role')}:{a.get('client')}"
            c = m.entity(cid, "database_client", f"{a.get('client')} as {a.get('role')}", e["id"], role=a.get("role"), client=a.get("client"))
            c["attrs"].setdefault("warehouses", [])
            if a.get("warehouse") and a["warehouse"] not in c["attrs"]["warehouses"]:
                c["attrs"]["warehouses"].append(a["warehouse"])
            c["attrs"]["queries"] = c["attrs"].get("queries", 0) + int(a.get("queries") or 0)
            c["attrs"]["last_read"] = max(str(c["attrs"].get("last_read") or ""), str(a.get("last_read") or ""))
            m.relation("reads", cid, tid, e["id"], "observed", f"access history, {a.get('days')} days",
                       queries=a.get("queries"), users=a.get("users"), last_read=a.get("last_read"))
        elif e["kind"] == "consumer_search":
            m.mark(e["id"], "context", "what the consumer search covered")
        elif e["kind"] in ("no_reference_found", "lookup_worktrees_skipped", "lookup_skipped"):
            m.mark(e["id"], "context", "reverse lookup result")
        elif e["kind"] == "db_writer_not_found":
            m.mark(e["id"], "context", "query history searched, no writer found")
        elif e["kind"] == "db_writer":
            # a write found in the query history: an operation that no scanned code implements
            tid = objects.get(e["subject"].upper())
            if not tid:
                m.mark(e["id"], "unresolved", "written object not in the model")
                continue
            role = a.get("role") or "unknown role"
            op = f"op:dbwrite:{e['subject'].upper()}:{role}"
            if op not in m.entities:
                m.entity(op, "operation", f"write {e['subject'].split('.')[-1]} ({role})", e["id"], op_kind="database_write",
                         implemented_in_code=False, role=role, method=a.get("method"), query_types=[], queries=0, users=a.get("users"),
                         first_write=a.get("first_write"), last_write=a.get("last_write"), warehouse=a.get("warehouse"))
            o = m.entities[op]["attrs"]
            o["query_types"] = sorted(set(o.get("query_types", [])) | {a.get("query_type")})
            o["queries"] = o.get("queries", 0) + int(a.get("queries") or 0)
            o["first_write"] = min(o["first_write"], a.get("first_write"))
            o["last_write"] = max(o["last_write"], a.get("last_write"))
            conf = "observed" if a.get("method") == "access_history" else "inferred"
            m.relation("writes", op, tid, e["id"], conf, f"query history: {a.get('method')}")
            if f"role:{role}" in m.entities:
                m.relation("uses", op, f"role:{role}", e["id"], "observed", "role of the write statements")

    # A file that creates a procedure or view and names other objects: the created object
    # probably reads them. Inferred, because the evidence is the file, not the object body.
    for fid, f in list(m.entities.items()):
        if f["type"] != "code_file":
            continue
        made = [r for r in m.relations.values() if r["from"] == fid and r["type"] == "defines"
                and m.entities[r["to"]]["type"] in ("procedure", "view", "function")]
        named = [r for r in m.relations.values() if r["from"] == fid and r["type"] == "reads"]
        for d in made:
            for n in named:
                if n["to"] != d["to"]:
                    m.relation("reads", d["to"], n["to"], n["evidence"][0], "inferred",
                               f"the file that creates {m.entities[d['to']]['name']} names this object")

    # --- infrastructure and CI -------------------------------------------------------------
    for e in rel:
        a = e.get("attrs") or {}
        if e["kind"] == "tf_resource":
            repo, path = file_of(e)
            tid = f"tf:{repo}:{e['subject']}"
            m.entity(tid, "infrastructure_resource", e["subject"], e["id"], resource_type=a.get("type"), repo=repo, path=path)
            if f"repo:{repo}" in m.entities:
                m.relation("contains", f"repo:{repo}", tid, e["id"], "observed", "Terraform resource")
        elif e["kind"] == "ci_workflow":
            repo, path = file_of(e)
            wid = f"wf:{repo}:{path}"
            m.entity(wid, "workflow", e["subject"], e["id"], tools=a.get("tools"), triggers=a.get("triggers"), repo=repo, path=path)
            if f"repo:{repo}" in m.entities:
                m.relation("contains", f"repo:{repo}", wid, e["id"], "observed", "CI workflow")
    # Follow database metadata back into code: the IAM role that a storage integration trusts.
    # All IAM role resources are checked, not only those that matched a seed keyword.
    iam = [e for e in evidence if e["kind"] == "tf_resource" and (e.get("attrs") or {}).get("type") == "aws_iam_role"]
    for ent in list(m.entities.values()):
        arn = str(ent["attrs"].get("storage_aws_role_arn") or "")
        role = arn.rsplit("/", 1)[-1] if "role/" in arn else ""
        for src in iam if role else []:
            mm = re.search(r'name\s*=\s*"([^"$]+)', src.get("excerpt", ""))
            stem = (mm.group(1) if mm else "").rstrip("_")
            if stem and role.startswith(stem):
                repo, path = file_of(src)
                tid = f"tf:{repo}:{src['subject']}"
                m.entity(tid, "infrastructure_resource", src["subject"], src["id"], resource_type="aws_iam_role", repo=repo, path=path,
                         found_by="the role ARN of a storage integration")
                m.relation("trusts", tid, ent["id"], src["id"], "inferred",
                           f"IAM role name {stem}* matches the integration role {role}",
                           note="whether this Terraform workspace deploys the role is not established")
                # The actions of the policies that the same repository attaches to the role, as the code gives them.
                pols = role_policies(src, evidence)
                if pols:
                    for p in pols:
                        m.entity(tid, "infrastructure_resource", src["subject"], p["id"])
                    m.entities[tid]["attrs"]["policies"] = [{"policy": p["subject"], "path": file_of(p)[1], "actions": p["attrs"]["actions"]}
                                                            for p in pols]

    # --- object storage writes: code that writes files, and the Terraform that runs it -----------
    # The code can name the bucket through an environment variable. Terraform in the same
    # repository sets that variable on a Lambda function, and a schedule can run the function.
    s3_writes(m, rel, evidence, file_entity)
    _landing_reads(m, evidence)

    # Infrastructure and deployment targets belong to the repository that declares them.
    for ent in list(m.entities.values()):
        repo = ent["attrs"].get("repo")
        if ent["type"] in ("infrastructure_resource", "deployment_target") and repo and f"repo:{repo}" in m.entities \
                and ent["evidence"] and not any(r["type"] == "contains" and r["to"] == ent["id"] for r in m.relations.values()):
            m.relation("contains", f"repo:{repo}", ent["id"], ent["evidence"][0], "observed", f"{ent['type']} declared in the repository")

    # --- layer labels, with their basis ------------------------------------------------------
    rels = list(m.relations.values())
    writers = defaultdict(set)
    for r in rels:
        if r["type"] == "writes":
            writers[r["to"]].add(m.entities[r["from"]]["attrs"].get("op_kind"))
    for ent in m.entities.values():
        t, i = ent["type"], ent["id"]
        layer, basis = None, None
        if t == "external_location":
            layer, basis = "landing", "location of a stage"
        elif t == "external_system":
            layer, basis = "serve", "external system written by an operation"
        elif ent["attrs"].get("outside_scope") and t == "code_file":
            layer, basis = "consume", "code outside the scope that reads pipeline objects"
        elif t == "database_client":
            layer, basis = "consume", "a role and client that read pipeline objects in the database"
        elif t in ("stage", "file_format", "integration"):
            layer, basis = "ingestion", f"{t}"
        elif "load" in writers[i]:
            layer, basis = "raw", "written by a load operation"
        elif any(r["type"] == "declares_source" and r["to"] == i for r in rels):
            layer, basis = "raw", "declared as a dbt source"
        elif "dbt_build" in writers[i]:
            layer, basis = "transform", "written by a dbt build"
        elif t == "view" and "view_definition" in writers[i]:
            layer, basis = "serve", "view outside the dbt project"
        elif t == "procedure":
            layer, basis = "consume", "procedure"
        elif t == "external_system":
            layer, basis = "serve", "external system written by an operation"
        if layer:
            ent["layer"] = {"value": layer, "basis": basis}
    schema_layers = defaultdict(set)
    for ent in m.entities.values():
        if ent["type"] in DATA_TYPES and ent.get("layer"):
            schema_layers[(ent["attrs"].get("database"), ent["attrs"].get("schema"))].add(ent["layer"]["value"])
    for ent in m.entities.values():
        if ent["type"] in DATA_TYPES and not ent.get("layer"):
            s = schema_layers.get((ent["attrs"].get("database"), ent["attrs"].get("schema")), set())
            if len(s) == 1:
                ent["layer"] = {"value": next(iter(s)), "basis": "other objects in the same schema"}

    # --- pipeline membership (lineage from the seed) -------------------------------------------
    # Only data flow extends the lineage. Integrations, roles, configuration and definitions
    # attach to a member, but do not extend it: a shared integration must not pull in
    # every stage that uses it.
    flow = {"reads", "writes", "implements", "declares_source", "depends_on", "points_to"}
    attach = {"uses", "defines", "configures", "reached_via", "trusts", "references"}
    adj, att = defaultdict(set), defaultdict(set)
    for r in rels:
        if r["type"] in flow:
            adj[r["from"]].add(r["to"])
            adj[r["to"]].add(r["from"])
        elif r["type"] in attach:
            att[r["from"]].add(r["to"])
            att[r["to"]].add(r["from"])
    # A write found only in the query history does not start a lineage: it joins one only through data flow.
    seeds = [i for i, e in m.entities.items() if e["type"] == "operation" and e["attrs"].get("op_kind") != "database_write"]
    member, stack = set(), list(seeds)
    while stack:
        n = stack.pop()
        if n in member:
            continue
        member.add(n)
        stack.extend(adj[n] - member)
    member |= {x for n in list(member) for x in att[n]}
    for i, e in m.entities.items():
        e["in_pipeline"] = i in member

    # --- coverage ---------------------------------------------------------------------------------
    for e in evidence:
        if not e.get("relevant"):
            continue
        if e["id"] not in m.cov:
            if e["kind"] in ("searched_none", "db_load_history_none", "db_query_error", "db_source", "secret_file", "dbt_model_def",
                             "repo_branch_missing", "repo_git_failed", "db_context", "snowflake_project", "parse_error", "tf_data", "tf_module"):
                m.mark(e["id"], "context", f"{e['kind']}: kept for checks and claims")
            elif e["kind"] in ("grant",):
                m.mark(e["id"], "context", "grant statement in code: kept for the grants-in-code check; the database grants are the source for access")
            elif e["kind"].startswith("profile_"):
                m.mark(e["id"], "context", "data profile: kept for checks; the model does not use it yet")
    cov_rows = []
    for e in evidence:
        if not e.get("relevant"):
            continue
        c = m.cov.get(e["id"], {"status": "unaccounted", "reason": "no handler for this evidence kind"})
        cov_rows.append({"evidence": e["id"], "kind": e["kind"], "subject": e["subject"], "location": e["location"], **c})
    irrelevant = Counter(e["kind"] for e in evidence if not e.get("relevant"))
    summary = Counter(r["status"] for r in cov_rows)
    coverage = {
        "summary": {"relevant": len(cov_rows), **{s: summary.get(s, 0) for s in ("used", "context", "unresolved", "excluded", "unaccounted")},
                    "not_relevant": sum(irrelevant.values())},
        "by_kind": {k: dict(Counter(r["status"] for r in cov_rows if r["kind"] == k)) for k in sorted({r["kind"] for r in cov_rows})},
        "not_relevant_by_kind": dict(irrelevant),
        "rows": cov_rows,
    }
    for ent in m.entities.values():
        if isinstance(ent["attrs"].get("signals"), Counter):
            ent["attrs"]["signals"] = dict(ent["attrs"]["signals"])
    model = {
        "system": system,
        "context": getattr(m, "context", {}),
        "dbt_context": {k: {kk: vv for kk, vv in v.items()} for k, v in ctx.items()},
        "entities": list(m.entities.values()),
        "relations": list(m.relations.values()),
        "counts": {"entities": len(m.entities), "relations": len(m.relations),
                   "entities_by_type": dict(Counter(e["type"] for e in m.entities.values())),
                   "relations_by_type": dict(Counter(r["type"] for r in m.relations.values())),
                   "relations_by_confidence": dict(Counter(r["confidence"] for r in m.relations.values())),
                   "in_pipeline": sum(1 for e in m.entities.values() if e["in_pipeline"])},
    }
    return model, coverage


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    rn = Run(ws)
    model, coverage = build(read_evidence(ws), ws.system, rn.read("repo_inventory.json"))
    rn.write("model.json", model)
    rn.write("coverage.json", coverage)
    c = model["counts"]
    print(f"model: {c['entities']} entities, {c['relations']} relations; {c['in_pipeline']} entities in the pipeline lineage")
    print(f"  relations by confidence: {c['relations_by_confidence']}")
    print(f"coverage: {coverage['summary']}")
    return 1 if coverage["summary"]["unaccounted"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
