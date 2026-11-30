"""Generate the value catalog that tells the model which exact values exist.

Run from the repository root after building the database::

    python -m scripts.build_value_catalog

It reads distinct values (team names, wicket kinds, bowling styles, years)
from the database, renders ``prompts/stats/catalog_template.md`` with them and
writes ``prompts/_generated/value_catalog.md``. The generated file records the
database version it was built from, so the app can warn when it goes stale.

Re-run it whenever the database or the player seed changes.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from app import runtime
from app.config import get_settings
from app.core import db
from app.core.errors import AppError
from app.core.prompts import PromptError
from app.features.stats.catalog import CATALOG_PROMPT, render_catalog_file


def write_catalog(output: Path | None = None) -> Path:
    """Render the catalog for the configured database and write it to disk."""
    settings = runtime.settings()
    target = output or settings.prompts_dir / f"{CATALOG_PROMPT}.md"
    content = render_catalog_file(db.get_db())
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--output", type=Path, default=None, help="write somewhere else")
    args = parser.parse_args(argv)

    runtime.init(get_settings(), configure_logs=False)
    try:
        target = write_catalog(args.output)
        version = db.db_version()
    except (AppError, PromptError) as exc:
        detail = getattr(exc, "detail", None) or ""
        print(f"ERROR: {exc} {detail}".strip())
        return 1
    finally:
        db.close()
    print(f"Wrote {target} for database version {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
