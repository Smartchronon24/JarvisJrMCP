"""Switch the LLM provider and model, the one command for changing either.

Run from the project root:

    python -m scripts.set_llm openai gpt-6-luna
    python -m scripts.set_llm openrouter openai/gpt-6-luna
    python -m scripts.set_llm openrouter some-vendor/some-model --role worker
    python -m scripts.set_llm --show

The choice is saved to data/llm_config.json, which takes priority over environment
variables. The previous file is kept as data/llm_config.backup.json. Key values are
never printed.
"""

from __future__ import annotations

import argparse
import shutil

from app.llm.config import (
    CONFIG_FILE,
    MODEL_ROLES,
    get_model_config,
    provider_requires_api_key,
    set_model_config,
    supported_providers,
)
from app.llm.credentials import get_provider_api_key


def show() -> None:
    for role in MODEL_ROLES:
        config = get_model_config(role)
        print(f"  {role:9} {config.provider} / {config.model}")
    for provider in sorted({get_model_config(role).provider for role in MODEL_ROLES}):
        if provider_requires_api_key(provider):
            state = "found" if get_provider_api_key(provider) else "NOT FOUND"
            print(f"  {provider.upper()}_API_KEY: {state}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Switch the LLM provider and model.")
    parser.add_argument("provider", nargs="?", choices=supported_providers())
    parser.add_argument("model", nargs="?")
    parser.add_argument("--role", action="append", choices=MODEL_ROLES, help="Only change this role. Repeatable.")
    parser.add_argument("--show", action="store_true", help="Show the current settings and exit.")
    args = parser.parse_args()

    if not args.show:
        if not args.provider or not args.model:
            parser.error("provide a provider and a model, or use --show")
        if CONFIG_FILE.exists():
            shutil.copy2(CONFIG_FILE, CONFIG_FILE.with_name("llm_config.backup.json"))
        for role in args.role or MODEL_ROLES:
            set_model_config(role, provider=args.provider, model=args.model)
    show()


if __name__ == "__main__":
    main()
