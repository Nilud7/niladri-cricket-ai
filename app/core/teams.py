"""Team names and their aliases, from ``data/seed/team_aliases.csv``.

Used by the clip grounding check: a clip that mentions "Kolkata Knight
Riders" supports copy that says "KKR", and the other way round.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=4)
def team_terms(alias_file: Path) -> dict[str, frozenset[str]]:
    """Map each team name to every way of writing it: the name and its aliases.

    Returns an empty mapping when the file is missing, so without it the check
    is only stricter, never broken.
    """
    if not alias_file.exists():
        return {}
    groups: dict[str, set[str]] = {}
    with alias_file.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            team = (row.get("team_name") or "").strip()
            alias = (row.get("alias") or "").strip()
            if team:
                groups.setdefault(team, {team})
                if alias:
                    groups[team].add(alias)
    return {team: frozenset(terms) for team, terms in groups.items()}


def _mentions(folded_text: str, term: str) -> bool:
    pattern = r"(?<!\w)" + re.escape(term.casefold()) + r"(?!\w)"
    return re.search(pattern, folded_text) is not None


def terms_for_teams_in(texts: Iterable[str], alias_file: Path) -> list[str]:
    """Every name and alias of each team that ``texts`` mention in any form."""
    folded = "\n".join(texts).casefold()
    found: list[str] = []
    for terms in team_terms(alias_file).values():
        if any(_mentions(folded, term) for term in terms):
            found.extend(sorted(terms))
    return list(dict.fromkeys(found))
