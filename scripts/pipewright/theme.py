"""The theme tokens of the report and the pipeline map: one set, with a light and a dark value.

Both pages put css() first in their style sheet and use only these names for colour.
"auto" follows the system setting. The Theme button sets data-theme="light" or "dark" on
the root element, and the page keeps the choice in localStorage ("pipewright-theme"), so the
report and the map show the same theme.

The node colours of the map are not tokens: they stay the same in both themes.
"""
from __future__ import annotations

# name: (light, dark)
TOKENS = {
    # surfaces
    "bg": ("#f4f5f7", "#111519"),            # the page and the map canvas
    "surface": ("#ffffff", "#171c21"),       # panels and cards
    "raised": ("#eef0f3", "#1d2329"),        # cards on a panel, inputs, buttons
    "line": ("#d3d8e0", "#303840"),          # borders
    "bar": ("#e8ebf0", "#0d1114"),           # the tab bar
    "hover": ("#e8ebf0", "#242b33"),
    "code": ("#eceff4", "#1d2329"),
    "paper": ("#ffffff", "#ffffff"),         # behind Mermaid diagrams, which draw for a light page
    # text
    "heading": ("#11161d", "#f1f3f4"),
    "text": ("#1a1f27", "#cdd3d8"),
    "muted": ("#4a5565", "#8f9aa3"),
    "link": ("#0a57b8", "#69aee7"),
    "focus": ("#0a57b8", "#8cc2f0"),
    "accent": ("#a94f32", "#d98a6c"),        # map titles and column headings
    "hit": ("#ffe58a", "#7a5c00"),           # search matches
    "hit-text": ("#1a1f27", "#ffffff"),
    # the selected item: blue in both themes
    "sel-bg": ("#e1ebfa", "#1b3150"),
    "sel": ("#123f86", "#b9d3ff"),
    # status: a background and a text colour
    "ok-bg": ("#dff2e5", "#15301f"), "ok": ("#0f5132", "#a7e8bd"),
    "bad-bg": ("#fbe1e1", "#3a1a1c"), "bad": ("#861a1a", "#ffc4c4"),
    "warn-bg": ("#fcecc0", "#332b17"), "warn": ("#654200", "#f1ce72"), "warn-line": ("#e6c66a", "#725b22"),
    "info-bg": ("#e1ebfa", "#172a44"), "info": ("#123f86", "#b9d3ff"),
    "flat-bg": ("#e8ebf0", "#242b33"), "flat": ("#2f3a4a", "#d5dbe4"),
    # the map
    "scroll": ("#00000033", "#ffffff33"),
    "hint": ("#ffffffd9", "#171c21d9"),
    "node-sel": ("#1a1f27", "#ffffff"),
    "miss": ("#c62828", "#ff9a9a"),
    "grp-fill": ("#0000000a", "#ffffff06"),
    "grp-line": ("#0000001f", "#ffffff1a"),
    "grp-text": ("#4a5565", "#8f9aa3"),
    # relations on the map
    "e-reads": ("#1f6fc5", "#5ba0e0"), "e-writes": ("#b5583a", "#cc785c"), "e-lands_in": ("#a07000", "#e0b45b"),
    "e-uses": ("#6b7280", "#8a8a8a"), "e-reached_via": ("#7b4fb8", "#b08ad6"), "e-flow": ("#2e7d32", "#6bb85a"),
    "e-runs": ("#7b4fb8", "#b08ad6"),
}


def _vars(i: int) -> str:
    return ";".join(f"--{k}:{v[i]}" for k, v in TOKENS.items())


def css() -> str:
    """The token rules: light by default, dark by the system setting or by choice."""
    light, dark = _vars(0), _vars(1)
    return (f':root{{color-scheme:light;{light}}}\n'
            f'@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{color-scheme:dark;{dark}}}}}\n'
            f':root[data-theme="dark"]{{color-scheme:dark;{dark}}}\n')
