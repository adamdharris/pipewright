"""The database session of a run: one connection of SCOPE.yml, role checked, read only, logged (see GLOSSARY.md).

open() picks the client, checks the session role before it sends anything else (pipewright/roles.py), and
keeps the session for the rest of the process. Each statement goes through a guard: query() for metadata
(pipewright/readonly.py) and profile() for the data profile (pipewright/profileguard.py). A failed statement gives
(rows, error), so that the caller can record it as a fact. A refused statement raises.

An adapter only sends a statement that the session guarded, and gives back the rows, the error and the
query ID. The adapters: SnowflakeConnector (one connector session), SnowflakeCLI (the `snow` CLI) and
Offline (a saved inventory, for tests and for systems with no live access). Tests can give their own.
"""
from __future__ import annotations

import atexit
import datetime as dt
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

from . import profileguard, readonly
from .roles import CONTEXT_SQL, check_session

CLI_TIMEOUT = 300   # seconds for one statement through the CLI, when open() gives no timeout


class ConnectError(SystemExit):
    """The session cannot be opened. The run stops before it reads anything."""


def clients() -> list[str]:
    """The Snowflake clients that this computer has: "connector" (snowflake-connector-python) and "cli" (snow)."""
    out = []
    try:
        if importlib.util.find_spec("snowflake.connector"):
            out.append("connector")
    except ModuleNotFoundError:
        pass
    if shutil.which("snow"):
        out.append("cli")
    return out


# ---------------------------------------------------------------- the adapters


class SnowflakeCLI:
    """The `snow` CLI and a named connection. One process for each statement."""

    engine = "snowflake"

    def __init__(self, connection: str, timeout: int | None = None):
        self.connection, self.timeout = connection, timeout or CLI_TIMEOUT

    def send(self, stmt: str) -> tuple[list[dict], str | None, str | None]:
        try:
            p = subprocess.run(["snow", "sql", "-c", self.connection, "--format", "json", "-q", stmt],
                               capture_output=True, text=True, timeout=self.timeout, encoding="utf-8", errors="replace")
        except Exception as e:
            return [], str(e), None
        return parse_cli(p.returncode, p.stdout, p.stderr)

    def close(self) -> None:
        pass


def parse_cli(code: int, out: str, err: str) -> tuple[list[dict], str | None, None]:
    """The rows of `snow sql --format json`, with lower-case keys, or the error line of its output."""
    start = min([i for i in (out.find("["), out.find("{")) if i >= 0], default=-1)
    if code != 0 or start < 0:
        lines = (err or out).strip().splitlines()
        msg = next((l for l in lines if "error" in l.lower() or "denied" in l.lower() or "not exist" in l.lower()), lines[-1] if lines else "no output")
        return [], msg[:300], None
    try:
        data = json.loads(out[start:])
    except json.JSONDecodeError as e:
        return [], f"json: {e}", None
    if isinstance(data, dict):
        data = [data]
    return [{str(k).lower(): v for k, v in r.items()} for r in data], None, None


class SnowflakeConnector:
    """One connector session and a named connection. Faster than the CLI."""

    engine = "snowflake"

    def __init__(self, connection: str, timeout: int | None = None):
        import snowflake.connector as sc  # imported here: optional dependency
        self._sc, self.timeout = sc, timeout
        self._conn = sc.connect(connection_name=connection)

    def send(self, stmt: str):
        try:
            cur = self._conn.cursor(self._sc.DictCursor)
            cur.execute(stmt, timeout=self.timeout)
            rows = [{str(k).lower(): _plain(v) for k, v in r.items()} for r in cur.fetchall()]
        except Exception as e:
            return [], " ".join(str(e).split())[:300], None
        return rows, None, getattr(cur, "sfqid", None)

    def close(self) -> None:
        self._conn.close()


def _plain(v):
    """Make a connector value JSON-safe, in the same form the CLI returns."""
    import decimal
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (bytes, bytearray)):
        return v.hex()
    return v


class Offline:
    """Replays a saved inventory: {"<statement in lower case, one space between words>": [rows, error]}."""

    engine = "offline"

    def __init__(self, data: dict):
        self.data = data

    def send(self, stmt: str):
        rows, err = self.data.get(" ".join(stmt.split()).lower(), ([], "not in offline inventory"))
        return rows, err, None

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- the session


