"""Result-set comparison for the stats evaluation.

Text-to-SQL systems are scored on *execution accuracy*: run the reference
query and the generated query, then compare what they return. Comparing SQL
text would punish a correct query for using a different alias or join order.

A generated result passes when it has the same number of rows as the
reference and some choice of its columns holds exactly the values of the
reference's key columns, row for row. Extra columns are allowed, column names
are ignored, and numbers are compared after rounding to two decimals.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from itertools import product
from typing import Any

_MAX_COMBINATIONS = 2000


def normalise(value: Any) -> Any:
    """Make equal quantities compare equal: 5, 5.0 and 5.004 all become 5.0."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return round(float(value), 2)
    return value


def _column(rows: Sequence[Sequence[Any]], index: int) -> list[Any]:
    return [normalise(row[index]) for row in rows]


def _same(left: list[Any], right: list[Any], ordered: bool) -> bool:
    if ordered:
        return left == right
    # repr gives a total order over mixed types (numbers, strings, None).
    return Counter(map(repr, left)) == Counter(map(repr, right))


def results_match(
    reference_columns: Sequence[str],
    reference_rows: Sequence[Sequence[Any]],
    actual_columns: Sequence[str],
    actual_rows: Sequence[Sequence[Any]],
    *,
    key_columns: Sequence[str] | None = None,
    ordered: bool = False,
    tied_on: str | None = None,
) -> tuple[bool, str]:
    """Compare a generated result with the reference result.

    Args:
        reference_columns: Column names of the reference result.
        reference_rows: Rows of the reference result.
        actual_columns: Column names of the generated result.
        actual_rows: Rows of the generated result.
        key_columns: Reference columns that must be reproduced. Defaults to all.
        ordered: Whether row order is part of the answer.
        tied_on: For a top-N ranking, the ranked metric (e.g. ``"wickets"``).
            Players tied on that metric at the cut-off can be chosen by any
            tie-break, so those rows need only match on the metric itself.

    Returns:
        ``(passed, reason)``. ``reason`` explains a failure in a few words.
    """
    keys = list(key_columns or reference_columns)
    missing = [key for key in keys if key not in reference_columns]
    if missing:
        return False, f"key column(s) not in the reference result: {', '.join(missing)}"
    if tied_on is not None:
        return _match_with_ties(
            reference_columns, reference_rows, actual_columns, actual_rows, keys, tied_on
        )
    if len(reference_rows) != len(actual_rows):
        return False, f"row count differs: expected {len(reference_rows)}, got {len(actual_rows)}"
    if not reference_rows:
        return True, "both results are empty"

    key_indexes = [list(reference_columns).index(key) for key in keys]
    reference_values = [_column(reference_rows, index) for index in key_indexes]
    actual_values = [_column(actual_rows, index) for index in range(len(actual_columns))]

    # For each key column, which generated columns hold the same values?
    candidates: list[list[int]] = []
    for key, values in zip(keys, reference_values, strict=True):
        matches = [j for j, column in enumerate(actual_values) if _same(values, column, ordered)]
        if not matches:
            return False, f"no column reproduces '{key}'"
        candidates.append(matches)
    if len(keys) == 1:
        return True, "match"

    # Several key columns must also line up row by row (the bowler next to
    # the right wicket count), so check whole projected rows.
    wanted = list(zip(*reference_values, strict=True))
    for attempt, choice in enumerate(product(*candidates)):
        if attempt >= _MAX_COMBINATIONS:
            break
        if len(set(choice)) != len(choice):
            continue
        projected = list(zip(*(actual_values[j] for j in choice), strict=True))
        if _same(wanted, projected, ordered):
            return True, "match"
    return False, "the key columns match one by one but not row by row"


def _match_with_ties(
    reference_columns: Sequence[str],
    reference_rows: Sequence[Sequence[Any]],
    actual_columns: Sequence[str],
    actual_rows: Sequence[Sequence[Any]],
    keys: list[str],
    tied_on: str,
) -> tuple[bool, str]:
    """Compare a top-N result where players tied at the cut-off are interchangeable.

    Rows strictly above the cut-off value must match on every key column, as
    usual. Rows at the cut-off value need only be the same in number: both
    queries ran on the same data with the same metric, so any player holding
    that value is a correct pick.
    """
    if tied_on not in reference_columns:
        return False, f"tie column '{tied_on}' not in the reference result"
    if len(reference_rows) != len(actual_rows):
        return False, f"row count differs: expected {len(reference_rows)}, got {len(actual_rows)}"
    if not reference_rows:
        return True, "both results are empty"

    tie_index = list(reference_columns).index(tied_on)
    reference_metric = _column(reference_rows, tie_index)
    cutoff = reference_metric[-1]
    firm = [row for row, value in zip(reference_rows, reference_metric, strict=True)
            if value != cutoff]  # fmt: skip

    # Find the generated column holding the ranked metric, then split on it.
    for index in range(len(actual_columns)):
        metric = _column(actual_rows, index)
        if not _same(reference_metric, metric, ordered=False):
            continue
        above = [row for row, value in zip(actual_rows, metric, strict=True) if value != cutoff]
        passed, _ = results_match(reference_columns, firm, actual_columns, above, key_columns=keys)
        if passed:
            return True, "match (tie at the cut-off accepted)"
    return False, f"no column reproduces '{tied_on}' with the same players above the tie"
