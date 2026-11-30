"""Fetch GSTAT case status / next hearing (https://gstat.gov.in/case-status).

Verified against the live portal while this feature was built:

1. The page is a single form with four ``<select>``s (``#location_dropdown``,
   ``#case_type_dropdown``, ``#year_dropdown``, ``#search_type_dropdown``), a
   ``#search_value`` text input and a six-character captcha next to
   ``#imgCaptcha``. Pressing ``#search_btn`` posts the form as JSON to
   ``POST /get-case-status`` (Laravel, ``meta[name=csrf-token]`` header).
2. The captcha is a **text image** (six characters, ``image/png`` from
   ``/captcha``); there is no audio endpoint. The portal has a **check
   endpoint** of its own: a wrong ``captcha`` comes back as HTTP 422 with
   ``errors.captcha``, so the same call doubles as the verification and the
   search -- a code is only "used" when the portal answers 200.
3. A 200 response is ``{"result": [...], "error": false, "message": ...}``;
   no match is ``{"result": [], "message": "No records found."}``.

The captcha solver is :mod:`automation.gst.captcha` (ddddocr). Its ship-time
GST CNN is not used here (this portal draws a different glyph set); only the
OCR reads are taken, and only when they agree with each other.

Rows are built from the JSON keys (``partyDetail``, ``nextHearingDetails``,
``caseDetail``), so nothing depends on the portal's rendered markup. Which
column holds what:

===============  ============================================  ===================
column           JSON source                                   returned field
===============  ============================================  ===================
Name             ``partyDetail.appellant`` vs
                 ``partyDetail.respodents``                    ``name``
Next hearing     ``nextHearingDetails.hearingDate``            ``next_hearing``
Court            ``nextHearingDetails.court`` (e.g. a court
                 room; read with ``location`` from the form)  ``court``
Status           ``caseDetail.status``                         ``status``
===============  ============================================  ===================

No real case data appears in this file.
"""
from __future__ import annotations

import asyncio
import io
import re
import time
from typing import Callable

from playwright.async_api import async_playwright

CASE_STATUS_URL = "https://gstat.gov.in/case-status"
SEARCH_API_URL = "https://gstat.gov.in/get-case-status"
CAPTCHA_URL = "https://gstat.gov.in/captcha"

# (label as shown on the portal, select value) -- used to resolve friendly names.
LOCATION_OPTIONS = [
    ("Delhi (PB)", "1"), ("Vishakhapatnam", "2"), ("Vijayawada", "3"), ("Patna", "4"),
    ("Raipur", "5"), ("Bilaspur", "6"), ("Delhi", "7"), ("Ahmedabad", "8"),
    ("Surat", "9"), ("Rajkot", "10"), ("Gurugram", "11"), ("Hissar", "12"),
    ("Shimla", "13"), ("Jammu", "14"), ("Srinagar", "15"), ("Ranchi", "16"),
    ("Bengaluru", "17"), ("Ernakulum", "18"), ("Trivandrum", "19"), ("Bhopal", "20"),
    ("Mumbai", "21"), ("Pune", "22"), ("Thane", "23"), ("Nagpur", "24"),
    ("Aurangabad", "25"), ("Panaji", "26"), ("Cuttack", "27"), ("Chandigarh", "28"),
    ("Jalandhar", "29"), ("Jaipur", "30"), ("Jodhpur", "31"), ("Chennai", "32"),
    ("Madurai", "33"), ("Coimbatore", "34"), ("Puducherry", "35"), ("Hyderabad", "36"),
    ("Lucknow", "37"), ("Varanasi", "38"), ("Ghaziabad", "39"), ("Agra", "40"),
    ("Prayagraj", "41"), ("Dehradun", "42"), ("Kolkata", "43"), ("Guwahati", "44"),
]
CASE_TYPE_OPTIONS = [
    ("Appeal", "1"), ("Rectification of Mistake", "2"), ("Condonation of Delay", "3"),
    ("Clarification Application", "4"), ("Interlocutory Application", "5"),
    ("Review Application", "6"), ("Mention/Urgent", "7"), ("Miscellaneous Application", "8"),
    ("Restoration Application", "9"), ("Withdrawal Application", "10"), ("NAPA", "11"),
    ("Adjournment Application", "12"), ("Transfer Application", "13"),
    ("Transfer of Appeal", "14"),
]
SEARCH_TYPE_OPTIONS = [("filing no", "1"), ("case number", "3")]

_CAPTCHA_RE = re.compile(r"^[A-Za-z0-9]{6}$")


