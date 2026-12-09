from __future__ import annotations

import os
import json
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

from config.settings import LLM_MODEL, LLM_PROVIDER
from app.llm.base import LLMProvider


@dataclass
class ModelConfig:
    provider: str
    model: str


MODEL_ROLES = ("default", "router", "planner", "worker", "selector")

# name -> (module, class, needs an API key). Adding a provider only takes an entry here.
_PROVIDERS: dict[str, tuple[str, str, bool]] = {
    "openai": ("app.llm.openai", "OpenAIProvider", True),
    "openrouter": ("app.llm.openai", "OpenRouterProvider", True),
    "ollama": ("app.llm.ollama", "OllamaProvider", False),
    "gemini": ("app.llm.gemini", "GeminiProvider", True),
    "anthropic": ("app.llm.anthropic", "AnthropicProvider", True),
}
_PROVIDER_ALIASES = {"gpt": "openai", "claude": "anthropic"}


# What the settings page offers first when a provider is chosen.
_DEFAULT_MODELS = {"openai": "gpt-6-luna", "openrouter": "openai/gpt-6-luna"}


def provider_default_model(provider: str) -> str:
    return _DEFAULT_MODELS.get(provider, "")


def supported_providers() -> tuple[str, ...]:
    return tuple(_PROVIDERS)


def provider_requires_api_key(name: str) -> bool:
    return _PROVIDERS[_canonical_provider(name)][2]


def _canonical_provider(name: str) -> str:
    provider = name.strip().lower()
    return _PROVIDER_ALIASES.get(provider, provider)


def _role_from_env(role: str, *inherit_from: str) -> ModelConfig:
    """A role's environment override, then the roles it inherits from, then the defaults."""

    def lookup(field: str, fallback: str) -> str:
        for name in (role, *inherit_from):
            value = os.environ.get(f"JARVIS_{name.upper()}_{field}")
            if value:
                return value
        return fallback

    return ModelConfig(provider=lookup("PROVIDER", LLM_PROVIDER), model=lookup("MODEL", LLM_MODEL))


_MODEL_CONFIGS: dict[str, ModelConfig] = {
    "router": _role_from_env("router"),
    "planner": _role_from_env("planner"),
    "worker": _role_from_env("worker"),
    # selector: narrows discovered candidates to the Worker's final toolset. It follows
    # the worker unless overridden, which suits a cheaper model for this simple task.
    "selector": _role_from_env("selector", "worker"),
    "default": _role_from_env("default"),
}

CONFIG_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "llm_config.json"


def _load_persisted_configs() -> None:
    if not CONFIG_FILE.exists():
        return
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for role in MODEL_ROLES:
        value = data.get(role)
        if isinstance(value, dict) and isinstance(value.get("provider"), str) and isinstance(value.get("model"), str):
            if value["provider"].strip() and value["model"].strip():
                _MODEL_CONFIGS[role] = ModelConfig(
                    provider=value["provider"].strip().lower(),
                    model=value["model"].strip(),
                )


def _persist_configs() -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = CONFIG_FILE.with_suffix(".tmp")
    temporary_file.write_text(
        json.dumps({role: vars(config) for role, config in _MODEL_CONFIGS.items()}, indent=2),
        encoding="utf-8",
    )
    temporary_file.replace(CONFIG_FILE)


_load_persisted_configs()


def get_model_config(role: str) -> ModelConfig:
    """Return a copy so callers cannot mutate the shared configuration accidentally."""
    config = _MODEL_CONFIGS.get(role, _MODEL_CONFIGS["default"])
    return ModelConfig(provider=config.provider, model=config.model)


def set_model_config(role: str, *, provider: str, model: str) -> ModelConfig:
    """Update and persist a role configuration for subsequent requests."""
    if role not in MODEL_ROLES:
        raise ValueError(f"Unknown role '{role}'")
    if _canonical_provider(provider) not in _PROVIDERS:
        raise ValueError(f"Unsupported provider. Choose one of: {', '.join(_PROVIDERS)}.")
    if not model.strip():
        raise ValueError("model must not be empty")
    _MODEL_CONFIGS[role] = ModelConfig(provider=_canonical_provider(provider), model=model.strip())
    _persist_configs()
    return get_model_config(role)


def get_provider(name: str) -> LLMProvider:
    """
    Create the configured provider without exposing provider SDKs to the agents.

    DO NOT add automatic fallback chains between providers here: a failure should
    surface, never silently move a request to a different service or bill.
    """
    entry = _PROVIDERS.get(_canonical_provider(name))
    if entry is None:
        raise ValueError(
            f"Unsupported LLM provider: '{name}'. Supported providers: {', '.join(_PROVIDERS)}."
        )
    module_name, class_name, _ = entry
    return getattr(import_module(module_name), class_name)()
