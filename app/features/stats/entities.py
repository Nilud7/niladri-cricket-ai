"""Entity resolution for the stats assistant. No model is called here.

Before the question reaches the language model, this module matches what it
can to exact database values:

* **phrases** such as "powerplay", "left-arm spin" or "since 2020" become
  ready-made SQL conditions;
* **team** nicknames become the exact team names stored in the data;
* **venue** words become the exact ground names;
* **player** mentions become scorecard names, through ``app/core/names.py``.

Doing this deterministically has three benefits: the model cannot misspell a
name it never has to spell, ambiguous names are caught before any quota is
spent, and the behaviour is unit-testable.

When a player mention is ambiguous, unknown, or only a near-miss spelling, the
resolver does not guess. The caller turns :attr:`ResolvedContext.ambiguities`
into a ``needs_clarification`` response listing the candidates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from app.core.names import PlayerIndex, PlayerRecord, fold_name, load_player_index
from app.core.vocabulary import is_common_word
from app.features.stats.catalog import Reference, load_reference

_TOKEN = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*|\d+")
_POSSESSIVE = re.compile(r"['’]s$", re.IGNORECASE)
# Characters allowed between two words of the same name: "M.S. Dhoni", "Coulter-Nile".
_NAME_JOINERS = re.compile(r"^[\s.\-]*$")
_SENTENCE_END = ".?!:;"
_VENUE_NOUNS = frozenset({"stadium", "ground", "oval", "park", "gardens", "arena"})
_MAX_NAME_TOKENS = 4

AmbiguityKind = Literal["ambiguous", "suggestion", "unmatched"]


# --------------------------------------------------------------------------
# Phrase rules: wording -> SQL condition
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class _PhraseRule:
    pattern: re.Pattern[str]
    sql: str


def _rule(pattern: str, sql: str) -> _PhraseRule:
    return _PhraseRule(re.compile(pattern, re.IGNORECASE), sql)


# Order matters: specific phrases come before the general ones they contain,
# and text already claimed by an earlier rule is not matched again. That is
# what stops "left-arm spin" from also triggering the plain "spin" rule.
_PHRASE_RULES: tuple[_PhraseRule, ...] = (
    # --- phase of the innings ---
    _rule(r"\bpower[- ]?plays?\b", "phase = 'powerplay'"),
    _rule(r"\bmiddle[- ](?:overs?|phase|period)\b", "phase = 'middle'"),
    _rule(r"\b(?:death[- ]overs?|at the death|slog overs?|death)\b", "phase = 'death'"),
    # --- bowling type, most specific first ---
    _rule(
        r"\bleft[- ]arm (?:wrist[- ]?spin(?:ners?)?|unorthodox)\b|\bchinaman\b",
        "bowling_style = 'left-arm-wrist-spin'",
    ),
    _rule(r"\b(?:slow )?left[- ]arm orthodox\b", "bowling_style = 'left-arm-orthodox'"),
    _rule(
        r"\bleft[- ]arm(?:ed)? spin(?:ners?| bowlers?| bowling)?\b",
        "bowling_arm = 'left' AND bowling_category = 'spin'",
    ),
    _rule(
        r"\bright[- ]arm(?:ed)? spin(?:ners?| bowlers?| bowling)?\b",
        "bowling_arm = 'right' AND bowling_category = 'spin'",
    ),
    _rule(
        r"\bleft[- ]arm(?:ed)? (?:pace(?:rs?)?|fast(?: bowl(?:ers?|ing))?|seam(?:ers?)?|quicks?)\b",
        "bowling_arm = 'left' AND bowling_category = 'pace'",
    ),
    _rule(
        r"\bright[- ]arm(?:ed)? "
        r"(?:pace(?:rs?)?|fast(?: bowl(?:ers?|ing))?|seam(?:ers?)?|quicks?)\b",
        "bowling_arm = 'right' AND bowling_category = 'pace'",
    ),
    _rule(r"\bleft[- ]arm(?:ers?| bowlers?| bowling)\b", "bowling_arm = 'left'"),
    _rule(r"\boff[- ]?spin(?:ners?)?\b|\boff[- ]?breaks?\b", "bowling_style = 'offbreak'"),
    _rule(r"\bleg[- ]?spin(?:ners?)?\b|\bleg[- ]?breaks?\b", "bowling_style = 'legbreak'"),
    _rule(
        r"\bwrist[- ]?spin(?:ners?)?\b",
        "bowling_style IN ('legbreak', 'left-arm-wrist-spin')",
    ),
    _rule(
        r"\bfinger[- ]?spin(?:ners?)?\b",
        "bowling_style IN ('offbreak', 'left-arm-orthodox')",
    ),
    _rule(r"\bspin(?:ners?| bowlers?| bowling)?\b", "bowling_category = 'spin'"),
    _rule(
        r"\b(?:pace(?:rs?| bowlers?| bowling)?|fast bowl(?:ers?|ing)"
        r"|seam(?:ers?| bowl(?:ers?|ing))?|quicks)\b",
        "bowling_category = 'pace'",
    ),
    # --- batting hand ---
    _rule(
        r"\bleft[- ]hand(?:ed|ers?)?(?: bat(?:ters?|smen|sman)?)?\b|\blefties\b|\bsouthpaws?\b",
        "batting_hand = 'left'",
    ),
    _rule(r"\bright[- ]hand(?:ed|ers?)?(?: bat(?:ters?|smen|sman)?)?\b", "batting_hand = 'right'"),
    # --- innings ---
    _rule(r"\b(?:first|1st) innings\b|\bbatting first\b", "innings_no = 1"),
    _rule(
        r"\b(?:second|2nd) innings\b|\bbatting second\b|\b(?:run[- ])?chas(?:es?|ing)\b",
        "innings_no = 2",
    ),
)

_OVER_RANGE = re.compile(r"\bovers?\s+(\d{1,2})\s*(?:-|–|to|through)\s*(\d{1,2})\b", re.I)
_OVER_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\s+over\b", re.I)
# "between 2019 and 2021", "from 2019 to 2021", "2019-2021". A bare "2019 and
# 2021" is deliberately not a range: it means those two years.
_YEAR_RANGES = (
    re.compile(r"\bbetween\s+(20\d{2})\s+and\s+(20\d{2})\b", re.I),
    re.compile(r"\b(?:from\s+)?(20\d{2})\s*(?:-|–|to)\s*(20\d{2})\b", re.I),
)
_YEAR_BOUND = re.compile(r"\b(since|from|after|before|until|till|up to|upto)\s+(20\d{2})\b", re.I)
_YEAR_SINGLE = re.compile(r"\b(20\d{2})\b")
_YEAR_OPERATORS = {
    "since": ">=",
    "from": ">=",
    "after": ">",
    "before": "<",
    "until": "<=",
    "till": "<=",
    "up to": "<=",
    "upto": "<=",
}


# --------------------------------------------------------------------------
# Result types
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ResolvedPlayer:
    mention: str
    player: PlayerRecord
    method: str


@dataclass(frozen=True)
class ResolvedTeam:
    mention: str
    team_names: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedVenue:
    mention: str
    venue_names: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedFilter:
    phrase: str
    sql: str


@dataclass(frozen=True)
class Ambiguity:
    """A player mention the resolver refuses to guess at."""

    mention: str
    start: int
    end: int
    kind: AmbiguityKind
    candidates: tuple[PlayerRecord, ...] = ()
    hidden: int = 0  # further matches not offered as buttons


@dataclass
class ResolvedContext:
    """Everything the resolver worked out about one question."""

    question: str
    players: list[ResolvedPlayer] = field(default_factory=list)
    teams: list[ResolvedTeam] = field(default_factory=list)
    venues: list[ResolvedVenue] = field(default_factory=list)
    filters: list[ResolvedFilter] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)  # shown to the user
    notes: list[str] = field(default_factory=list)  # background for the model only
    ambiguities: list[Ambiguity] = field(default_factory=list)

    @property
    def needs_clarification(self) -> bool:
        return bool(self.ambiguities)

    def to_payload(self) -> dict[str, Any]:
        """The ``resolved_context`` object sent to the model."""
        return {
            "players": [{"mention": p.mention, "name": p.player.name} for p in self.players],
            "teams": [{"mention": t.mention, "team_names": list(t.team_names)} for t in self.teams],
            "venues": [
                {"mention": v.mention, "venue_names": list(v.venue_names)} for v in self.venues
            ],
            "filters": [{"phrase": f.phrase, "sql": f.sql} for f in self.filters],
            "notes": [*self.assumptions, *self.notes],
        }

    def clarification(self) -> tuple[str, list[dict[str, str]]]:
        """Build the question to put to the user and the clickable candidates.

        Each candidate carries ``question``: the original question with the
        unclear mention replaced by that player's unique scorecard name, so
        choosing a candidate is a single click that resolves exactly.
        """
        messages: list[str] = []
        candidates: list[dict[str, str]] = []
        for item in self.ambiguities:
            if item.kind == "ambiguous":
                message = f"More than one player matches '{item.mention}'. Which one?"
                if item.hidden:
                    message += (
                        f" These are the {len(item.candidates)} who played most;"
                        f" {item.hidden} more share the name, so type the full name"
                        " if yours is not here."
                    )
                messages.append(message)
            elif item.kind == "suggestion":
                messages.append(f"I could not find a player called '{item.mention}'. Did you mean:")
            else:
                messages.append(
                    f"I could not match '{item.mention}' to a player, team or venue. "
                    "Try the name as it appears on scorecards."
                )
            for player in item.candidates:
                rewritten = self.question[: item.start] + player.name + self.question[item.end :]
                candidates.append(
                    {
                        "mention": item.mention,
                        "label": player.label,
                        "name": player.name,
                        "question": rewritten,
                    }
                )
        return " ".join(messages), candidates


@dataclass
class _Token:
    text: str
    start: int
    end: int
    folded: str
    covered: bool = False


# --------------------------------------------------------------------------
# Resolver
# --------------------------------------------------------------------------
def resolve(
    question: str,
    *,
    index: PlayerIndex | None = None,
    reference: Reference | None = None,
) -> ResolvedContext:
    """Match the phrases, teams, venues and players in ``question``.

    Args:
        question: The user's question, already validated as plain text.
        index: Player lookup; defaults to the index for the loaded database.
        reference: Team, venue and year lookups; defaults likewise.
    """
    index = index or load_player_index()
    reference = reference or load_reference()
    context = ResolvedContext(question=question)
    tokens = [
        _Token(m.group(), m.start(), m.end(), fold_name(_POSSESSIVE.sub("", m.group())))
        for m in _TOKEN.finditer(question)
    ]

    claimed: list[tuple[int, int]] = []
    _apply_phrase_rules(question, context, claimed)
    _apply_over_rules(question, context, claimed)
    _apply_year_rules(question, reference, context, claimed)
    for token in tokens:
        token.covered = any(start < token.end and token.start < end for start, end in claimed)

    _match_teams(question, tokens, reference, context)
    _match_names(question, tokens, index, reference, context)

    if reference.max_year:
        context.notes.append(
            f"The data covers {reference.min_year} to {reference.max_year}; "
            f"the latest match is dated {reference.as_of}."
        )
    return context


def _overlaps(span: tuple[int, int], claimed: list[tuple[int, int]]) -> bool:
    return any(start < span[1] and span[0] < end for start, end in claimed)


def _apply_phrase_rules(
    question: str, context: ResolvedContext, claimed: list[tuple[int, int]]
) -> None:
    seen: set[str] = set()
    for rule in _PHRASE_RULES:
        for match in rule.pattern.finditer(question):
            if _overlaps(match.span(), claimed):
                continue
            claimed.append(match.span())
            if rule.sql not in seen:
                seen.add(rule.sql)
                context.filters.append(ResolvedFilter(match.group().strip(), rule.sql))


def _apply_over_rules(
    question: str, context: ResolvedContext, claimed: list[tuple[int, int]]
) -> None:
    for match in _OVER_RANGE.finditer(question):
        first, last = int(match.group(1)), int(match.group(2))
        if 1 <= first <= last <= 20 and not _overlaps(match.span(), claimed):
            claimed.append(match.span())
            context.filters.append(
                ResolvedFilter(match.group(), f"over_no BETWEEN {first} AND {last}")
            )
    for match in _OVER_ORDINAL.finditer(question):
        over = int(match.group(1))
        if 1 <= over <= 20 and not _overlaps(match.span(), claimed):
            claimed.append(match.span())
            context.filters.append(ResolvedFilter(match.group(), f"over_no = {over}"))


def _apply_year_rules(
    question: str,
    reference: Reference,
    context: ResolvedContext,
    claimed: list[tuple[int, int]],
) -> None:
    """Turn year wording into ``match_year`` conditions.

    Only numbers inside the data's year range are treated as years, so "2000
    runs" is left alone when the data starts in 2008.
    """

    def in_range(year: int) -> bool:
        return reference.min_year <= year <= reference.max_year

    for pattern in _YEAR_RANGES:
        for match in pattern.finditer(question):
            first, last = int(match.group(1)), int(match.group(2))
            usable = first <= last and in_range(first) and in_range(last)
            if usable and not _overlaps(match.span(), claimed):
                claimed.append(match.span())
                context.filters.append(
                    ResolvedFilter(match.group(), f"match_year BETWEEN {first} AND {last}")
                )
    for match in _YEAR_BOUND.finditer(question):
        year = int(match.group(2))
        if in_range(year) and not _overlaps(match.span(), claimed):
            claimed.append(match.span())
            operator = _YEAR_OPERATORS[match.group(1).lower()]
            context.filters.append(ResolvedFilter(match.group(), f"match_year {operator} {year}"))
    singles: list[int] = []
    for match in _YEAR_SINGLE.finditer(question):
        year = int(match.group(1))
        if in_range(year) and not _overlaps(match.span(), claimed):
            claimed.append(match.span())
            if year not in singles:
                singles.append(year)
    if len(singles) == 1:
        context.filters.append(ResolvedFilter(str(singles[0]), f"match_year = {singles[0]}"))
    elif singles:
        years = ", ".join(str(year) for year in singles)
        context.filters.append(ResolvedFilter(years, f"match_year IN ({years})"))


def _match_teams(
    question: str, tokens: list[_Token], reference: Reference, context: ResolvedContext
) -> None:
    """Find team names and nicknames, longest alias first."""
    for size in range(min(reference.max_alias_tokens, len(tokens)), 0, -1):
        for start in range(len(tokens) - size + 1):
            group = tokens[start : start + size]
            if any(token.covered or not token.folded for token in group):
                continue
            alias = " ".join(token.folded for token in group)
            team_names = reference.team_aliases.get(alias)
            if not team_names:
                continue
            mention = question[group[0].start : group[-1].end]
            context.teams.append(ResolvedTeam(mention, team_names))
            for token in group:
                token.covered = True
            # "Mumbai" may be the team or the city; give the model both readings.
            venues = reference.venue_tokens.get(alias) if size == 1 else None
            if venues:
                context.venues.append(ResolvedVenue(mention, tuple(sorted(venues))))


def _is_sentence_initial(question: str, token: _Token) -> bool:
    before = question[: token.start].rstrip()
    return not before or before[-1] in _SENTENCE_END


def _looks_like_proper_noun(question: str, token: _Token) -> bool:
    return token.text[0].isupper() and not _is_sentence_initial(question, token)


def _adjacent(question: str, left: _Token, right: _Token) -> bool:
    return bool(_NAME_JOINERS.match(question[left.end : right.start]))


def _is_strong(token: _Token) -> bool:
    """A word that is plausibly part of a name on its own merits."""
    return (
        not token.covered
        and len(token.folded) >= 2
        and not token.text.isdigit()
        and not is_common_word(token.folded)
    )


def _name_candidates(question: str, tokens: list[_Token], index: PlayerIndex) -> list[bool]:
    """Decide, per token, whether it may belong to a player or venue name.

    Strong tokens (not everyday words) always qualify. Three weaker kinds
    qualify only in context:

    * an everyday word that is also somebody's name ("Head", "Short") when it
      is capitalised mid-sentence or sits next to a strong token ("travis head");
    * a single capital letter directly before another name token ("V Kohli").
    """
    strong = [_is_strong(token) for token in tokens]
    flags = list(strong)
    for position, token in enumerate(tokens):
        if strong[position] or token.covered or token.text.isdigit() or not token.folded:
            continue
        neighbour_is_strong = (
            position > 0
            and strong[position - 1]
            and _adjacent(question, tokens[position - 1], token)
        ) or (
            position + 1 < len(tokens)
            and strong[position + 1]
            and _adjacent(question, token, tokens[position + 1])
        )
        if len(token.folded) == 1:
            next_is_strong = (
                position + 1 < len(tokens)
                and strong[position + 1]
                and _adjacent(question, token, tokens[position + 1])
            )
            flags[position] = token.text.isupper() and next_is_strong
        elif index.has_token(token.folded):
            flags[position] = neighbour_is_strong or _looks_like_proper_noun(question, token)
    return flags


def _venues_for(group: list[_Token], reference: Reference) -> tuple[str, ...]:
    """Venue names containing every word of ``group`` (empty if none)."""
    matches: frozenset[str] | None = None
    for token in group:
        names = reference.venue_tokens.get(token.folded)
        if not names:
            return ()
        matches = names if matches is None else matches & names
    return tuple(sorted(matches or ()))


def _match_names(
    question: str,
    tokens: list[_Token],
    index: PlayerIndex,
    reference: Reference,
    context: ResolvedContext,
) -> None:
    """Group adjacent candidate tokens into mentions and resolve each one."""
    candidate = _name_candidates(question, tokens, index)
    position = 0
    while position < len(tokens):
        if not candidate[position]:
            position += 1
            continue
        end = position + 1
        while (
            end < len(tokens)
            and end - position < _MAX_NAME_TOKENS
            and candidate[end]
            and _adjacent(question, tokens[end - 1], tokens[end])
        ):
            end += 1
        _resolve_span(question, tokens, position, end, index, reference, context)
        position = end


def _resolve_span(
    question: str,
    tokens: list[_Token],
    start: int,
    end: int,
    index: PlayerIndex,
    reference: Reference,
    context: ResolvedContext,
) -> None:
    """Resolve ``tokens[start:end]``, trying the longest grouping first."""
    position = start
    while position < end:
        for size in range(end - position, 0, -1):
            group = tokens[position : position + size]
            if _try_group(question, tokens, position, group, index, reference, context):
                position += size
                break
        else:
            _handle_leftover(question, tokens[position], index, reference, context)
            position += 1


def _mention(question: str, group: list[_Token]) -> tuple[str, int, int]:
    start = group[0].start
    end = group[-1].end
    text = question[start:end]
    stripped = _POSSESSIVE.sub("", text)
    return stripped, start, start + len(stripped)


def _try_group(
    question: str,
    tokens: list[_Token],
    position: int,
    group: list[_Token],
    index: PlayerIndex,
    reference: Reference,
    context: ResolvedContext,
) -> bool:
    """Try to consume ``group`` as one venue or player. True when consumed."""
    mention, start, end = _mention(question, group)
    following = tokens[position + len(group)] if position + len(group) < len(tokens) else None

    # "Narendra Modi Stadium": a venue noun right after the words wins over
    # any player who happens to share one of them.
    venue_names = _venues_for(group, reference)
    if venue_names and following is not None and following.folded in _VENUE_NOUNS:
        context.venues.append(ResolvedVenue(mention, venue_names))
        return True

    # An everyday word that only qualified because of its neighbour must not
    # be matched on its own ("kohli short balls" is not about a Mr Short).
    if len(group) == 1 and not _is_strong(group[0]):
        token = group[0]
        if len(token.folded) == 1 or not _looks_like_proper_noun(question, token):
            return True  # consumed and ignored

    resolution = index.resolve(mention)
    if resolution.status == "resolved" and resolution.player is not None:
        _add_player(context, mention, resolution.player, resolution.method)
        return True
    if resolution.status == "ambiguous" and resolution.method != "fuzzy":
        context.ambiguities.append(
            Ambiguity(mention, start, end, "ambiguous", resolution.candidates, resolution.hidden)
        )
        return True
    return False


def _handle_leftover(
    question: str,
    token: _Token,
    index: PlayerIndex,
    reference: Reference,
    context: ResolvedContext,
) -> None:
    """Deal with a single token that matched no player exactly."""
    mention, start, end = _mention(question, [token])
    venue_names = _venues_for([token], reference)
    if venue_names:
        context.venues.append(ResolvedVenue(mention, venue_names))
        return

    resolution = index.resolve(mention)
    if resolution.status == "ambiguous":  # only fuzzy suggestions reach here
        already = {resolved.player.player_id for resolved in context.players}
        fresh = tuple(c for c in resolution.candidates if c.player_id not in already)
        # "Rohan Meta": once "Rohan" resolved, "Meta" suggesting the same
        # player adds nothing and would only trigger a pointless question.
        if fresh and len(fresh) == len(resolution.candidates):
            context.ambiguities.append(Ambiguity(mention, start, end, "suggestion", fresh))
        elif not fresh:
            # Tell the user the misspelling was absorbed rather than hide it.
            names = ", ".join(c.name for c in resolution.candidates)
            context.assumptions.append(f"Read '{mention}' as a misspelling of {names}.")
        return
    if _looks_like_proper_noun(question, token):
        context.ambiguities.append(Ambiguity(mention, start, end, "unmatched"))


def _add_player(context: ResolvedContext, mention: str, player: PlayerRecord, method: str) -> None:
    if any(existing.player.player_id == player.player_id for existing in context.players):
        return
    context.players.append(ResolvedPlayer(mention, player, method))
    if method == "initials":
        # Matching on first initial plus surname is an inference; say so.
        context.assumptions.append(
            f"Matched '{mention}' to {player.name} by first initial and surname."
        )