def _resolve_option(options: list[tuple[str, str]], value) -> str:
    """Map a label (case/space-insensitive) or a raw select value to its value."""
    v = str(value or "").strip()
    if not v:
        return ""
    for label, val in options:
        if val == v:
            return val
    norm = re.sub(r"[^a-z0-9]", "", v.lower())
    for label, val in options:
        if re.sub(r"[^a-z0-9]", "", label.lower()) == norm:
            return val
    for label, val in options:
        if norm and norm in re.sub(r"[^a-z0-9]", "", label.lower()):
            return val
    return v


def _read_captcha(png: bytes) -> dict:
    """Read the six-character captcha; return a code only when reads agree.

    ``automation.gst.captcha`` ships a CNN trained on the GST portal's own
    captchas, so only its ddddocr reads are consulted here. The image is a
    clean dark-glyph-on-light render; ddddocr reads it identically at several
    thresholds. Anything less than agreement is treated as a failed read.
    """
    from automation.gst import captcha as gst_captcha

    try:
        from PIL import Image
        image = Image.open(io.BytesIO(png))
    except Exception as exc:  # pragma: no cover - defensive
        return {"code": "", "reason": f"image-error:{exc.__class__.__name__}", "reads": []}

    reads: list[str] = []
    try:
        for thr in (100, 128, 150, 180):
            data = gst_captcha.render_thr(image, thr, 4)
            reads.append(gst_captcha._ocr_read(data))
        # A low-threshold pass keeps glyph edges the higher ones may thin out.
        reads.append(gst_captcha._ocr_read(gst_captcha.render_thr(image, 200, 3, crop=False)))
    except Exception as exc:
        return {"code": "", "reason": f"solver-error:{exc.__class__.__name__}", "reads": reads}

    good = [r for r in reads if _CAPTCHA_RE.match(r or "")]
    if not good:
        return {"code": "", "reason": "unreadable", "reads": reads}
    counts = {}
    for r in good:
        counts[r] = counts.get(r, 0) + 1
    code, n = max(counts.items(), key=lambda kv: kv[1])
    if n * 2 <= len(reads) or n < 3:
        return {"code": "", "reason": "no-consensus", "reads": reads}
    return {"code": code, "reason": f"consensus:{n}/{len(reads)}", "reads": reads}


def _clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _as_list(value) -> list[str]:
    if isinstance(value, list):
        return [_clean(v) for v in value if _clean(v)]
    text = _clean(value)
    return [text] if text else []


def _row_from_result(item: dict) -> dict:
    """One row per case from the portal's JSON result item."""
    case_detail = item.get("caseDetail") or {}
    parties = item.get("partyDetail") or {}
    next_hearing = item.get("nextHearingDetails") or {}
    appellants = _as_list(parties.get("appellant"))
    respondents = _as_list(parties.get("respodents") or parties.get("respondents"))
    title = _clean(item.get("caseTitle"))
    if appellants and respondents:
        name = f"{', '.join(appellants)} vs {', '.join(respondents)}"
    elif appellants or respondents:
        name = ", ".join(appellants or respondents)
    else:
        name = title
    case_no = ", ".join(_as_list(item.get("caseNo"))) or _clean(case_detail.get("caseNo"))
    return {
        "name": name,
        "next_hearing": _clean(next_hearing.get("hearingDate")),
        "court": _clean(next_hearing.get("court")),
        "status": _clean(case_detail.get("status")),
        "filing_no": _clean(item.get("filingNo") or case_detail.get("filingNo")),
        "case_no": case_no,
        "stage": _clean(next_hearing.get("stageOfCase")),
    }


