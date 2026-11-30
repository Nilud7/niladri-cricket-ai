"""Guards on the deployment files: free plan, no secrets, valid settings."""

from __future__ import annotations

import yaml

from app.config import REPO_ROOT, load_settings

BLUEPRINT = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))
SERVICE = BLUEPRINT["services"][0]
ENV = {item["key"]: item for item in SERVICE["envVars"]}


def test_render_uses_the_free_plan():
    # Without an explicit plan, Render creates a paid instance.
    assert SERVICE["plan"] == "free"
    assert SERVICE["runtime"] == "docker"
    assert SERVICE["healthCheckPath"] == "/healthz"


def test_secrets_are_prompted_for_not_written_down():
    key = ENV["GEMINI_API_KEY"]
    assert key.get("sync") is False
    assert "value" not in key
    for name, item in ENV.items():
        if "KEY" in name or "SECRET" in name or "TOKEN" in name:
            assert "value" not in item, name


def test_blueprint_values_are_valid_settings():
    values = {name: str(item["value"]) for name, item in ENV.items() if "value" in item}
    settings = load_settings({**values, "GEMINI_API_KEY": "x" * 20})
    assert settings.provider_chain == ("gemini",)
    assert settings.db_memory_limit_mb <= 256  # leaves room in 512 MB


def test_container_listens_on_the_port_the_host_provides():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "${PORT:-7860}" in dockerfile
    assert "ARG BAKE_DB=1" in dockerfile