class Session:
    """A database session. open() makes it; its facts (context, role, secondary, notes) do not change."""

    def __init__(self, connection: str | None, adapter, log: Path | None):
        self.connection, self._a, self.log = connection, adapter, log
        self.engine = adapter.engine
        self.context: dict | None = None      # account, region, role and version, read by the role check
        self.role: str | None = None
        self.secondary: list[str] | None = None
        self.notes: list[str] = []
        self.checked = False                  # the role check ran; an offline session is not checked
        self._key = None

    def query(self, sql: str) -> tuple[list[dict], str | None]:
        """A metadata statement. Raises readonly.NotReadOnly before it sends anything else."""
        return self._send(readonly.check(sql))

    def profile(self, stmt) -> tuple[list[dict], str | None]:
        """A statement of the data profile. Raises profileguard.NotAllowed unless profileguard made it."""
        return self._send(profileguard.verify(stmt))

    def _send(self, stmt: str):
        rows, err, query_id = self._a.send(stmt)
        if self.log:
            rec = {"at": dt.datetime.now().isoformat(timespec="seconds"), "connection": self.connection,
                   "sql": " ".join(stmt.split()), "rows": None if err else len(rows), "error": err}
            if query_id:
                rec["query_id"] = query_id
            with self.log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        return rows, err

    def close(self) -> None:
        if _open.get(self._key) is self:
            del _open[self._key]
        self._a.close()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


_open: dict[tuple, Session] = {}    # the live sessions of this process, by connection, client, role, log and timeout


def open(cfg: dict, log: Path | None, *, timeout: int | None = None, offline: dict | None = None, adapter=None) -> Session:
    """The session of one database connection of SCOPE.yml (cfg: connection, client, role).

    log is the file of the statements. timeout is the limit for one statement, in seconds. offline replays a
    saved inventory: it sends nothing, so it logs nothing, and its role is not checked. Its context is the
    answer of the inventory to roles.CONTEXT_SQL, or None. adapter replaces the
    client, for tests. A live session is kept: the same cfg, log and timeout give the same session.
    Raises ConnectError when no client can connect, and roles.RoleRefused when the role is not allowed.
    """
    if offline is not None:
        s = Session(cfg.get("connection", "offline"), Offline(offline), None)
        s.notes.append("offline: the session role is not checked")
        rows, err, _ = s._a.send(CONTEXT_SQL)
        s.context = rows[0] if rows and not err else None
        return s
    key = (cfg.get("connection"), cfg.get("client", "connector"), cfg.get("role"), str(log), timeout)
    given = adapter is not None
    if not given and key in _open:
        return _open[key]
    notes = []
    if not given:
        adapter, notes = _client(cfg, timeout)
    s = Session(cfg.get("connection"), adapter, log)
    try:
        facts = check_session(s, cfg)
    except SystemExit:
        adapter.close()
        raise
    s.context, s.role, s.secondary, s.notes, s.checked = facts["context"], facts["role"], facts["secondary"], notes + facts["notes"], True
    if given:
        return s                          # a test adapter: not kept
    s._key = key
    _open[key] = s
    return s


def client_for(cfg: dict, have: list[str] | None = None) -> tuple[str | None, str | None]:
    """The client that a session of cfg uses on this computer ("connector" or "cli"), and a note.

    With no client, the note says why. The CLI is used only when SCOPE.yml asks for it, or when the
    connector is not installed. preflight asks this too, so that its check and open() agree.
    """
    conn, want = cfg.get("connection"), cfg.get("client", "connector")
    if cfg.get("engine", "snowflake") != "snowflake":
        return None, f"connection {conn}: no adapter for engine {cfg.get('engine')}"
    have = clients() if have is None else have
    if want == "connector" and "connector" in have:
        return "connector", None
    if "cli" in have:
        return "cli", (f"connection {conn}: snowflake-connector-python is not installed, so the session uses the snow CLI"
                       if want == "connector" else None)
    return None, f"connection {conn}: no Snowflake client. Install snowflake-connector-python, or the snow CLI."


def _client(cfg: dict, timeout: int | None):
    """The adapter of client_for(cfg), and its notes."""
    conn = cfg.get("connection")
    client, note = client_for(cfg)
    if client is None:
        raise ConnectError(note)
    if client == "connector":
        try:
            return SnowflakeConnector(conn, timeout), []
        except Exception as e:
            raise ConnectError(f"connection {conn}: the connector cannot connect ({' '.join(str(e).split())[:200]}). The run stops.")
    if note:
        print(f"warning: {note}")
    return SnowflakeCLI(conn, timeout), [note] if note else []


@atexit.register
def close_all() -> None:
    """Close the live sessions of this process."""
    for s in list(_open.values()):
        s.close()
