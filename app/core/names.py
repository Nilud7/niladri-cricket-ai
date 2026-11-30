"""Player-name resolution shared by the stats assistant and the clip drafter.

Cricsheet scorecards use initials ("RG Sharma") while people type full names
("Rohit Sharma"), surnames ("Kohli") or misspellings ("Kholi"). This module
maps what was typed to a player in the database without calling a model.

Matching runs through four steps, strongest evidence first:

1. **exact**    - the mention equals a full name or scorecard name;
2. **tokens**   - every word of the mention appears in one player's name
                  ("kohli" in "Virat Kohli");
3. **initials** - first initial and surname agree with a scorecard name
                  ("Rohit Sharma" and "RG Sharma");
4. **fuzzy**    - close spellings found with rapidfuzz.

Steps 1 to 3 resolve a mention only when exactly one player qualifies; two or
more candidates make it *ambiguous*. Step 4 never resolves on its own: a
near-miss spelling is returned as a suggestion for the user to confirm. The
resolver therefore never silently swaps one player for another.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from rapidfuzz import fuzz, process
from rapidfuzz.distance import DamerauLevenshtein

from app.core import db

MAX_CANDIDATES = 6
_FUZZY_PHRASE_CUTOFF = 86.0
_MIN_TOKEN_LENGTH = 3
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_INITIALS = re.compile(r"^[A-Z]{1,4}$")
# Players who share a scorecard name are stored as "V Rao (1)", "V Rao (2)".
_DUPLICATE_SUFFIX = re.compile(r"\s*\(\d+\)$")

Status = Literal["resolved", "ambiguous", "unmatched"]


def fold_name(text: str) -> str:
    """Reduce a name to a comparable key.

    Accents are stripped, case is folded, punctuation becomes spaces and runs
    of single letters are joined, so "M.S. Dhoni", "M S Dhoni" and "MS Dhoni"
    all become ``"ms dhoni"``.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_like = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = ascii_like.casefold().replace("'", "").replace("\u2019", "").replace(".", "")
    merged: list[str] = []
    previous_was_initial = False
    for token in _NON_ALNUM.sub(" ", cleaned).split():
        is_initial = len(token) == 1 and token.isalpha()
        if is_initial and previous_was_initial:
            merged[-1] += token  # "m", "s" -> "ms"
        else:
            merged.append(token)
        previous_was_initial = is_initial
    return " ".join(merged)


@dataclass(frozen=True)
class PlayerRecord:
    """One player as the resolver sees them."""

    player_id: str
    name: str  # unique scorecard name used in SQL, e.g. "RG Sharma"
    full_name: str
    balls: int = 0  # deliveries batted or bowled; only used to order candidates

    @property
    def label(self) -> str:
        """Display form: 'Rohit Sharma (RG Sharma)', or just the name if equal."""
        if fold_name(self.full_name) == fold_name(self.name):
            return self.name
        return f"{self.full_name} ({self.name})"


@dataclass(frozen=True)
class NameResolution:
    """Outcome of resolving one mention."""

    mention: str
    status: Status
    player: PlayerRecord | None = None
    candidates: tuple[PlayerRecord, ...] = ()
    method: str = ""
    # Matches left out because only MAX_CANDIDATES are offered.
    hidden: int = 0


