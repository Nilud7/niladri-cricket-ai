"""SQL guard: decide whether model-written SQL is safe to execute.

The guard parses SQL into an abstract syntax tree (AST) with sqlglot and
inspects the tree, instead of pattern-matching the text. Text matching is easy
to fool with comments, odd spacing or quoting; a tree is not.

Rules enforced (any failure raises :class:`GuardRejected`):

1. Exactly one statement, and its root is ``SELECT`` (CTEs allowed).
2. Only ``v_balls``, ``v_matches`` and ``v_players`` may be read. Schema- or
   catalog-qualified names are refused, as are CTE names that would shadow a
   real table.
3. No DDL, DML, ``PRAGMA``, ``COPY``, ``ATTACH``, ``INSTALL``, ``LOAD``, ``SET``
   or any statement sqlglot can only parse as a generic command.
4. No table functions at all, plus a denylist of file, network and catalog
   functions. In DuckDB a plain ``SELECT`` can read files
   (``read_csv('/etc/passwd')``), so this rule matters.
5. A ``LIMIT`` is injected when absent and capped at ``max_rows``.

The SQL that is executed is *regenerated from the validated tree*, not the
original text, so comments and anything the parser did not understand cannot
reach the database.

This is one of two independent safety layers. The other is the read-only,
external-access-disabled connection in ``app/core/db.py``. Neither layer
relies on the prompt asking the model to behave.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.core.errors import GuardRejected

ALLOWED_TABLES = frozenset({"v_balls", "v_matches", "v_players"})
# Real objects in the database file. A CTE must not reuse these names, or a
# reference outside the CTE's scope would silently hit the base table.
_BASE_TABLES = frozenset(
    {"matches", "deliveries", "players", "innings", "player_names", "ingest_log"}
)
RESERVED_NAMES = ALLOWED_TABLES | _BASE_TABLES
_RESERVED_PREFIXES = ("duckdb_", "pragma_", "sqlite_", "pg_", "information_schema")
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
MAX_SQL_CHARS = 8000

# Function names (lower case) that read files, reach the network, expose the
# catalog or settings, or generate unbounded rows.
DENIED_FUNCTIONS = frozenset(
    {
        "glob",
        "getenv",
        "query",
        "query_table",
        "sniff_csv",
        "st_read",
        "current_setting",
        "getvariable",
        "generate_series",
        "range",
        "arrow_scan",
        "pandas_scan",
        "http_get",
        "http_post",
    }
)
DENIED_FUNCTION_PREFIXES = (
    "read_",
    "duckdb_",
    "pragma_",
    "sqlite_",
    "postgres_",
    "mysql_",
    "parquet_",
    "iceberg_",
    "delta_",
    "pg_",
)

# Statement and clause types that must never appear anywhere in the tree.
# Looked up by name so the guard keeps working across sqlglot versions that
# add or rename node classes.
_FORBIDDEN_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Merge",
    "Create",
    "Drop",
    "Alter",
    "TruncateTable",
    "Copy",
    "Pragma",
    "Attach",
    "Detach",
    "Install",
    "Set",
    "Use",
    "Command",
    "Into",
    "Transaction",
    "Commit",
    "Rollback",
    "Describe",
    "Show",
    "Summarize",
    "Grant",
    "Analyze",
    "LoadData",
    "Export",
    "Kill",
)
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    getattr(exp, name) for name in _FORBIDDEN_NODE_NAMES if hasattr(exp, name)
)


@dataclass(frozen=True)
class GuardedSQL:
    """SQL that passed every rule. Only :func:`guard` should construct this.

    Attributes:
        sql: Canonical statement shown to the user and stored in logs.
        probe_sql: The statement actually executed. When the guard injected or
            capped the limit it asks for one extra row, which lets the caller
            report truncation exactly without running a second query.
        limit: Maximum number of rows returned to the caller.
        tables: Allowlisted views the statement reads.
        limit_injected: True when the model wrote no ``LIMIT``.
        limit_capped: True when the model asked for more than ``max_rows``.
    """

    sql: str
    probe_sql: str
    limit: int
    tables: tuple[str, ...]
    limit_injected: bool
    limit_capped: bool


def _reject(rule: str, message: str) -> GuardRejected:
    """Build a rejection carrying a stable rule code for metrics and tests."""
    error = GuardRejected(detail=message)
    error.rule = rule  # type: ignore[attr-defined]
    return error


def guard(sql: str, *, max_rows: int) -> GuardedSQL:
    """Validate ``sql`` and return an executable, row-capped statement.

    Args:
        sql: Untrusted SQL, typically written by a language model.
        max_rows: Hard cap on rows returned.

    Raises:
        GuardRejected: With ``detail`` naming the rule that failed, suitable
            for feeding back to the model in a repair prompt.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise _reject("empty", "The SQL is empty.")
    if len(sql) > MAX_SQL_CHARS:
        raise _reject("too_long", f"The SQL is longer than {MAX_SQL_CHARS} characters.")
    if "\x00" in sql:
        raise _reject("syntax", "The SQL contains a NUL byte.")

    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except SqlglotError as exc:
        first_line = str(exc).splitlines()[0] if str(exc) else "parse error"
        raise _reject("syntax", f"The SQL could not be parsed: {first_line}") from exc

    if len(statements) != 1:
        raise _reject(
            "multiple_statements",
            f"Exactly one statement is allowed; found {len(statements)}.",
        )
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        raise _reject(
            "not_select",
            f"Only a single SELECT statement is allowed; found {type(tree).__name__.upper()}. "
            "Wrap set operations such as UNION in a subquery.",
        )

    _check_forbidden_nodes(tree)
    cte_names = _check_ctes(tree)
    tables = _check_tables(tree, cte_names)
    _check_functions(tree)

    requested = _requested_limit(tree)
    limit_injected = requested is None
    limit_capped = requested is not None and requested > max_rows
    effective = max_rows if (limit_injected or limit_capped) else requested
    display = tree.limit(effective)
    # Ask for one extra row only when we imposed the limit ourselves.
    probe = tree.limit(effective + 1) if (limit_injected or limit_capped) else display

    return GuardedSQL(
        sql=display.sql(dialect="duckdb", pretty=True, comments=False),
        probe_sql=probe.sql(dialect="duckdb", comments=False),
        limit=effective,
        tables=tuple(sorted(tables)),
        limit_injected=limit_injected,
        limit_capped=limit_capped,
    )


