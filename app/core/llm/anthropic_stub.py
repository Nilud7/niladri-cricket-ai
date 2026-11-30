"""Disabled placeholder for a paid provider.

The project rule is "free and open source only", so nothing here imports a
paid SDK or makes a request. The class exists to show where a paid provider
would plug in: implement :meth:`complete` against the provider's API, map its
errors to the typed errors in ``app/core/errors.py``, and the rest of the
application works unchanged because features only ever call ``generate()``.

Selecting ``LLM_PROVIDER=anthropic`` is safe: every call raises
:class:`ProviderDisabled`, and the adapter moves on to the fallback chain.
"""

from __future__ import annotations

from app.config import Settings
from app.core.errors import ProviderDisabled
from app.core.llm.base import LLMRequest, ProviderReply


class AnthropicStub:
    """Provider-shaped object that always refuses."""

    name = "anthropic"
    model = ""

    @classmethod
    def from_settings(cls, _settings: Settings) -> AnthropicStub:
        return cls()

    def complete(self, request: LLMRequest) -> ProviderReply:
        raise ProviderDisabled(
            detail="The Anthropic provider is a disabled stub. This project runs on free "
            "providers only; use LLM_PROVIDER=gemini or LLM_PROVIDER=ollama."
        )
