"""Incident fingerprinting and cooldown-based alert deduplication (PRD WCH-5, Day 12)."""

from __future__ import annotations

import hashlib
import time


# Compute a deterministic 16-char hex fingerprint from (app, check_name, signal_type).
def compute_fingerprint(app: str, check_name: str, signal_type: str) -> str:
    canonical = f"{app.strip().lower()}:{check_name.strip().lower()}:{signal_type.strip().lower()}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class AlertDeduper:
    """Suppresses duplicate alerts for the same fingerprint within a cooldown window."""

    # Initialize deduper with cooldown duration in seconds (default 15 minutes).
    def __init__(self, cooldown_seconds: float = 900.0) -> None:
        if cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be >= 0")
        self.cooldown_seconds = cooldown_seconds
        self._last_alerted: dict[str, float] = {}

    # Return True and record timestamp if fingerprint is outside cooldown, else False.
    def should_alert(self, fingerprint: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        last = self._last_alerted.get(fingerprint)
        if last is not None and (ts - last) < self.cooldown_seconds:
            return False
        self._last_alerted[fingerprint] = ts
        return True

    # Clear a fingerprint from cooldown once an incident heals so future outages alert immediately.
    def clear(self, fingerprint: str) -> None:
        self._last_alerted.pop(fingerprint, None)
