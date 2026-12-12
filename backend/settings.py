"""Backend environment settings with legacy-name fallbacks."""
import os


def setting(name: str, default: str | None = None) -> str | None:
    # An empty value counts as unset for both spellings (the
    # docs_hub_cli/_settings.py convention).
    return os.environ.get(f"DOCS_HUB_{name}") or os.environ.get(name) or default


def required(name: str) -> str:
    value = setting(name)
    if value is None:
        raise RuntimeError(f"DOCS_HUB_{name} is not set")
    return value
