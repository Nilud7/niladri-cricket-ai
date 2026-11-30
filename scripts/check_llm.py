"""Check that the configured language model works, before starting the app.

Run from the repository root::

    python -m scripts.check_llm                 # test the configured provider chain
    python -m scripts.check_llm --provider ollama
    python -m scripts.check_llm --list          # list the model names you can use

It sends one tiny request through the same ``generate()`` function the app
uses and prints either the reply or the exact problem with a suggested fix.
The request asks for JSON, so structured output is exercised too.

One model call is spent per provider tested. Your API key is never printed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from pydantic import BaseModel

from app import runtime
from app.config import Settings, get_settings
from app.core import llm
from app.core.errors import LLMError

_SYSTEM = "You are a connectivity check. Reply with JSON only."
_USER = '{"task": "Return the word ok in the status field and 4 in the answer field."}'


class _Ping(BaseModel):
    status: str
    answer: int


def _list_models(provider_name: str) -> int:
    provider = llm.get_client().provider(provider_name)
    lister = getattr(provider, "list_models", None)
    if lister is None:
        print(f"{provider_name}: this provider cannot list models.")
        return 1
    try:
        names = lister()
    except LLMError as exc:
        print(f"{provider_name}: could not list models. {exc.detail or exc.message}")
        return 1
    print(f"{provider_name}: {len(names)} model(s) available to you")
    for name in names:
        print(f"  {name}")
    return 0


def _check(provider_name: str) -> bool:
    settings = runtime.settings()
    model = settings.model_for(provider_name) or "(no model configured)"
    print(f"\n{provider_name} / {model}")
    try:
        result = llm.generate(
            _SYSTEM, _USER, json_schema=_Ping, max_tokens=64, provider=provider_name
        )
    except LLMError as exc:
        print(f"  FAILED [{exc.code}] {exc.message}")
        if exc.detail:
            print(f"  detail: {exc.detail}")
        return False
    print(f"  OK in {result.latency_ms} ms, {result.attempts} attempt(s)")
    print(f"  model reported: {result.model}")
    print(f"  parsed reply  : {result.parsed}")
    if result.usage:
        print(f"  token usage   : {result.usage}")
    return True


def main(argv: Sequence[str] | None = None, *, settings: Settings | None = None) -> int:
    """Entry point. ``settings`` lets tests run the check without a ``.env``."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--provider", help="test only this provider (gemini, ollama, fake)")
    parser.add_argument("--list", action="store_true", help="list available model names")
    args = parser.parse_args(argv)

    settings = runtime.init(settings or get_settings(), configure_logs=False)
    providers = [args.provider] if args.provider else list(settings.provider_chain)
    print(f"Configured chain: {' -> '.join(settings.provider_chain)}")

    if args.list:
        return max(_list_models(name) for name in providers)

    results = {name: _check(name) for name in providers}
    working = [name for name, ok in results.items() if ok]
    print()
    if not working:
        print("No provider is working. Fix one of the problems above, then run this again.")
        return 1
    if not results[providers[0]]:
        print(
            f"The primary provider ({providers[0]}) is failing; the app will fall back to "
            f"{working[0]}."
        )
    else:
        print("The language model is ready. Start the app with: make run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
