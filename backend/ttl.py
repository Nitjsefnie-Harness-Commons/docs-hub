"""Parse a publish `ttl` into whole seconds."""
from __future__ import annotations

import re

_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
# [0-9] and re.ASCII: Unicode `\d` would match digits like `\u0663`.
# The pattern has no overlapping runs, so a long failing input cannot backtrack.
_TTL_RE = re.compile(r"^([0-9]+)\s*([smhdw]?)$", re.IGNORECASE | re.ASCII)

# The form value is untrusted, so the length cap runs before the pattern.
MAX_TTL_LENGTH = 32
# Without a ceiling a large number reaches Postgres as an interval it cannot
# represent and the publish fails with `interval out of range`.
MAX_TTL_SECONDS = 10 * 365 * 86400


def parse_ttl(text: str) -> int:
    text = text or ""
    if len(text) > MAX_TTL_LENGTH:
        raise ValueError(f"invalid ttl: {text!r}")
    # Stripped here, not in the pattern: edge `\s*` runs made the match ambiguous.
    m = _TTL_RE.match(text.strip(" \t\r\n"))
    if m is None:
        raise ValueError(f"invalid ttl: {text!r}")
    seconds = int(m.group(1)) * _UNITS[m.group(2).lower()]
    if not 1 <= seconds <= MAX_TTL_SECONDS:
        raise ValueError(f"invalid ttl: {text!r}")
    return seconds
