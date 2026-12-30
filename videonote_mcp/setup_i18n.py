"""Display strings for the setup wizard. Persisted settings always use their original IDs."""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

LANGUAGES = {"zh": "简体中文", "en": "English"}
_language = ContextVar("setup_language", default="zh")


def _preference_path() -> Path:
    # Keep setup-only state separate from model credentials and the MCP get_config response.
    return Path(os.environ.get("VIDEONOTE_CONFIG_DIR", "config")) / "setup_ui.json"


def default_language() -> str:
    """An explicit menu choice takes precedence over the environment default."""
    try:
        saved = json.loads(_preference_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        saved = None
    language = saved.get("language") if isinstance(saved, dict) else None
    if isinstance(language, str) and language in LANGUAGES:
        return language
    fallback = os.getenv("VIDEONOTE_UI_LANG", "").strip().lower()
    return fallback if fallback in LANGUAGES else "zh"


def current_language() -> str:
    return _language.get()


def save_language(language: str) -> None:
    """Only the picker persists a choice. The enclosing setup session restores its caller."""
    from app.utils.json_store import write_json_atomic

    if language not in LANGUAGES:
        raise ValueError(language)
    write_json_atomic(_preference_path(), {"language": language})
    _language.set(language)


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
