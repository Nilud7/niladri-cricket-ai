"""Generate the synthetic Cricsheet-format matches used by the test suite.

Everything here is invented: the teams, players, venues and results do not
describe real cricket. Any resemblance to real people is coincidental. The
files follow the Cricsheet JSON layout (https://cricsheet.org/format/json/) so
the loader is exercised exactly as it would be on real data.

The output is deterministic (fixed random seed). Regenerate with::

    python -m tests.fixtures.make_fixtures

``tests/data/test_fixtures.py`` fails if the committed files drift from this
script, so the fixture can always be traced back to its recipe.

What the three matches cover on purpose:

* 900001 - a scripted first over with a wide, a no-ball hit for six, byes,
  leg-byes, a bowled dismissal and an all-run four (``non_boundary``).
* 900002 - a retired-hurt batter, a five-run penalty and a run out of the
  non-striker.
* 900003 - a tied match decided by a super over.
* Two different players share the scorecard name "V Rao", to exercise name
  disambiguation.
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any

FIXTURE_DIR = Path(__file__).resolve().parent
MATCH_DIR = FIXTURE_DIR / "matches"
SEED = 20240501
COMPETITION = "Fixture Premier League"

SQUADS: dict[str, list[str]] = {
    "Northern Falcons": [
        "AK Verma",
        "S Verma",
        "RD Mehta",
        "T Okafor",
        "JA Short",
        "Imran Qureshi",
        "DL Fernando",
        "K Naidoo",
        "PS Rathore",
        "M Iyer",
        "B Gill",
    ],
    "Coastal Kings": [
        "V Rao",
        "LM Carter",
        "AB Singh",
        "C Botha",
        "E Pillai",
        "H Malik",
        "N Perera",
        "Y Joshi",
        "O Bennett",
        "Z Haider",
        "W Khumalo",
    ],
    "Harbour Hawks": [
        "G Singh",
        "R Kapadia",
        "V Rao",
        "MJ Head",
        "X Mokoena",
        "F Ahmed",
        "D Naidu",
        "U Tiwari",
        "A Silva",
        "P Reddy",
        "Q Nel",
    ],
}

# Six bowlers per side; over i is bowled by bowlers[i % 6], so nobody bowls
# consecutive overs or more than four in total.
BOWLERS: dict[str, list[str]] = {
    "Northern Falcons": [
        "Imran Qureshi",
        "DL Fernando",
        "K Naidoo",
        "PS Rathore",
        "M Iyer",
        "B Gill",
    ],
    "Coastal Kings": ["Z Haider", "H Malik", "N Perera", "Y Joshi", "O Bennett", "W Khumalo"],
    "Harbour Hawks": ["F Ahmed", "D Naidu", "U Tiwari", "A Silva", "P Reddy", "Q Nel"],
}

UMPIRES = ["U Pereira", "U Ncube"]

# (weight, outcome). Tuned to give believable T20 totals, nothing more.
OUTCOMES: list[tuple[float, str]] = [
    (0.34, "dot"),
    (0.33, "one"),
    (0.07, "two"),
    (0.01, "three"),
    (0.11, "four"),
    (0.05, "six"),
    (0.048, "wicket"),
    (0.024, "wide"),
    (0.006, "noball"),
    (0.004, "bye"),
    (0.008, "legbye"),
]
WICKET_KINDS: list[tuple[float, str]] = [
    (0.52, "caught"),
    (0.18, "bowled"),
    (0.11, "lbw"),
    (0.09, "run out"),
    (0.04, "stumped"),
    (0.04, "caught and bowled"),
    (0.02, "hit wicket"),
]


def player_id(team: str, name: str) -> str:
    """Stable 8-hex id in the style of the Cricsheet register."""
    return hashlib.sha1(f"{team}:{name}".encode()).hexdigest()[:8]


def _pick(rng: random.Random, table: list[tuple[float, str]]) -> str:
    return rng.choices([item for _, item in table], weights=[w for w, _ in table], k=1)[0]


class InningsSimulator:
    """Produces one innings as Cricsheet ``overs`` plus the running score."""

    def __init__(
        self,
        rng: random.Random,
        batting_team: str,
        bowling_team: str,
        *,
        max_overs: int = 20,
        max_wickets: int = 10,
        target: int | None = None,
        specials: dict[tuple[int, int], str] | None = None,
        scripted_first_over: bool = False,
    ) -> None:
        self.rng = rng
        self.order = list(SQUADS[batting_team])
        self.bowlers = BOWLERS[bowling_team]
        self.max_overs = max_overs
        self.max_wickets = max_wickets
        self.target = target
        self.specials = specials or {}
        self.scripted_first_over = scripted_first_over
        self.striker, self.non_striker = self.order[0], self.order[1]
        self.next_batter_index = 2
        self.total = 0
        self.wickets = 0
        self.batter_runs: dict[str, int] = {}
        self.overs: list[dict[str, Any]] = []

    # -- helpers ---------------------------------------------------------
    def _swap(self) -> None:
        self.striker, self.non_striker = self.non_striker, self.striker

    def _finished(self) -> bool:
        chased = self.target is not None and self.total >= self.target
        return chased or self.wickets >= self.max_wickets

    def _replace(self, player_out: str) -> None:
        """Bring the next batter in for whoever left the field."""
        if self.next_batter_index >= len(self.order):
            return  # innings is over; _finished() will stop the loop
        new_batter = self.order[self.next_batter_index]
        self.next_batter_index += 1
        if player_out == self.striker:
            self.striker = new_batter
        else:
            self.non_striker = new_batter

    def _delivery(
        self,
        bowler: str,
        *,
        batter: int = 0,
        extras: dict[str, int] | None = None,
        wicket: dict[str, str] | None = None,
        non_boundary: bool = False,
    ) -> dict[str, Any]:
        extras = extras or {}
        extras_total = sum(extras.values())
        runs: dict[str, Any] = {
            "batter": batter,
            "extras": extras_total,
            "total": batter + extras_total,
        }
        if non_boundary:
            runs["non_boundary"] = True
        delivery: dict[str, Any] = {
            "batter": self.striker,
            "bowler": bowler,
            "non_striker": self.non_striker,
            "runs": runs,
        }
        if extras:
            delivery["extras"] = dict(extras)
        if wicket:
            delivery["wickets"] = [wicket]
        self.total += runs["total"]
        self.batter_runs[self.striker] = self.batter_runs.get(self.striker, 0) + batter
        return delivery

    # -- one delivery ----------------------------------------------------
    def _random_delivery(self, bowler: str) -> tuple[dict[str, Any], bool]:
        """Return ``(delivery, was_legal)`` and update the match state."""
        outcome = _pick(self.rng, OUTCOMES)
        if outcome == "wide":
            return self._delivery(bowler, extras={"wides": 1}), False
        if outcome == "noball":
            off_bat = self.rng.choice([0, 0, 1, 4])
            delivery = self._delivery(bowler, batter=off_bat, extras={"noballs": 1})
            if off_bat % 2:
                self._swap()
            return delivery, False
        if outcome in ("bye", "legbye"):
            key = "byes" if outcome == "bye" else "legbyes"
            delivery = self._delivery(bowler, extras={key: 1})
            self._swap()
            return delivery, True
        if outcome == "wicket":
            return self._wicket_delivery(bowler), True
        runs = {"dot": 0, "one": 1, "two": 2, "three": 3, "four": 4, "six": 6}[outcome]
        delivery = self._delivery(bowler, batter=runs)
        if runs % 2:
            self._swap()
        return delivery, True

    def _wicket_delivery(self, bowler: str) -> dict[str, Any]:
        kind = _pick(self.rng, WICKET_KINDS)
        if kind == "run out":
            completed = self.rng.choice([0, 1])
            player_out = self.rng.choice([self.striker, self.non_striker])
            delivery = self._delivery(
                bowler, batter=completed, wicket={"player_out": player_out, "kind": kind}
            )
            if completed % 2:
                self._swap()
        else:
            player_out = self.striker
            delivery = self._delivery(bowler, wicket={"player_out": player_out, "kind": kind})
        self.wickets += 1
        self._replace(player_out)
        return delivery

    def _special_delivery(self, kind: str, bowler: str) -> tuple[dict[str, Any], bool]:
        if kind == "retired_hurt":
            player_out = self.striker
            delivery = self._delivery(
                bowler, wicket={"player_out": player_out, "kind": "retired hurt"}
            )
            self._replace(player_out)  # not a dismissal, so the wicket count is unchanged
            return delivery, True
        if kind == "penalty":
            return self._delivery(bowler, extras={"penalty": 5}), True
        if kind == "run_out_non_striker":
            player_out = self.non_striker
            delivery = self._delivery(
                bowler, batter=1, wicket={"player_out": player_out, "kind": "run out"}
            )
            self._swap()
            self.wickets += 1
            self._replace(player_out)
            return delivery, True
        raise ValueError(f"unknown special delivery {kind!r}")

    def _scripted_over(self, bowler: str) -> list[dict[str, Any]]:
        """Match 900001, innings 1, over 1: every extras type in eight deliveries."""
        deliveries = [
            self._delivery(bowler, batter=4),
            self._delivery(bowler, extras={"wides": 1}),
            self._delivery(bowler, batter=6, extras={"noballs": 1}),
            self._delivery(bowler, extras={"legbyes": 1}),
        ]
        self._swap()  # the single leg-bye changes ends
        deliveries.append(self._delivery(bowler, extras={"byes": 2}))
        deliveries.append(self._delivery(bowler))
        player_out = self.striker
        deliveries.append(
            self._delivery(bowler, wicket={"player_out": player_out, "kind": "bowled"})
        )
        self.wickets += 1
        self._replace(player_out)
        deliveries.append(self._delivery(bowler, batter=4, non_boundary=True))
        return deliveries

    # -- whole innings ---------------------------------------------------
    def play(self) -> None:
        for over_index in range(self.max_overs):
            if self._finished():
                break
            bowler = self.bowlers[over_index % len(self.bowlers)]
            if over_index == 0 and self.scripted_first_over:
                deliveries = self._scripted_over(bowler)
            else:
                deliveries = []
                legal = 0
                while legal < 6 and not self._finished():
                    # Scripted events are keyed by (over index, next legal ball).
                    special = self.specials.pop((over_index, legal + 1), None)
                    if special is not None:
                        delivery, was_legal = self._special_delivery(special, bowler)
                    else:
                        delivery, was_legal = self._random_delivery(bowler)
                    deliveries.append(delivery)
                    legal += 1 if was_legal else 0
            self.overs.append({"over": over_index, "deliveries": _number(over_index, deliveries)})
            self._swap()  # batters change ends between overs


def _number(over_index: int, deliveries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``actual_delivery`` (format 1.2.0): it advances only on legal balls."""
    numbered = []
    legal = 0
    for delivery in deliveries:
        extras = delivery.get("extras", {})
        is_legal = "wides" not in extras and "noballs" not in extras
        label = f"{over_index}.{legal + 1}"
        legal += 1 if is_legal else 0
        numbered.append({"actual_delivery": label, **delivery})
    return numbered


