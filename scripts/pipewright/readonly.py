"""Read-only guard for database discovery.

Every statement that discovery sends goes through check(). The guard allows
metadata reads only. It refuses a statement before it reaches the database.
"""
from __future__ import annotations

import re

# LIST @stage reads file names and sizes in a stage. It reads no file content.
ALLOWED_START = re.compile(r"(?is)^\s*(show|describe|desc|select|with|list\s+@|ls\s+@)")
FORBIDDEN = re.compile(
    r"(?is)\b(insert|update|delete|merge|create|alter|drop|truncate|grant|revoke|copy|put|get|remove|call|execute|"
    r"use\s+role|undrop|comment\s+on|set|unset|begin|commit|rollback)\b"
)
SELECT_SOURCES = re.compile(r"(?is)\b(information_schema|snowflake\.account_usage|current_\w+\(\)|get_ddl\(|table\(\s*information_schema)")


class NotReadOnly(ValueError):
    pass


def check(sql: str) -> str:
    s = sql.strip().rstrip(";").strip()
    if ";" in s:
        raise NotReadOnly("one statement only")
    if not ALLOWED_START.match(s):
        raise NotReadOnly("statement must start with SHOW, DESCRIBE or SELECT")
    head = s.split(None, 1)[0].lower()
    if head in ("select", "with"):
        if FORBIDDEN.search(re.sub(r"'[^']*'", "''", s)):
            raise NotReadOnly("SELECT contains a write or session keyword")
        if not SELECT_SOURCES.search(s):
            raise NotReadOnly("SELECT may read only metadata (INFORMATION_SCHEMA, ACCOUNT_USAGE, GET_DDL, CURRENT_*)")
    return s
