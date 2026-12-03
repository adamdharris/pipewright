"""The Snowflake role that a run may use.

A run never uses an admin role, as its role or as a secondary role. When SCOPE.yml names the
assessment role of a connection, the session must have that role. pipewright/session.open() calls
check_session() before any other statement, so each script that reads the database stops early.
A pipeline role with write grants is not refused here: preflight reports it, and ASSESS is then
not ready.
"""
from __future__ import annotations

import json

ADMIN_ROLES = frozenset({"ACCOUNTADMIN", "SYSADMIN", "SECURITYADMIN", "USERADMIN", "ORGADMIN"})
WRITE_PRIVILEGES = ("OWNERSHIP", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "ALL", "MODIFY", "CREATE")
DESIGN = "the README"
CONTEXT_SQL = ("select current_account() as account, current_region() as region, current_role() as role, "
               "current_version() as version")     # the context of a session: the first statement that it sends


class RoleRefused(SystemExit):
    """The session role is not allowed. The run stops before it reads anything."""


def parse_secondary(value) -> list[str] | None:
    """CURRENT_SECONDARY_ROLES() gives JSON, for example {"roles": "A,B", "value": "ALL"}. None when it cannot be read."""
    if value in (None, ""):
        return []
    try:
        d = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    return [r.strip().strip('"').upper() for r in str(d.get("roles") or "").split(",") if r.strip()]


def refusal(role: str, secondary: list[str] | None, named: str | None) -> str | None:
    """Why the session may not run, or None."""
    r = (role or "").strip().upper()
    if not r:
        return "the session has no role"
    if r in ADMIN_ROLES:
        return f"the role {r} is an admin role"
    admin = sorted(set(secondary or []) & ADMIN_ROLES)
    if admin:
        return f"the secondary roles include the admin role {', '.join(admin)}"
    if named and r != named.strip().upper():
        return f"the role is {r}, but SCOPE.yml names {named.strip().upper()}"
    return None


def check_session(adapter, cfg: dict) -> dict:
    """Read the session role and the secondary roles. Stop when refusal() gives a reason."""
    conn = cfg.get("connection")
    rows, err = adapter.query(CONTEXT_SQL)
    if err or not rows:
        raise RoleRefused(f"connection {conn}: the session role cannot be read ({err or 'no result'}). The run stops.")
    role = str(rows[0].get("role") or "").upper()
    srows, serr = adapter.query("select current_secondary_roles() as secondary")
    secondary = None if serr or not srows else parse_secondary(srows[0].get("secondary"))
    why = refusal(role, secondary, cfg.get("role"))
    if why:
        raise RoleRefused(f"connection {conn}: {why}. The run stops. Use the assessment role: see {DESIGN}.")
    notes = []
    if not cfg.get("role"):
        notes.append(f"SCOPE.yml names no assessment role for connection {conn}. The session role is {role}.")
    if secondary is None:
        notes.append(f"the secondary roles of connection {conn} cannot be read")
    elif secondary:
        notes.append(f"connection {conn} has secondary roles: {', '.join(secondary)}. The session can do more than {role}.")
    for n in notes:
        print(f"warning: {n}")
    return {"role": role, "secondary": secondary, "notes": notes, "context": rows[0]}


def write_grants(rows: list[dict]) -> tuple[list[dict], list[str]]:
    """From SHOW GRANTS TO ROLE: the write or ownership grants, and the roles that the role inherits."""
    writes = [r for r in rows if str(r.get("privilege") or "").upper().startswith(WRITE_PRIVILEGES)]
    inherited = sorted({str(r.get("name") or "").upper() for r in rows if str(r.get("granted_on") or "").upper() == "ROLE"})
    return writes, inherited
