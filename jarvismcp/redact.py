"""Keep credentials out of logs."""

from __future__ import annotations

from typing import Any, Mapping


def redact_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """Remove credential-like values before logging or displaying payloads."""
    sensitive = ("token", "secret", "password", "api_key", "authorization")
    return {
        str(key): ("[REDACTED]" if any(part in str(key).lower() for part in sensitive) else item)
        for key, item in value.items()
    }
