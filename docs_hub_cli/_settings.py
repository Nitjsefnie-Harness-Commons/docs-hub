"""Deployment values for the canonical scripts: env first, settings.json second."""
import json
import os
from pathlib import Path

SETTINGS_DIR = Path.home() / '.agent-bundle'
LEGACY_SETTINGS_DIR = Path.home() / '.claude'
_FILES = ('settings.json', 'settings.local.json')

_cache = None


def _file_env(force=False):
    # Cached: a settings edit takes effect on the next run, like the env vars this falls back from.
    global _cache
    if _cache is None or force:
        merged = {}
        # Legacy first, neutral second, so the neutral file wins.
        for settings_dir in (LEGACY_SETTINGS_DIR, SETTINGS_DIR):
            for name in _FILES:
                try:
                    with open(settings_dir / name, encoding='utf-8') as f:
                        block = (json.load(f) or {}).get('env') or {}
                except (OSError, ValueError):
                    continue
                if isinstance(block, dict):
                    merged.update({k: v for k, v in block.items()
                                   if isinstance(v, str)})
        _cache = merged
    return _cache


def setting(name, default=None):
    # An empty variable counts as unset: a blank export is a shell accident, not a value.
    value = os.environ.get(name)
    if value:
        return value
    value = _file_env().get(name)
    return value if value else default


def required(name, hint=''):
    # Credentials and deployment identity get no built-in default: an invented one talks to the
    # wrong place.
    value = setting(name)
    if not value:
        raise SystemExit(
            f"{name} is not set.\n"
            f"Add it to the \"env\" block of {SETTINGS_DIR / 'settings.json'} "
            f"(or export it){': ' + hint if hint else ''}")
    return value