def _innings_json(sim: InningsSimulator, team: str, **extra: Any) -> dict[str, Any]:
    return {"team": team, "overs": sim.overs, **extra}


def build_match(
    match_id: str,
    *,
    home: str,
    away: str,
    match_date: str,
    season: str,
    venue: str,
    city: str,
    match_number: int,
    scripted_first_over: bool = False,
    specials: dict[tuple[int, int], str] | None = None,
    force_tie: bool = False,
) -> dict[str, Any]:
    """Simulate one match and return it in Cricsheet JSON shape."""
    rng = random.Random(f"{SEED}:{match_id}")
    batting_first, batting_second = home, away
    toss_winner = rng.choice([home, away])
    decision = "bat" if toss_winner == batting_first else "field"

    first = InningsSimulator(
        rng,
        batting_first,
        batting_second,
        specials=dict(specials or {}),
        scripted_first_over=scripted_first_over,
    )
    first.play()

    if force_tie:
        # Search deterministic sub-seeds until the chase ends level after 20 overs.
        for attempt in range(100_000):
            second = InningsSimulator(
                random.Random(f"{SEED}:{match_id}:tie:{attempt}"), batting_second, batting_first
            )
            second.play()
            if second.total == first.total:
                break
        else:  # pragma: no cover - the search space is far larger than needed
            raise RuntimeError("could not construct a tie")
    else:
        second = InningsSimulator(rng, batting_second, batting_first, target=first.total + 1)
        second.play()

    innings = [
        _innings_json(
            first,
            batting_first,
            powerplays=[{"from": 0.1, "to": 5.6, "type": "mandatory"}],
        ),
        _innings_json(
            second,
            batting_second,
            powerplays=[{"from": 0.1, "to": 5.6, "type": "mandatory"}],
            target={"overs": 20, "runs": first.total + 1},
        ),
    ]

    scores = {batting_first: first, batting_second: second}
    if second.total > first.total:
        winner = batting_second
        outcome: dict[str, Any] = {"winner": winner, "by": {"wickets": 10 - second.wickets}}
    elif second.total < first.total:
        winner = batting_first
        outcome = {"winner": winner, "by": {"runs": first.total - second.total}}
    else:
        # Super over: the side that batted second in the match bats first.
        for attempt in range(1000):
            so_rng = random.Random(f"{SEED}:{match_id}:so:{attempt}")
            so_first = InningsSimulator(
                so_rng, batting_second, batting_first, max_overs=1, max_wickets=2
            )
            so_first.play()
            so_second = InningsSimulator(
                so_rng,
                batting_first,
                batting_second,
                max_overs=1,
                max_wickets=2,
                target=so_first.total + 1,
            )
            so_second.play()
            if so_first.total != so_second.total:
                break
        winner = batting_first if so_second.total > so_first.total else batting_second
        outcome = {"result": "tie", "eliminator": winner}
        innings.append(_innings_json(so_first, batting_second, super_over=True))
        innings.append(
            _innings_json(
                so_second,
                batting_first,
                super_over=True,
                target={"overs": 1, "runs": so_first.total + 1},
            )
        )

    top_scorer = max(scores[winner].batter_runs.items(), key=lambda item: (item[1], item[0]))[0]
    people = {name: player_id(team, name) for team in (home, away) for name in SQUADS[team]}
    people.update({name: player_id("officials", name) for name in UMPIRES})

    return {
        "meta": {"data_version": "1.2.0", "created": match_date, "revision": 1},
        "info": {
            "balls_per_over": 6,
            "city": city,
            "dates": [match_date],
            "event": {"name": COMPETITION, "match_number": match_number},
            "gender": "male",
            "match_type": "T20",
            "officials": {"umpires": UMPIRES},
            "outcome": outcome,
            "overs": 20,
            "player_of_match": [top_scorer],
            "players": {home: SQUADS[home], away: SQUADS[away]},
            "registry": {"people": people},
            "season": season,
            "team_type": "club",
            "teams": [home, away],
            "toss": {"decision": decision, "winner": toss_winner},
            "venue": venue,
        },
        "innings": innings,
    }


