"""Exponential backoff for the long-lived loops (spec §12.3: "loops with backoff").

Two loops retry forever and must slow down when they keep failing instead of hammering a
broken DB: the harvest feeder thread (``lncrawler_api/services/harvest_service.py``) and the
crawler supervisor's job polling (``crawler_supervisor.py``). Their base delay is their own
interval (``HARVEST_INTERVAL``, ``CRAWLER_POLL``); it doubles per consecutive error, is capped
at ``CEILING_SECONDS``, and goes back to the base on the first success.

This module is imported from both, so it imports nothing (no Django: the supervisor stays
Django-free).
"""

# No loop retries faster than every five minutes while it keeps failing.
CEILING_SECONDS = 300.0


class Backoff:
    """The delay a loop should wait after a success or after its n-th consecutive error."""

    def __init__(self, base: float, ceiling: float = CEILING_SECONDS) -> None:
        self.base = float(base)
        self.ceiling = float(ceiling)
        self.errors = 0

    def succeed(self) -> float:
        """Record a success; return the base delay (the loop is healthy again)."""
        self.errors = 0
        return self.base

    def fail(self) -> float:
        """Record an error; return the doubled delay, capped at the ceiling."""
        self.errors += 1
        # The exponent is capped before the shift: 2 ** 1025 would overflow the float
        # conversion in an operator that has been failing for days, i.e. exactly when the
        # ceiling matters.
        return float(min(self.base * 2 ** min(self.errors - 1, 32), self.ceiling))
