"""Keeping other websites out now ships with the package."""

from jarvismcp.dashboard.local import LOCAL_HOSTS, LocalOnlyMiddleware

__all__ = ["LOCAL_HOSTS", "LocalOnlyMiddleware"]
