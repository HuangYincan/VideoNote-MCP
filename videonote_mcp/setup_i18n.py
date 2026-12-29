"""Display strings for the setup wizard. Persisted settings always use their original IDs."""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from importlib.resources import files

_language = ContextVar("setup_language", default="zh")


def default_language() -> str:
    return "en" if os.getenv("VIDEONOTE_UI_LANG", "").strip().lower() == "en" else "zh"


@contextmanager
def setup_language(language: str):
    """Scope the choice to one wizard, including its asyncio.to_thread workers."""
    token = _language.set(language)
    try:
        yield
    finally:
        _language.reset(token)


@lru_cache(maxsize=1)
def _english() -> dict[str, str]:
    resource = files("videonote_mcp").joinpath("setup_en.json")
    return json.loads(resource.read_text(encoding="utf-8"))


def tr(source: str, *values: object) -> str:
    """Translate a UI template before interpolating filenames, task text and other data."""
    if _language.get() == "en":
        source = _english().get(source, source)
    return source.format(*values) if values else source


def display_label(labels: dict[str, str], key: str) -> str:
    """Localize only known labels. Unknown IDs (including user names) pass through."""
    return tr(labels[key]) if key in labels else key
