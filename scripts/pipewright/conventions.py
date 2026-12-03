"""The conventions of the target repositories, from conventions.yml and the content packs (packs.py).

The ticket key of a plan (whether one is required, its pattern, what messages call it), the run branch, and the
folder names that mark infrastructure code. A pack's "ticket:" changes only the keys that it names.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import packs

FILE = "conventions.yml"


@dataclass(frozen=True)
class Conventions:
    ticket_required: bool
    ticket_re: re.Pattern
    ticket_label: str
    ticket_example: str
    run_branch_template: str
    infra_re: re.Pattern

    def valid_ticket(self, t) -> bool:
        return bool(t) and bool(self.ticket_re.fullmatch(str(t)))

    def run_branch(self, ticket: str | None, system: str) -> str | None:
        """The branch of a run in the target repositories, or None when the plan has no ticket."""
        return self.run_branch_template.format(ticket=ticket, system=system) if ticket else None


def load(scope: dict | None = None, root: Path | None = None) -> Conventions:
    merged = packs.load(FILE, scope, root)
    ticket: dict = {}
    for f in packs.files(FILE, scope, root):              # key by key, so a pack can set only "required"
        ticket.update((yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("ticket") or {})
    folders = "|".join(merged.get("infra_folders") or [])
    return Conventions(
        ticket_required=bool(ticket.get("required")),
        ticket_re=re.compile(ticket.get("pattern") or r"[A-Z][A-Z0-9]+-\d+"),
        ticket_label=ticket.get("label") or "ticket key",
        ticket_example=str(ticket.get("example") or "ABC-123"),
        run_branch_template=merged.get("run_branch") or "{ticket}-{system}-modernisation-run",
        infra_re=re.compile(rf"(?i)(^|/)({folders})(/|$)") if folders else re.compile(r"(?!)"),
    )
