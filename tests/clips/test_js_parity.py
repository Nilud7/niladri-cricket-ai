"""The browser counter and the server validator must count identically.

Runs the real ``app/static/common.js`` under Node and compares its output with
``text_limits.py`` on a corpus that includes every special code point in the
normalisation tables. Skipped (not failed) when Node is not installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from app.config import REPO_ROOT
from app.core.validators import text_limits

NODE = shutil.which("node")
COMMON_JS = REPO_ROOT / "app" / "static" / "common.js"


def _expand(codes) -> list[int]:
    out: list[int] = []
    for code in codes:
        out.extend(range(code[0], code[1] + 1) if isinstance(code, tuple) else [code])
    return out


def corpus() -> list[str]:
    special = _expand(text_limits._WHITESPACE_CODES) + _expand(text_limits._INVISIBLE_CODES)
    samples = [f"a{chr(code)}b" for code in special]
    samples += [
        "",
        "   leading and trailing   ",
        "Rohan Mehta hits a six over long-on",
        "रोहन मेहता ने छक्का लगाया",
        "é composed by NFC",  # combining accent: two code points become one
        "emoji \U0001f3cf counts once",
        "zero​width and ﻿BOM",
        "zwj‍kept and zwnj‌kept",
        "tabs\t\tand\nnewlines\r\n",
    ]
    return samples


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_browser_and_server_count_the_same():
    samples = corpus()
    script = (
        f"const c = require({json.dumps(str(COMMON_JS))});"
        "const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "const out = input.map(t => [c.normalizeText(t), c.countChars(t)]);"
        "process.stdout.write(JSON.stringify(out));"
    )
    completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [NODE, "-e", script],
        input=json.dumps(samples),
        capture_output=True,
        text=True,
        # Node writes UTF-8; without this, Windows decodes with the locale
        # code page (cp1252) and fails on non-ASCII samples.
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    browser = json.loads(completed.stdout)
    for text, (js_normal, js_count) in zip(samples, browser, strict=True):
        assert js_normal == text_limits.normalize(text), repr(text)
        assert js_count == text_limits.length_of(text), repr(text)
