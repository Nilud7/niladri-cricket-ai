"""The committed fixture files must match what the generator produces.

If someone edits ``make_fixtures.py`` without regenerating the JSON (or edits
the JSON by hand), the tests would silently run against data nobody can
reproduce. This test catches that drift.
"""

from __future__ import annotations

import json

from tests.fixtures.make_fixtures import MATCH_DIR, build_all, render


def test_committed_fixture_files_match_the_generator():
    expected = build_all()
    on_disk = sorted(p.name for p in MATCH_DIR.glob("*.json"))
    assert on_disk == sorted(expected), "fixture files differ from build_all(); regenerate them"
    for file_name, match in expected.items():
        committed = (MATCH_DIR / file_name).read_text(encoding="utf-8")
        assert committed == render(match), f"{file_name} is stale: run tests/fixtures/make_fixtures.py"


def test_fixtures_use_the_cricsheet_shape():
    for path in MATCH_DIR.glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["meta"]["data_version"]
        assert {"info", "innings"} <= data.keys()
        assert data["info"]["match_type"] == "T20"
        assert "registry" in data["info"]
