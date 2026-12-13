from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")


def redact(text: str) -> str:
    """Hide bot tokens and similar secrets before showing an error to a human."""
    return _TOKEN_RE.sub("<redacted-token>", text)
