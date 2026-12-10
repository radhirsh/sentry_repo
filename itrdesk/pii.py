"""Masking for Indian identity numbers. No Django imports: settings.py uses this too."""

import re

_PAN = re.compile(r"\b([A-Z]{5})(\d{4})([A-Z])\b", re.IGNORECASE)
_AADHAAR = re.compile(r"\b\d{4}[ -]?\d{4}[ -]?(\d{4})\b")


def mask_identifiers(text: str) -> tuple[str, int]:
    """Mask PAN (ABCDE1234F -> ABXXX####F) and Aadhaar (keep last 4). Returns (text, count)."""
    text, n1 = _PAN.subn(lambda m: f"{m.group(1)[:2]}XXX####{m.group(3)}", text)
    text, n2 = _AADHAAR.subn(lambda m: f"XXXX XXXX {m.group(1)}", text)
    return text, n1 + n2


def scrub(value):
    """Recursively mask identifiers in every string of a Sentry event."""
    if isinstance(value, str):
        return mask_identifiers(value)[0]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def sentry_before_send(event, hint):
    return scrub(event)