class PlayerIndex:
    """In-memory lookup structure over every player in the database."""

    def __init__(self, players: Iterable[PlayerRecord]) -> None:
        self._players = list(players)
        self._by_key: dict[str, list[PlayerRecord]] = {}
        self._tokens: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
        self._initial_form: dict[str, tuple[str, str]] = {}
        self._all_tokens: set[str] = set()
        for player in self._players:
            full_key, name_key = fold_name(player.full_name), fold_name(player.name)
            # The bare name of a duplicated player ("V Rao") must match every
            # player who carries it, so that the mention comes back ambiguous.
            base_key = fold_name(_DUPLICATE_SUFFIX.sub("", player.name))
            for key in {full_key, name_key, base_key}:
                self._by_key.setdefault(key, []).append(player)
            full_tokens, name_tokens = frozenset(full_key.split()), frozenset(name_key.split())
            self._tokens[player.player_id] = (full_tokens, name_tokens)
            self._all_tokens.update(t for t in full_tokens | name_tokens if _is_word(t))
            parts = _DUPLICATE_SUFFIX.sub("", player.name).split()
            if len(parts) >= 2 and _INITIALS.match(parts[0]):
                self._initial_form[player.player_id] = (
                    parts[0].casefold(),
                    fold_name(" ".join(parts[1:])),
                )
        self._fuzzy_keys = list(self._by_key)

    def __len__(self) -> int:
        return len(self._players)

    def has_token(self, token: str) -> bool:
        """True if some player's name contains ``token`` as a whole word."""
        return fold_name(token) in self._all_tokens

    def resolve(self, mention: str) -> NameResolution:
        """Map free text to a player. See the module docstring for the rules."""
        key = fold_name(mention)
        tokens = key.split()
        if not tokens:
            return NameResolution(mention, "unmatched")

        exact = self._by_key.get(key, [])
        if exact:
            return self._decide(mention, exact, "exact")

        wanted = set(tokens)
        if any(_is_word(t) for t in tokens):
            contained = [
                player
                for player in self._players
                if wanted <= self._tokens[player.player_id][0]
                or wanted <= self._tokens[player.player_id][1]
            ]
            if contained:
                return self._decide(mention, contained, "tokens")

        if len(tokens) >= 2:
            initial, surname = tokens[0][0], " ".join(tokens[1:])
            by_initial = [
                player
                for player in self._players
                if player.player_id in self._initial_form
                and self._initial_form[player.player_id][1] == surname
                and self._initial_form[player.player_id][0].startswith(initial)
            ]
            if by_initial:
                return self._decide(mention, by_initial, "initials")

        suggestions = self._fuzzy(key, tokens)
        if suggestions:
            # Close spellings are offered, never applied without confirmation.
            return NameResolution(
                mention, "ambiguous", candidates=_ranked(suggestions), method="fuzzy"
            )
        return NameResolution(mention, "unmatched")

    # -- helpers -----------------------------------------------------------
    def _decide(self, mention: str, hits: list[PlayerRecord], method: str) -> NameResolution:
        unique = list({player.player_id: player for player in hits}.values())
        if len(unique) == 1:
            return NameResolution(mention, "resolved", player=unique[0], method=method)
        shown = _ranked(unique)
        return NameResolution(
            mention, "ambiguous", candidates=shown, method=method, hidden=len(unique) - len(shown)
        )

    def _fuzzy(self, key: str, tokens: list[str]) -> list[PlayerRecord]:
        if len(tokens) == 1:
            token = tokens[0]
            if len(token) < 4:
                return []
            # One typo for short names, two for long ones; same first letter,
            # because people rarely mistype how a name starts.
            budget = 1 if len(token) < 8 else 2
            close = {
                candidate
                for candidate in self._all_tokens
                if candidate[0] == token[0]
                and abs(len(candidate) - len(token)) <= budget
                and DamerauLevenshtein.distance(candidate, token) <= budget
            }
            return [
                player
                for player in self._players
                if close & (self._tokens[player.player_id][0] | self._tokens[player.player_id][1])
            ]
        matches = process.extract(
            key,
            self._fuzzy_keys,
            scorer=fuzz.token_sort_ratio,
            score_cutoff=_FUZZY_PHRASE_CUTOFF,
            limit=MAX_CANDIDATES,
        )
        found: dict[str, PlayerRecord] = {}
        for matched_key, _score, _index in matches:
            for player in self._by_key[matched_key]:
                found[player.player_id] = player
        return list(found.values())


def _is_word(token: str) -> bool:
    """A token long enough to identify someone (bare initials are not)."""
    return len(token) >= _MIN_TOKEN_LENGTH and not token.isdigit()


def _ranked(players: Iterable[PlayerRecord]) -> tuple[PlayerRecord, ...]:
    """Most-involved players first, so the likeliest candidate leads the list."""
    ordered = sorted(players, key=lambda p: (-p.balls, p.name))
    return tuple(ordered[:MAX_CANDIDATES])


_PLAYER_SQL = """
SELECT p.player_id, p.name, p.full_name, coalesce(b.balls, 0) AS balls
FROM players AS p
LEFT JOIN (
    SELECT player_id, count(*) AS balls
    FROM (
        SELECT batter_id AS player_id FROM deliveries
        UNION ALL
        SELECT bowler_id AS player_id FROM deliveries
    )
    GROUP BY player_id
) AS b ON b.player_id = p.player_id
ORDER BY p.player_id
"""

_index_cache: dict[str, PlayerIndex] = {}


def load_player_index() -> PlayerIndex:
    """Build (or reuse) the index for the currently loaded database version."""
    version = db.db_version()
    if version not in _index_cache:
        rows = db.run_internal(_PLAYER_SQL).rows
        _index_cache.clear()  # only one database version is live at a time
        _index_cache[version] = PlayerIndex(
            PlayerRecord(player_id=r[0], name=r[1], full_name=r[2], balls=int(r[3])) for r in rows
        )
    return _index_cache[version]