async def fetch_gstat_case_status(*, bench, case_type, year, search_type, search_value,
                                  max_attempts: int = 6, pace_ms: int = 3500,
                                  wall_limit_s: int = 240, headless: bool = True,
                                  log: Callable[[str], None] | None = None) -> dict:
    """Search GSTAT case status and return the next hearing for each match.

    ``bench`` accepts the portal label (e.g. ``"Delhi"``) or its value;
    ``case_type``/``search_type`` are likewise label-or-value. ``year`` is the
    filing year. Returns ``{"ok", "reason", "rows"}`` where each row has
    ``name``, ``next_hearing``, ``court``, ``status``, ``filing_no``, ``case_no``
    and ``stage``.

    The captcha attempt budget is ``max_attempts`` (<= 6), paced by ``pace_ms``
    (>= 3000), under a wall-clock guard of ``wall_limit_s``. A code is only
    submitted when ddddocr's reads agree; the portal's own ``/get-case-status``
    endpoint validates it, so a rejected code never reaches the form.
    """
    log = log or (lambda _: None)
    max_attempts = max(1, min(int(max_attempts or 1), 6))
    pace_ms = max(int(pace_ms or 0), 3000)

    location_id = _resolve_option(LOCATION_OPTIONS, bench)
    type_id = _resolve_option(CASE_TYPE_OPTIONS, case_type)
    search_id = _resolve_option(SEARCH_TYPE_OPTIONS, search_type)
    year_str = re.sub(r"\D", "", str(year or "")) or str(time.localtime().tm_year)
    value = str(search_value or "").strip()

    missing = [n for n, v in (("bench", location_id), ("case_type", type_id),
                              ("search_type", search_id), ("search_value", value)) if not v]
    if missing:
        return {"ok": False, "reason": "missing-" + "-".join(missing), "rows": []}

    dialogs: list[str] = []

    def on_dialog(dialog):
        dialogs.append(dialog.message)
        log(f"[GSTAT] dialog: {dialog.message}")
        asyncio.create_task(dialog.accept())

    t0 = time.monotonic()
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        try:
            context = await browser.new_context(ignore_https_errors=True,
                                                viewport={"width": 1600, "height": 900})
            page = await context.new_page()
            page.on("dialog", on_dialog)
            await page.goto(CASE_STATUS_URL, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_selector("#captcha_input", timeout=30000)
            csrf = await page.evaluate(
                "() => document.querySelector('meta[name=\"csrf-token\"]')?.content || ''")
            headers = {
                "X-CSRF-TOKEN": csrf,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": CASE_STATUS_URL,
                "Accept": "application/json, text/javascript, */*; q=0.01",
            }
            form = {
                "location_id": location_id,
                "case_type": type_id,
                "year": year_str,
                "search_type": search_id,
                "value": value,
            }

            for attempt in range(1, max_attempts + 1):
                if time.monotonic() - t0 > wall_limit_s:
                    return {"ok": False, "reason": "wall-limit", "rows": []}
                dialogs.clear()
                try:
                    resp = await context.request.get(
                        f"{CAPTCHA_URL}?t={int(time.time() * 1000)}")
                    png = await resp.body()
                except Exception as exc:
                    log(f"[GSTAT] attempt {attempt}: captcha fetch failed ({exc.__class__.__name__})")
                    await page.wait_for_timeout(pace_ms)
                    continue

                read = _read_captcha(png)
                code = read.get("code") or ""
                log(f"[GSTAT] attempt {attempt}: captcha={code or '-'} ({read.get('reason')})")
                if not code:
                    await page.wait_for_timeout(pace_ms)
                    continue

                # Portal check: same endpoint validates the captcha and runs the
                # search. 422 == bad code; 200 == accepted (result or no-record).
                try:
                    answer = await context.request.post(SEARCH_API_URL, headers=headers,
                                                        form={**form, "captcha": code}, timeout=45000)
                except Exception as exc:
                    log(f"[GSTAT] attempt {attempt}: submit failed ({exc.__class__.__name__})")
                    await page.wait_for_timeout(pace_ms)
                    continue

                status = answer.status
                if status in (419, 403):
                    # CSRF/session expired: reload the page to get a fresh token.
                    await page.goto(CASE_STATUS_URL, wait_until="domcontentloaded", timeout=60000)
                    await page.wait_for_selector("#captcha_input", timeout=30000)
                    csrf = await page.evaluate(
                        "() => document.querySelector('meta[name=\"csrf-token\"]')?.content || ''")
                    headers["X-CSRF-TOKEN"] = csrf
                    await page.wait_for_timeout(pace_ms)
                    continue
                if status != 200:
                    log(f"[GSTAT] attempt {attempt}: rejected (http {status})")
                    await page.wait_for_timeout(pace_ms)
                    continue

                try:
                    payload = await answer.json()
                except Exception:
                    log(f"[GSTAT] attempt {attempt}: response was not JSON")
                    await page.wait_for_timeout(pace_ms)
                    continue

                if isinstance(payload, dict) and payload.get("errors"):
                    # Validation error that still came back as 200 (e.g. captcha).
                    log(f"[GSTAT] attempt {attempt}: validation error")
                    await page.wait_for_timeout(pace_ms)
                    continue

                results = payload.get("result") if isinstance(payload, dict) else None
                results = [r for r in (results or []) if isinstance(r, dict)]
                if not results:
                    return {"ok": True, "reason": "no-record", "rows": []}
                rows = [_row_from_result(item) for item in results]
                return {"ok": True, "reason": "result", "rows": rows}

            return {"ok": False, "reason": "exhausted", "rows": []}
        finally:
            await browser.close()