def _check_forbidden_nodes(tree: exp.Expression) -> None:
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise _reject(
                "forbidden_statement",
                f"{type(node).__name__.upper()} is not allowed; write a read-only SELECT.",
            )
        if isinstance(node, exp.Placeholder | exp.Parameter):
            raise _reject("parameter", "Query parameters are not allowed; inline the values.")


def _check_ctes(tree: exp.Expression) -> set[str]:
    """Validate CTE names and return them (lower-cased)."""
    for with_clause in tree.find_all(exp.With):
        if with_clause.args.get("recursive"):
            raise _reject("recursive_cte", "Recursive CTEs are not allowed.")
    names: set[str] = set()
    for cte in tree.find_all(exp.CTE):
        name = (cte.alias or "").lower()
        if not _IDENTIFIER.match(name):
            raise _reject("cte_name", f"CTE name {name!r} must be a simple lower-case identifier.")
        if name in RESERVED_NAMES or name.startswith(_RESERVED_PREFIXES):
            raise _reject("cte_name", f"CTE name {name!r} is reserved; choose another name.")
        names.add(name)
    return names


def _check_tables(tree: exp.Expression, cte_names: set[str]) -> set[str]:
    """Ensure every table reference is an allowlisted view or a local CTE."""
    used: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            # FROM read_csv(...), FROM range(...): a function used as a table.
            raise _reject(
                "table_function",
                "Table functions are not allowed; read only v_balls, v_matches and v_players.",
            )
        if table.db or table.catalog:
            raise _reject(
                "table_not_allowed",
                f"Qualified name {table.sql(dialect='duckdb')!r} is not allowed; "
                "use v_balls, v_matches or v_players without a schema.",
            )
        name = table.name.lower()
        if name in cte_names:
            continue
        if name not in ALLOWED_TABLES:
            raise _reject(
                "table_not_allowed",
                f"Table {table.name!r} is not allowed; use only v_balls, v_matches and v_players.",
            )
        used.add(name)
    return used


def _check_functions(tree: exp.Expression) -> None:
    for func in tree.find_all(exp.Func):
        name = (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).lower()
        if name in DENIED_FUNCTIONS or name.startswith(DENIED_FUNCTION_PREFIXES):
            raise _reject("function_denied", f"Function {name}() is not allowed.")


def _requested_limit(tree: exp.Select) -> int | None:
    """Return the model's LIMIT as an int, or ``None`` if absent or not a literal.

    A non-literal limit (``LIMIT 10%``, an expression, ``FETCH FIRST``) is
    treated as absent so that it is replaced by the hard cap.
    """
    node = tree.args.get("limit")
    if node is None:
        return None
    expression = getattr(node, "expression", None)
    if isinstance(expression, exp.Literal) and expression.is_int:
        return int(expression.name)
    return None
