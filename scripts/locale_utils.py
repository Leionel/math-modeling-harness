"""Zero-dependency locale resolution for CLI output and scaffolded templates."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

SUPPORTED_LOCALES = ("zh-CN", "en-US")
LOCALE_CHOICES = ("zh-CN", "en-US", "zh", "en")
DEFAULT_LOCALE = "zh-CN"


def normalize_locale(value: str | None) -> str | None:
    """Normalize a locale string to 'zh-CN' or 'en-US', or None if unrecognized."""
    if not value or not isinstance(value, str):
        return None
    token = value.strip().replace("_", "-").casefold()
    if not token or token == "unknown":
        return None
    if token == "zh" or token.startswith("zh-"):
        return "zh-CN"
    if token == "en" or token.startswith("en-"):
        return "en-US"
    return None


def project_profile_language(project_root: Path | None) -> str | None:
    """Read and normalize competition_profile.json language for a project root."""
    if project_root is None:
        return None
    candidates = (
        project_root / ".harness" / "state" / "competition_profile.json",
        project_root / "competition_profile.json",
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(payload, Mapping):
            competition = payload.get("competition")
            raw_lang = (
                competition.get("language")
                if isinstance(competition, Mapping) and competition.get("language")
                else payload.get("language")
            )
            normalized = normalize_locale(raw_lang)
            if normalized is not None:
                return normalized
    return None


def resolve_locale(
    *,
    lang: str | None = None,
    project_root: Path | None = None,
    default: str = DEFAULT_LOCALE,
) -> str:
    """Resolve active locale from --lang, HARNESS_LANG, or competition_profile.json."""
    for candidate in (
        normalize_locale(lang),
        normalize_locale(os.environ.get("HARNESS_LANG")),
        project_profile_language(project_root),
    ):
        if candidate is not None:
            return candidate
    return normalize_locale(default) or DEFAULT_LOCALE


__all__ = [
    "DEFAULT_LOCALE",
    "LOCALE_CHOICES",
    "SUPPORTED_LOCALES",
    "normalize_locale",
    "project_profile_language",
    "resolve_locale",
]
