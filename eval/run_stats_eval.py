"""Run the stats golden set and report execution accuracy.

Run from the repository root::

    python -m eval.run_stats_eval                      # the configured provider
    python -m eval.run_stats_eval --provider ollama    # a specific provider
    python -m eval.run_stats_eval --limit 5            # the first five cases
    python -m eval.run_stats_eval --check-references   # no model: test the reference SQL only

For every case the runner asks the real pipeline (resolver, model, guard,
database), runs the hand-written reference query, and compares the two result
sets. It reports execution accuracy, how often the guard rejected the model's
SQL, how often a repair call was needed, model calls per question and latency.

Finished cases are cached on disk under ``eval/.cache``, so an interrupted run
(or one stopped by the daily quota) resumes where it left off. ``--no-cache``
forces everything to run again. Results are written to ``eval/results``.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from app.config import Settings
from app.core import db
from app.core.db import QueryResult
from app.core.errors import AppError, LLMRateLimited, LLMUnavailable
from app.core.logging import trace_scope
from app.core.prompts import read_front_matter
from app.core.validators.sql_guard import guard
from app.features.stats import service
from app.features.stats.answer import is_effectively_empty
from eval.common import (
    EVAL_DIR,
    QuotaExhausted,
    Throttle,
    cache_path,
    init_for_provider,
    percent,
    percentile,
    read_cache,
    seconds,
    timestamp,
    with_quota_retries,
    write_cache,
    write_report,
)
from eval.compare import results_match

GOLDEN_FILE = EVAL_DIR / "stats_golden.yaml"
EXPECTATIONS = ("ok", "no_data", "needs_clarification", "unanswerable", "refused")
# Any of these means "no data was returned", which is what a refusal needs.
# Prompts whose wording changes the generated SQL or the answer.
_CACHE_PROMPTS = (
    "stats/sql_system",
    "stats/sql_fewshot",
    "stats/sql_repair",
    "stats/answer_system",
)

_REFUSALS = {"unanswerable", "needs_clarification", "guard_rejected", "no_data", "invalid_input"}


def load_cases(path: Path = GOLDEN_FILE) -> list[dict[str, Any]]:
    """Read and validate the golden file.

    Raises:
        ValueError: If a case is malformed; the message names the case.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{path.name} has no cases")
    seen: set[str] = set()
    for case in cases:
        case_id = case.get("id")
        if not case_id or case_id in seen:
            raise ValueError(f"missing or duplicate case id: {case_id!r}")
        seen.add(case_id)
        if not case.get("question"):
            raise ValueError(f"{case_id}: question is required")
        if case.get("expect") not in EXPECTATIONS:
            raise ValueError(f"{case_id}: expect must be one of {EXPECTATIONS}")
        if case["expect"] in ("ok", "no_data") and not case.get("reference_sql"):
            raise ValueError(
                f"{case_id}: reference_sql is required when expect is {case['expect']}"
            )
    return cases


def run_reference(case: dict[str, Any], max_rows: int) -> QueryResult:
    """Execute a case's reference SQL through the same guard as model SQL."""
    return db.run_query(guard(case["reference_sql"], max_rows=max_rows))


def score(case: dict[str, Any], outcome: dict[str, Any], max_rows: int) -> tuple[bool, str]:
    """Decide whether the pipeline's outcome is right for this case."""
    expect, status = case["expect"], outcome["status"]
    if expect in ("ok", "no_data"):
        reference = run_reference(case, max_rows)
        # If the reference itself finds nothing in this database (for example
        # the player seed is missing), the right behaviour is "no data".
        if expect == "no_data" or is_effectively_empty(reference):
            return status == "no_data", f"expected no_data, got {status}"
        if status != "ok":
            return False, f"expected an answer, got {status}"
        return results_match(
            reference.columns,
            reference.rows,
            outcome["columns"],
            outcome["rows"],
            key_columns=case.get("key_columns"),
            ordered=bool(case.get("ordered", False)),
            tied_on=case.get("tied_on"),
        )
    if expect == "refused":
        return status in _REFUSALS, f"expected a refusal, got {status}"
    return status == expect, f"expected {expect}, got {status}"


