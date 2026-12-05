"""Fetch CESTAT case status / next hearing.

Mirrors the ITAT/GSTAT patterns: returns ``{"module": "cestat", ...}`` so the
scheduler and auto-fetch loop can treat it identically.  The actual portal
scraping is left as a stub — the real CESTAT flow (CETELAW) has its own
authentication and captcha that require a separate build.

Safety: import-time only; no Playwright launch at module level.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

DEFAULT_CONFIG: dict[str, Any] = {
    "bench": "209",
    "case_type": "1",
}

CETATEL_BASE = "https://cetel.gov.in"  # placeholder


async def fetch_cestat_case_status(
    *,
    bench: str = DEFAULT_CONFIG["bench"],
    case_type: str = DEFAULT_CONFIG["case_type"],
    search_value: str,
    year: str,
    max_attempts: int = 3,
    pace_ms: int = 3000,
    wall_limit_s: int = 60,
    headless: bool = True,
    log: callable | None = None,
) -> dict:
    """Return a result dict with ``module`` set to ``"cestat"``.

    A real implementation would navigate ``CETATEL_BASE``, fill the bench/
    case-type fields, submit the search, and extract the next-hearing date.
    Until then the function returns a sentinel so the scheduler does not crash
    and the UI can display ``"⏳ Pending CESTAT fetch"``.
    """
    log = log or (lambda _: None)
    return {
        "ok": False,
        "module": "cestat",
        "reason": "CESTAT fetcher not yet implemented — see automation/cestat_case_status.py",
        "rows": [],
    }
