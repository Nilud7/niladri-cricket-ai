"""Smoke tests for the command-line helpers people run before starting the app."""

from __future__ import annotations

from scripts import check_llm


def test_check_llm_passes_with_the_offline_provider(make_settings, capsys):
    assert check_llm.main([], settings=make_settings()) == 0
    assert "OK" in capsys.readouterr().out


def test_check_llm_explains_a_missing_gemini_model(make_settings, capsys):
    settings = make_settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="x" * 20, GEMINI_MODEL="")
    assert check_llm.main([], settings=settings) == 1
    out = capsys.readouterr().out
    assert "GEMINI_MODEL is not set" in out and "x" * 20 not in out