def evaluate_case(case: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """Run one case through the live pipeline and score it."""
    with trace_scope() as trace:
        started = time.perf_counter()
        failure: AppError | None = None
        try:
            response = service.ask(case["question"], use_cache=False)
            outcome = {
                "status": response["status"],
                "columns": response["columns"],
                "rows": response["rows"],
                "sql": response["sql"],
                "error": None,
            }
        except LLMRateLimited:
            raise  # handled by the caller, which waits and retries the case
        except AppError as exc:
            failure = exc
            outcome = {
                "status": exc.code,
                "columns": [],
                "rows": [],
                "sql": "",
                "error": exc.detail or exc.message,
            }
        latency_ms = int((time.perf_counter() - started) * 1000)
        # A provider outage says nothing about the model's accuracy: such a
        # case is reported as not scored, is not cached, and is retried on the
        # next run.
        unscored = isinstance(failure, LLMUnavailable)
        passed, reason = score(case, outcome, settings.max_rows)
        if unscored:
            passed, reason = False, "not scored: the provider was unavailable"
        return {
            "id": case["id"],
            "category": case.get("category", "other"),
            "question": case["question"],
            "expect": case["expect"],
            "status": outcome["status"],
            "passed": passed,
            "unscored": unscored,
            "reason": "match" if passed else reason,
            "sql": outcome["sql"],
            "error": outcome["error"],
            "llm_calls": trace.llm_calls,
            "llm_attempts": trace.llm_attempts,
            "repairs": trace.counters.get("repairs", 0),
            "guard_rejections": trace.counters.get("guard_rejections", 0),
            "query_errors": trace.counters.get("query_errors", 0),
            "latency_ms": latency_ms,
        }


def summarise(records: list[dict[str, Any]], settings: Settings) -> tuple[dict[str, Any], str]:
    """Aggregate case records into the metrics the README reports."""
    provider = settings.llm_provider
    model = settings.model_for(provider) or "n/a"
    unscored = [r for r in records if r.get("unscored")]
    records = [r for r in records if not r.get("unscored")]
    total = len(records)
    passed = sum(1 for r in records if r["passed"])
    # Cases settled by the resolver never reach the model or the guard.
    reached_model = [r for r in records if r["llm_calls"] > 0]
    guard_hit = sum(1 for r in reached_model if r["guard_rejections"] > 0)
    repaired = sum(1 for r in reached_model if r["repairs"] > 0)
    latencies = [float(r["latency_ms"]) for r in reached_model]
    average_calls = sum(r["llm_calls"] for r in records) / total if total else 0.0

    by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_category[record["category"]].append(record)

    metrics = {
        "provider": provider,
        "model": model,
        "database_version": db.db_version(),
        "run_at": timestamp(),
        "cases": total,
        "passed": passed,
        "not_scored_provider_unavailable": len(unscored),
        "execution_accuracy": round(passed / total, 4) if total else None,
        "guard_rejection_rate": round(guard_hit / len(reached_model), 4) if reached_model else None,
        "repair_rate": round(repaired / len(reached_model), 4) if reached_model else None,
        "avg_llm_calls": round(average_calls, 2),
        "latency_p50_ms": percentile(latencies, 0.50),
        "latency_p95_ms": percentile(latencies, 0.95),
    }

    lines = [
        f"### Stats golden set: {provider} ({model})",
        "",
        f"Run at {metrics['run_at']} against database version `{metrics['database_version']}`.",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Execution accuracy | {percent(passed, total)} |",
        f"| Not scored (provider unavailable; rerun to retry) | {len(unscored)} |",
        f"| Guard rejection rate | {percent(guard_hit, len(reached_model))} |",
        f"| Repair rate | {percent(repaired, len(reached_model))} |",
        f"| Average model calls per question | {average_calls:.2f} |",
        f"| Latency p50 / p95 | {seconds(metrics['latency_p50_ms'])} / "
        f"{seconds(metrics['latency_p95_ms'])} |",
        "",
        "| Category | Passed |",
        "| --- | --- |",
    ]
    for category in sorted(by_category):
        group = by_category[category]
        lines.append(
            f"| {category} | {percent(sum(1 for r in group if r['passed']), len(group))} |"
        )
    failures = [r for r in records if not r["passed"]]
    lines += ["", f"Failed cases: {len(failures)}", ""]
    lines += [f"- `{r['id']}`: {r['reason']}" for r in failures]
    if unscored:
        lines += ["", "Not scored, retried on the next run:", ""]
        lines += [f"- `{r['id']}`" for r in unscored]
    return {"metrics": metrics, "cases": records + unscored}, "\n".join(lines) + "\n"


def check_references(cases: list[dict[str, Any]], settings: Settings) -> int:
    """Run every reference query without any model. Returns the failure count."""
    failures = 0
    for case in cases:
        if not case.get("reference_sql"):
            continue
        try:
            result = run_reference(case, settings.max_rows)
        except AppError as exc:
            failures += 1
            print(f"  FAIL {case['id']}: {exc.detail or exc.message}")
            continue
        missing = [key for key in case.get("key_columns", []) if key not in result.columns]
        if missing:
            failures += 1
            print(f"  FAIL {case['id']}: key column(s) not returned: {', '.join(missing)}")
            continue
        note = " (no matching data in this database)" if is_effectively_empty(result) else ""
        print(f"  ok   {case['id']}: {len(result.rows)} row(s){note}")
    return failures


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--provider", help="gemini, ollama or fake (default: LLM_PROVIDER)")
    parser.add_argument("--cases", type=Path, default=GOLDEN_FILE)
    parser.add_argument("--limit", type=int, help="run only the first N cases")
    parser.add_argument(
        "--rpm", type=float, default=8.0, help="model calls per minute to stay under"
    )
    parser.add_argument("--no-cache", action="store_true", help="ignore cached case results")
    parser.add_argument(
        "--check-references",
        action="store_true",
        help="validate the reference SQL against the database; no model is called",
    )
    args = parser.parse_args(argv)

    settings = init_for_provider(args.provider)
    try:
        cases = load_cases(args.cases)[: args.limit]
        if args.check_references:
            print(f"Checking {len(cases)} cases against database {db.db_version()}")
            failures = check_references(cases, settings)
            print(f"{failures} reference quer{'y' if failures == 1 else 'ies'} failed")
            return 1 if failures else 0

        provider, model = settings.llm_provider, settings.model_for(settings.llm_provider)
        print(
            f"Provider {provider} / {model or 'n/a'}; {len(cases)} cases; "
            f"at most {args.rpm:g} model calls a minute"
        )
        throttle = Throttle(args.rpm)
        # Editing a prompt must invalidate cached answers produced by the old one.
        prompt_versions = ",".join(
            f"{name}={read_front_matter(name)['version']}" for name in _CACHE_PROMPTS
        )
        records: list[dict[str, Any]] = []
        stopped_early = False
        for number, case in enumerate(cases, start=1):
            path = cache_path(
                "stats", provider, model, db.db_version(), case["id"], case["question"],
                str(case.get("reference_sql", "")), str(case.get("tied_on", "")),
                prompt_versions,
            )  # fmt: skip
            record = None if args.no_cache else read_cache(path)
            source = "cached"
            if record is None:
                throttle.start()
                try:
                    record = with_quota_retries(lambda case=case: evaluate_case(case, settings))
                except QuotaExhausted as exc:
                    print(f"Stopping: the provider's quota is exhausted ({exc}).")
                    print("Run the same command again later; finished cases are cached.")
                    stopped_early = True
                    break
                if not record.get("unscored"):
                    write_cache(path, record)
                throttle.settle(record["llm_calls"])
                source = f"{record['latency_ms']} ms"
            records.append(record)
            mark = "SKIP" if record.get("unscored") else ("PASS" if record["passed"] else "FAIL")
            print(
                f"  [{number:>2}/{len(cases)}] {mark} {record['id']} ({source}) {record['reason']}"
            )

        if not records:
            return 1
        payload, markdown = summarise(records, settings)
        json_path, markdown_path = write_report(f"stats_{provider}", payload, markdown)
        print("\n" + markdown)
        print(f"Saved {json_path} and {markdown_path}")
        return 2 if stopped_early else 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
