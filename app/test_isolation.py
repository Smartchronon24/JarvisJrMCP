"""Tests must never use the real chat and usage databases."""

from pathlib import Path

from app.bookkeeping.service import bookkeeping_service

ROOT = Path(__file__).resolve().parent.parent


def test_the_root_safety_fixture_is_active(request):
    # A pyproject.toml in a subfolder can move pytest's root and silently drop conftest.py.
    assert request.config.rootpath == ROOT
    assert ROOT / "data" not in Path(bookkeeping_service.db_path).resolve().parents
