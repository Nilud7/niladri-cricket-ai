"""Run the clip cases and report the checks a machine can make.

Run from the repository root::

    python -m eval.run_clips_eval                       # the configured provider
    python -m eval.run_clips_eval --provider ollama
    python -m eval.run_clips_eval --limit 4
    python -m eval.run_clips_eval --score-rubric eval/results/clips_rubric_gemini.csv
    python -m eval.run_clips_eval --review-stats        # how editors treated real drafts

Automated checks per draft: the language was detected correctly, every item
is within its limit or marked ``needs_edit``, and no Devanagari reached the
English output. The runner also counts grounding warnings, repair rounds,
model calls and latency.

Whether the copy is *good* needs a person. The runner writes a rubric file
(one row per draft) with empty columns for factual accuracy, tone and
usefulness, each scored 1 to 5. Fill it in, then pass it to ``--score-rubric``.
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from app.config import Settings
from app.core import db
from app.core.errors import AppError, LLMRateLimited, LLMUnavailable
from app.core.logging import trace_scope
from app.core.validators.text_limits import length_of
from app.features.clips import service
from app.features.clips.language import contains_devanagari
from eval.common import (
    EVAL_DIR,
    RESULTS_DIR,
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

CASES_FILE = EVAL_DIR / "clips_cases.yaml"
RUBRIC_SCORES = ("factual_accuracy", "tone", "usefulness")
RUBRIC_COLUMNS = (
    "case_id", "basis", "language", "clip_text", "english_gloss",
    "headline", "description", "caption", "automatic_warnings",
    *RUBRIC_SCORES, "notes",
)  # fmt: skip
_GROUPS = ("headlines", "descriptions", "captions")


def load_cases(path: Path = CASES_FILE) -> list[dict[str, Any]]:
    """Read and validate the cases file."""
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
        if case.get("expected_language") not in ("hi", "en"):
            raise ValueError(f"{case_id}: expected_language must be hi or en")
        if not isinstance(case.get("payload"), dict) or not case["payload"].get("clip_text"):
            raise ValueError(f"{case_id}: payload.clip_text is required")
    return cases


def check_draft(case: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    """Apply the automated checks to one draft.

    The limit check recounts every text here instead of trusting the ``ok``
    flag the service returned, so a bug in the service cannot hide itself.
    """
    items = [item for group in _GROUPS for item in response.get(group, [])]
    within_limit = [length_of(item["text"]) <= item["max"] for item in items]
    # An item is acceptable when it fits, or when it is honestly flagged.
    limit_respected = [
        fits or item["status"] == "needs_edit"
        for fits, item in zip(within_limit, items, strict=True)
    ]
    # A flag must never be missing: "ok" on an over-length item is a failure.
    mislabelled = [
        item["id"]
        for fits, item in zip(within_limit, items, strict=True)
        if item["ok"] and not fits
    ]
    devanagari = [item["id"] for item in items if contains_devanagari(item["text"])]
    names = response.get("canonical_names", [])
    language_ok = response.get("language") == case["expected_language"]
    gloss_ok = case["expected_language"] != "hi" or bool(response.get("gloss"))
    passed = (
        len(items) == 9
        and all(limit_respected)
        and not mislabelled
        and not devanagari
        and language_ok
        and gloss_ok
    )
    return {
        "passed": passed,
        "items": len(items),
        "items_within_limit": sum(within_limit),
        "items_needs_edit": sum(1 for item in items if item["status"] == "needs_edit"),
        "items_with_devanagari": devanagari,
        "mislabelled_items": mislabelled,
        "language": response.get("language"),
        "language_ok": language_ok,
        "gloss_ok": gloss_ok,
        "grounding_warnings": sum(len(item["warnings"]) for item in items),
        "names_total": len(names),
        "names_matched": sum(1 for name in names if name.get("matched")),
        "first": {
            group: (response[group][0]["text"] if response.get(group) else "") for group in _GROUPS
        },
        # Shown in the rubric so the scorer can compare output with input.
        "clip_text": case["payload"]["clip_text"],
        "gloss": response.get("gloss") or "",
        "first_warnings": "; ".join(
            warning
            for group in _GROUPS
            for warning in (response[group][0]["warnings"] if response.get(group) else [])
        ),
    }


def evaluate_case(case: dict[str, Any]) -> dict[str, Any]:
    """Draft one case through the live pipeline and check the result."""
    with trace_scope() as trace:
        started = time.perf_counter()
        base = {
            "id": case["id"],
            "basis": case.get("basis", ""),
            "expected_language": case["expected_language"],
        }
        try:
            response = service.draft(dict(case["payload"]))
        except LLMRateLimited:
            raise  # the caller waits and retries
        except AppError as exc:
            return {
                **base,
                "passed": False,
                # An outage is not a quality result: not scored, not cached.
                "unscored": isinstance(exc, LLMUnavailable),
                "error": f"{exc.code}: {exc.detail or exc.message}",
                "llm_calls": trace.llm_calls,
                "repair_rounds": trace.counters.get("repair_rounds", 0),
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }
        return {
            **base,
            **check_draft(case, response),
            "error": None,
            "llm_calls": trace.llm_calls,
            "repair_rounds": trace.counters.get("repair_rounds", 0),
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }


def summarise(records: list[dict[str, Any]], settings: Settings) -> tuple[dict[str, Any], str]:
    """Aggregate case records into the metrics the README reports."""
    provider = settings.llm_provider
    model = settings.model_for(provider) or "n/a"
    unscored = [r for r in records if r.get("unscored")]
    records = [r for r in records if not r.get("unscored")]
    drafted = [r for r in records if not r.get("error")]
    items = sum(r["items"] for r in drafted)
    within = sum(r["items_within_limit"] for r in drafted)
    flagged = sum(r["items_needs_edit"] for r in drafted)
    with_devanagari = sum(len(r["items_with_devanagari"]) for r in drafted)
    mislabelled = sum(len(r["mislabelled_items"]) for r in drafted)
    repaired = sum(1 for r in drafted if r["repair_rounds"] > 0)
    hindi = [r for r in drafted if r["expected_language"] == "hi"]
    latencies = [float(r["latency_ms"]) for r in drafted]
    warnings_per_draft = (
        sum(r["grounding_warnings"] for r in drafted) / len(drafted) if drafted else 0.0
    )
    average_calls = sum(r["llm_calls"] for r in records) / len(records) if records else 0.0

    metrics = {
        "provider": provider,
        "model": model,
        "run_at": timestamp(),
        "cases": len(records),
        "cases_passed": sum(1 for r in records if r["passed"]),
        "not_scored_provider_unavailable": len(unscored),
        "cases_failed_to_draft": len(records) - len(drafted),
        "items": items,
        "items_within_limit": within,
        "items_needs_edit": flagged,
        "items_over_limit_but_marked_ok": mislabelled,
        "items_with_devanagari": with_devanagari,
        "language_detected_correctly": sum(1 for r in drafted if r["language_ok"]),
        # Synthetic cases use invented players, who rightly match nobody.
        "hindi_names_matched": sum(r["names_matched"] for r in hindi if r["basis"] == "real"),
        "hindi_names_total": sum(r["names_total"] for r in hindi if r["basis"] == "real"),
        "avg_grounding_warnings_per_draft": round(warnings_per_draft, 2),
        "repair_rate": round(repaired / len(drafted), 4) if drafted else None,
        "avg_llm_calls": round(average_calls, 2),
        "latency_p50_ms": percentile(latencies, 0.50),
        "latency_p95_ms": percentile(latencies, 0.95),
    }
    lines = [
        f"### Clip cases: {provider} ({model})",
        "",
        f"Run at {metrics['run_at']}.",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Drafts passing every automated check | "
        f"{percent(metrics['cases_passed'], len(records))} |",
        f"| Not scored (provider unavailable; rerun to retry) | {len(unscored)} |",
        f"| Items within their limit | {percent(within, items)} |",
        f"| Items marked needs_edit | {percent(flagged, items)} |",
        f"| Items over the limit but marked ok (must be 0) | {mislabelled} |",
        f"| Items containing Devanagari (must be 0) | {with_devanagari} |",
        f"| Language detected correctly | "
        f"{percent(metrics['language_detected_correctly'], len(drafted))} |",
        f"| Names matched to a known player (real Hindi cases) | "
        f"{percent(metrics['hindi_names_matched'], metrics['hindi_names_total'])} |",
        f"| Grounding warnings per draft | {warnings_per_draft:.2f} |",
        f"| Drafts needing a repair round | {percent(repaired, len(drafted))} |",
        f"| Average model calls per draft | {average_calls:.2f} |",
        f"| Latency p50 / p95 | {seconds(metrics['latency_p50_ms'])} / "
        f"{seconds(metrics['latency_p95_ms'])} |",
        "",
    ]
    failures = [r for r in records if not r["passed"]]
    lines.append(f"Failed drafts: {len(failures)}")
    lines.append("")
    for record in failures:
        reason = record.get("error") or ", ".join(
            name
            for name, bad in (
                ("wrong language", not record["language_ok"]),
                ("missing gloss", not record["gloss_ok"]),
                ("Devanagari in output", bool(record["items_with_devanagari"])),
                ("over limit but marked ok", bool(record["mislabelled_items"])),
                ("wrong number of items", record["items"] != 9),
            )
            if bad
        )
        lines.append(f"- `{record['id']}`: {reason}")
    if unscored:
        lines += ["", "Not scored, retried on the next run:", ""]
        lines += [f"- `{r['id']}`" for r in unscored]
    return {"metrics": metrics, "cases": records + unscored}, "\n".join(lines) + "\n"


def write_rubric(records: list[dict[str, Any]], provider: str) -> Path:
    """Write the manual scoring sheet: one row per draft, scores left blank."""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"clips_rubric_{provider}.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=RUBRIC_COLUMNS)
        writer.writeheader()
        for record in records:
            if record.get("error"):
                continue
            first = record["first"]
            writer.writerow(
                {
                    "case_id": record["id"],
                    "basis": record["basis"],
                    "language": record["language"],
                    "clip_text": record.get("clip_text", ""),
                    "english_gloss": record.get("gloss", ""),
                    "headline": first["headlines"],
                    "description": first["descriptions"],
                    "caption": first["captions"],
                    "automatic_warnings": record.get("first_warnings", ""),
                }
            )
    return path


def score_rubric(path: Path) -> int:
    """Average the 1-to-5 scores in a filled-in rubric file."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    totals = {name: [] for name in RUBRIC_SCORES}
    for row in rows:
        for name in RUBRIC_SCORES:
            raw = (row.get(name) or "").strip()
            if not raw:
                continue
            try:
                value = float(raw)
            except ValueError:
                print(f"{row.get('case_id')}: {name}={raw!r} is not a number")
                return 1
            if not 1 <= value <= 5:
                print(f"{row.get('case_id')}: {name} must be between 1 and 5")
                return 1
            totals[name].append(value)
    print(f"Rubric: {path} ({len(rows)} drafts)")
    for name, values in totals.items():
        if values:
            print(
                f"  {name:17} {sum(values) / len(values):.2f} / 5  (scored on {len(values)} drafts)"
            )
        else:
            print(f"  {name:17} not scored yet")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--provider", help="gemini, ollama or fake (default: LLM_PROVIDER)")
    parser.add_argument("--cases", type=Path, default=CASES_FILE)
    parser.add_argument("--limit", type=int, help="run only the first N cases")
    parser.add_argument(
        "--rpm", type=float, default=8.0, help="model calls per minute to stay under"
    )
    parser.add_argument("--no-cache", action="store_true", help="ignore cached case results")
    parser.add_argument(
        "--score-rubric", type=Path, help="average a filled-in rubric file and exit"
    )
    parser.add_argument(
        "--review-stats",
        action="store_true",
        help="print how editors treated drafts in the app (approved, edited, rejected) and exit",
    )
    args = parser.parse_args(argv)

    if args.score_rubric:
        return score_rubric(args.score_rubric)

    settings = init_for_provider(args.provider)
    try:
        if args.review_stats:
            for name, count in service.review_stats().items():
                print(f"  {name:20} {count}")
            return 0

        cases = load_cases(args.cases)[: args.limit]
        provider, model = settings.llm_provider, settings.model_for(settings.llm_provider)
        print(
            f"Provider {provider} / {model or 'n/a'}; {len(cases)} cases; "
            f"at most {args.rpm:g} model calls a minute"
        )
        throttle = Throttle(args.rpm)
        records: list[dict[str, Any]] = []
        stopped_early = False
        for number, case in enumerate(cases, start=1):
            path = cache_path("clips", provider, model, case["id"], str(case["payload"]))
            record = None if args.no_cache else read_cache(path)
            source = "cached"
            if record is None:
                throttle.start()
                try:
                    record = with_quota_retries(lambda case=case: evaluate_case(case))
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
                f"  [{number:>2}/{len(cases)}] {mark} {record['id']} ({source}) "
                f"{record.get('error') or ''}"
            )

        if not records:
            return 1
        payload, markdown = summarise(records, settings)
        json_path, markdown_path = write_report(f"clips_{provider}", payload, markdown)
        rubric_path = write_rubric(records, provider)
        print("\n" + markdown)
        print(f"Saved {json_path} and {markdown_path}")
        print(f"Score the drafts by hand in {rubric_path}, then run:")
        print(f"  python -m eval.run_clips_eval --score-rubric {rubric_path}")
        return 2 if stopped_early else 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