def build_all() -> dict[str, dict[str, Any]]:
    """Return every fixture match keyed by file name."""
    return {
        "900001.json": build_match(
            "900001",
            home="Northern Falcons",
            away="Coastal Kings",
            match_date="2023-04-05",
            season="2023",
            venue="Riverside Oval",
            city="Lakeview",
            match_number=1,
            scripted_first_over=True,
        ),
        "900002.json": build_match(
            "900002",
            home="Coastal Kings",
            away="Harbour Hawks",
            match_date="2024-04-10",
            season="2024",
            venue="Harbour Park",
            city="Port Meridian",
            match_number=2,
            specials={
                (2, 1): "retired_hurt",
                (3, 1): "penalty",
                (5, 1): "run_out_non_striker",
            },
        ),
        "900003.json": build_match(
            "900003",
            home="Harbour Hawks",
            away="Northern Falcons",
            match_date="2024-04-14",
            season="2024",
            venue="Riverside Oval",
            city="Lakeview",
            match_number=3,
            force_tie=True,
        ),
    }


def render(match: dict[str, Any]) -> str:
    return json.dumps(match, indent=1, ensure_ascii=False) + "\n"


def main() -> None:
    MATCH_DIR.mkdir(parents=True, exist_ok=True)
    for file_name, match in build_all().items():
        (MATCH_DIR / file_name).write_text(render(match), encoding="utf-8")
    print(f"Wrote {len(build_all())} matches to {MATCH_DIR}")


if __name__ == "__main__":
    main()
