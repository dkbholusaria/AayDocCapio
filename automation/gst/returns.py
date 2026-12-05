"""Portal client for GST returns and ledgers (F-51, WS0/WS2).

Every call runs inside the logged-in portal tab: the GST WAF rejects plain
HTTP requests, so the browser's own session has to make the call. Nothing in
this module prints or stores credentials, captcha text, cookies or signed
download URLs.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from playwright.async_api import Page

from core.gst_returns.model import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    STATUS_NOT_FILED,
    STATUS_OK,
    STATUS_PARTIAL,
    STATUS_PENDING,
    STATUS_TIMEOUT,
    FiscalYear,
    Period,
    Provenance,
    ReportTable,
    ReturnRecord,
    SourceFile,
    ledger_windows,
    report_uid,
)
from core.gst_returns.registry import REPORT_REGISTRY, FLOW_LEDGER, get_report
from core.gst_returns.store import (
    attach_file,
    dedupe_path,
    get_return,
    ledger_path,
    record_complete,
    report_path,
    safe_segment,
    upsert_return,
)
from core.gst_returns.tables import tables_for
from core.gst_returns.workbook import return_workbook

RETURN_HOST = "return.gst.gov.in"
GSTR2B_HOST = "gstr2b.gst.gov.in"
PAYMENT_HOST = "payment.gst.gov.in"
WELCOME_URL = "https://services.gst.gov.in/services/auth/fowelcome"
DASHBOARD_URL = f"https://{RETURN_HOST}/returns/auth/dashboard"
GSTR2B_URL = f"https://{GSTR2B_HOST}/gstr2b/auth/dashboard"
PAYMENT_LEDGER_URL = f"https://{PAYMENT_HOST}/payment/auth/ledger/cashledger"

#: Portal generation is asynchronous; these bound the wait.
GENERATE_POLL_SECONDS = 20
GENERATE_POLL_ATTEMPTS = 12


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _mask(value: str) -> str:
    value = str(value or "")
    return value[:3] + "***" if len(value) >= 3 else "***"


def _is_html(body: bytes) -> bool:
    """True for a WAF/portal HTML page returned instead of the file."""
    head = body[:200].lstrip().lower()
    return head.startswith(b"<") or b"<html" in head


@dataclass
class GstSession:
    """One logged-in portal tab plus the hosts it can reach."""

    page: Page
    log: callable = field(default=lambda _msg: None)
    _host_ready: dict = field(default_factory=dict)
    #: Absolute URL each portal host was last opened on. A browser tab can only
    #: call a host's API from that host's own page (the WAF drops the rest), so
    #: every request is made to land back on the host that owns it first.
    _host_urls: dict = field(default_factory=dict)

    def host_of(self, url: str) -> str:
        """The gst.gov.in host a URL belongs to (``''`` for anything else)."""
        try:
            from urllib.parse import urlparse
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            return ""
        return host if host.endswith(".gst.gov.in") else ""

    def _ensure_parked(self, host: str, page_url: str) -> bool:
        """Record the page we are on; True when it already serves ``host``."""
        if not host:
            return True
        if host in (page_url or "").lower():
            self._host_urls[host] = page_url
            return True
        return False

    def _park_url(self, host: str) -> str:
        """The last page seen on ``host``, or a sensible default for it."""
        parked = self._host_urls.get(host)
        if parked:
            return parked
        return {
            RETURN_HOST: DASHBOARD_URL,
            GSTR2B_HOST: GSTR2B_URL,
            PAYMENT_HOST: PAYMENT_LEDGER_URL,
            "statement.gst.gov.in":
                "https://statement.gst.gov.in/ledgersw/auth/ledgers/negliabreg",
            "services.gst.gov.in": WELCOME_URL,
        }.get(host, f"https://{host}/")

    async def _return_to_host(self, host: str) -> bool:
        """Make sure the current page is back on ``host`` before an API call.

        The report downloaders hop between hosts (returns, GSTR-2B, cash
        ledger); a fetch made from the wrong host is answered by a WAF error,
        which used to surface as ``TypeError: Failed to fetch``. Each host is
        reached through the portal's own links and kept in its own tab, so the
        dashboard does not have to be reloaded by URL (which the WAF blocks).
        """
        if not host or not self._alive():
            return False
        try:
            for candidate in self.page.context.pages:
                url = (candidate.url or "").lower()
                if host in url and "accessdenied" not in url:
                    self.page = candidate
                    self._host_urls[host] = candidate.url
                    return True
        except Exception:
            pass
        if host == RETURN_HOST:
            return await self.open_returns()
        if host == PAYMENT_HOST:
            return await self.open_cash_ledger()
        if host == "statement.gst.gov.in":
            return await self.open_negative_liability()
        if host == GSTR2B_HOST:
            return await self.open_gstr2b()
        if host == "services.gst.gov.in":
            await self.open_welcome()
            return self._welcome_ok()
        target = self._park_url(host)
        try:
            await self.page.goto(target, wait_until="domcontentloaded",
                                 timeout=60000)
            await self._pause(2500)
        except Exception:
            return False
        if self._ensure_parked(host, self.page.url):
            return True
        self.log(f"[GST] Could not return to {host} (url="
                 f"{self.page.url[:120]}); request may fail.")
        return False

    async def get_json(self, url: str, timeout_ms: int = 60000) -> dict:
        """GET a portal JSON URL from inside the page that owns its host."""
        host = self.host_of(url)
        if host:
            try:
                await self._return_to_host(host)
            except Exception:
                pass
        try:
            result = await self.page.evaluate(
                """async ({url, timeout}) => {
                    const ctrl = new AbortController();
                    const timer = setTimeout(() => ctrl.abort(), timeout);
                    try {
                        const r = await fetch(url, {
                            credentials: 'include',
                            headers: {'Accept': 'application/json, text/plain, */*',
                                      'X-Requested-With': 'XMLHttpRequest'},
                            signal: ctrl.signal
                        });
                        const text = await r.text();
                        let body = null;
                        try { body = JSON.parse(text); } catch (e) { body = null; }
                        return {status: r.status, body, text: body ? '' : text.slice(0, 160)};
                    } catch (e) {
                        return {status: 0, body: null, text: String(e)};
                    } finally {
                        clearTimeout(timer);
                    }
                }""",
                {"url": url, "timeout": timeout_ms})
        except Exception as exc:  # navigation killed the context, etc.
            return {"status": 0, "body": None, "text": str(exc)[:160]}
        return result or {"status": 0, "body": None}

    async def download(self, url: str, target: str) -> bool:
        """Download a portal file through the browser context's session.

        The portal answers WAF blocks with HTML and status 200, so the bytes
        are checked before anything is written. A failed download is retried
        once with a fresh request, sent with the page's own host as referer.
        """
        for attempt in range(2):
            referer = self.page.url if self._alive() else DASHBOARD_URL
            try:
                response = await self.page.context.request.get(
                    url, timeout=120000, fail_on_status_code=False,
                    headers={"Referer": referer or DASHBOARD_URL,
                             "Accept": "application/zip, application/json, */*"})
                body = await response.body()
                if response.status == 200 and body and not _is_html(body):
                    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
                    with open(target, "wb") as handle:
                        handle.write(body)
                    return True
                self.log(f"[GST] Download answer rejected "
                         f"(status={response.status})")
            except Exception as exc:
                self.log(f"[GST] Download failed: {str(exc)[:100]}")
            if attempt == 0:
                await asyncio.sleep(2)
        self.log("[GST] Download did not return a usable file")
        return False

    def _alive(self) -> bool:
        """True when the current page is still usable (not crashed/closed)."""
        try:
            return not self.page.is_closed()
        except Exception:
            return False

    def _welcome_ok(self) -> bool:
        """True on any usable services.gst.gov.in page (login/WAF excluded)."""
        url = self.page.url or ""
        if "services.gst.gov.in" not in url:
            return False
        low = url.lower()
        return "accessdenied" not in low and "/services/login" not in low

    async def open_welcome(self) -> bool:
        """Return to the services welcome page the way a user does.

        Direct navigation to the GST hosts is WAF-blocked after a while, so a
        portal link on the current page is tried first; a plain goto is only
        the fallback. Any authenticated services page is accepted: the portal
        does not always land on ``fowelcome`` after login.
        """
        if not self._alive():
            return False
        if self._welcome_ok():
            return True
        if "services.gst.gov.in" not in self.page.url:
            clicked = False
            try:
                clicked = bool(await self.page.evaluate("""() => {
                    const links = Array.from(document.querySelectorAll('a'));
                    const hit = links.find(a => {
                        const href = a.href || '';
                        return href.includes('services.gst.gov.in/services/auth/dashboard')
                            || href.includes('services.gst.gov.in/services/auth/fowelcome')
                            || href.includes('services.gst.gov.in/services/');
                    });
                    if (!hit) return false;
                    hit.click();
                    return true;
                }"""))
            except Exception:
                clicked = False
            if clicked:
                await self._pause(4000)
                await self._follow_new_page("services.gst.gov.in")
                if self._welcome_ok():
                    return True
        for _ in range(2):
            if not self._alive():
                return False
            try:
                await self.page.goto(WELCOME_URL, wait_until="domcontentloaded",
                                     timeout=60000)
                await self._pause(2500)
                if self._welcome_ok():
                    return True
            except Exception:
                if not self._alive():
                    return False
                await self._pause(1500)
        url = self.page.url if self._alive() else "page closed"
        self.log(f"[GST] Welcome page not reached (url={url[:120]}); "
                 f"continuing anyway.")
        return False

    async def click_text(self, text: str, *, contains: bool = True) -> bool:
        try:
            return bool(await self.page.evaluate(
                """({text, contains}) => {
                    const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                    const want = text.toLowerCase();
                    const els = Array.from(document.querySelectorAll('a,button,span,li'));
                    const hit = els.find(e => contains ? norm(e.innerText).includes(want)
                                                       : norm(e.innerText) === want);
                    if (!hit) return false;
                    hit.click();
                    return true;
                }""", {"text": text, "contains": contains}))
        except Exception:
            return False

    def _on_host(self, host: str) -> bool:
        """True when the current page is on ``host`` and not access-denied."""
        url = (self.page.url or "").lower()
        ok = host in url and "accessdenied" not in url
        if ok:
            self._host_urls[host] = self.page.url
        return ok

    async def _pause(self, ms: int) -> None:
        """``wait_for_timeout`` that never raises when the page has gone away."""
        if not self._alive():
            return
        try:
            await self.page.wait_for_timeout(ms)
        except Exception:
            pass

    async def _follow_new_page(self, host: str, host_url: str = "") -> None:
        """Open the host in this tab unless it is already here or in another.

        The newer portal opens the returns and statement hosts in a new tab;
        older layouts navigate in place. Give a new tab a moment to appear
        before falling back to navigating this page.
        """
        for _ in range(3):
            try:
                target = next((p for p in self.page.context.pages
                               if host in (p.url or "")), None)
            except Exception:
                target = None
            if target is not None:
                self.page = target
                return
            if not host_url or not self._alive() or self._on_host(host):
                return
            await self._pause(1000)
        if not host_url or not self._alive() or self._on_host(host):
            return
        try:
            await self.page.goto(host_url, wait_until="domcontentloaded",
                                 timeout=60000)
            await self._pause(3500)
        except Exception:
            pass

    async def open_returns(self) -> bool:
        """Reach the returns dashboard, the host that owns the report APIs."""
        if not self._alive():
            return False
        if self._on_host(RETURN_HOST):
            return True
        # A click from the portal dashboard is the path the WAF expects; direct
        # navigation is only the fallback.
        await self.open_welcome()
        if not self._alive():
            return False
        clicked = False
        for label in ("RETURN DASHBOARD", "CONTINUE TO DASHBOARD", "Returns Dashboard",
                      "Returns", "File Returns"):
            if not self._alive():
                return False
            if await self.click_text(label):
                clicked = True
                await self._pause(6000)
                break
        if clicked:
            await self._follow_new_page(RETURN_HOST)
            if self._on_host(RETURN_HOST):
                return True
        # Fallback: direct navigation to the dashboard URL.
        if not self._alive():
            return False
        try:
            await self.page.goto(DASHBOARD_URL, wait_until="domcontentloaded",
                                 timeout=60000)
            await self._pause(4000)
        except Exception:
            pass
        await self._follow_new_page(RETURN_HOST)
        ok = self._alive() and self._on_host(RETURN_HOST)
        if not ok:
            self.log(f"[GST] Returns dashboard not reached (url="
                     f"{(self.page.url if self._alive() else 'page closed')[:120]})")
        return ok

    async def open_gstr2b(self) -> bool:
        if not self._alive():
            return False
        if self._on_host(GSTR2B_HOST):
            return True
        await self.open_welcome()
        if not self._alive():
            return False
        for label in ("GSTR-2B", "GSTR2B", "Auto-drafted ITC"):
            if not self._alive():
                return False
            if await self.click_text(label):
                await self._pause(6000)
                break
        await self._follow_new_page(GSTR2B_HOST, GSTR2B_URL)
        ok = self._alive() and self._on_host(GSTR2B_HOST)
        if not ok:
            self.log(f"[GST] GSTR-2B page not reached (url="
                     f"{(self.page.url if self._alive() else 'page closed')[:120]})")
        return ok

    async def click_href(self, needle: str) -> bool:
        """Click an anchor whose href contains ``needle`` (page-owned link)."""
        try:
            return bool(await self.page.evaluate("""(needle) => {
                const a = Array.from(document.querySelectorAll('a'))
                    .find(x => (x.href || '').includes(needle));
                if (!a) return false;
                a.click();
                return true;
            }""", needle))
        except Exception:
            return False

    async def open_cash_ledger(self) -> bool:
        """Reach the payment host through the portal's own ledger link.

        A cross-host fetch from the returns page is blocked by the WAF, so the
        page has to finish loading on the payment host before calling its API.
        """
        if not self._alive():
            return False
        if self._on_host(PAYMENT_HOST):
            return True
        for _attempt in range(3):
            if not self._alive():
                return False
            await self.open_returns()
            clicked = await self.click_text("Electronic Cash Ledger")
            if not clicked:
                # The dashboard itself carries the same link.
                clicked = await self.click_href(
                    "payment.gst.gov.in/payment/auth/ledger/cashledger")
            await self._pause(6000)
            await self._follow_new_page(PAYMENT_HOST, PAYMENT_LEDGER_URL)
            if self._on_host(PAYMENT_HOST):
                return True
            await asyncio.sleep(3)
        return False

    async def open_negative_liability(self) -> bool:
        statement = "statement.gst.gov.in"
        statement_url = "https://statement.gst.gov.in/ledgersw/auth/ledgers/negliabreg"
        if not self._alive():
            return False
        if self._on_host(statement):
            return True
        for _attempt in range(3):
            if not self._alive():
                return False
            await self.open_returns()
            clicked = await self.click_href(
                "statement.gst.gov.in/ledgersw/auth/ledgers/negliabreg")
            if not clicked:
                await self.open_welcome()
                await self.click_text(
                    "Negative liability statement - Regular Taxpayers")
            await self._pause(6000)
            await self._follow_new_page(statement, statement_url)
            if self._on_host(statement):
                return True
            await asyncio.sleep(3)
        return False


# --------------------------------------------------------------------------
# Period, status and helpers
# --------------------------------------------------------------------------

def _is_filed(status_value: str) -> bool:
    return str(status_value or "").upper() == "FIL"


def period_kind(period_key: str, today: date | None = None) -> str:
    """Monthly, quarterly or annual, decided from the period itself.

    Annual return periods are ``03YYYY``. Between April and December a ``03``
    period can only be annual, because the March monthly return of the
    running financial year is still in the future; after March it is a month.
    """
    key = str(period_key or "")
    today = today or date.today()
    if len(key) == 6 and key.startswith("03"):
        year = int(key[2:])
        if today < date(year, 4, 1):
            return "year"
    return "month"


def _fy_of_day(day: date) -> str:
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def filing_status(payload: dict, report_code: str) -> str:
    """``FIL`` / ``NF`` / ``FRZ`` for one report from ``rolestatus``."""
    try:
        users = (payload or {}).get("data", {}).get("user", [])
    except AttributeError:
        users = []
    for user in users if isinstance(users, list) else []:
        for item in (user or {}).get("returns", []) or []:
            if str(item.get("return_ty", "")).upper() == report_code.upper():
                return str(item.get("status", "") or "")
    return ""


def _no_data(payload) -> bool:
    if not isinstance(payload, dict):
        return True
    error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    text = " ".join(str(value).lower() for value in (
        error.get("message", ""), payload.get("message", ""),
        payload.get("msg", "")))
    if "no record" in text or "no data" in text:
        return True
    data = payload.get("data")
    return isinstance(data, dict) and data.get("status") == 0 and not data.get("url")


def _body_of(payload):
    """Unwrap a session result (``{"status", "body"}``) or a raw API body."""
    if isinstance(payload, dict) and "body" in payload and "status" in payload:
        return payload.get("body")
    return payload


def _is_transport_error(result) -> bool:
    """True when the call never reached the portal's API (WAF or network)."""
    if not isinstance(result, dict):
        return True
    return result.get("status") != 200 or not isinstance(result.get("body"), dict)


def _generation_state(payload) -> tuple[str, list[str], str]:
    """Classify an offline-generate response into (state, urls, message).

    Accepts either the session wrapper or the portal body. A usable URL always
    wins: the portal sometimes keeps ``status`` at 1 while the file is ready.
    """
    payload = _body_of(payload)
    if not isinstance(payload, dict):
        return "failed", [], "no response"
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    urls = [str(url) for url in (data.get("url") or []) if url]
    message = str(data.get("msg") or "")
    if urls:
        return "ready", urls, message
    if payload.get("status") not in (1, "1", True):
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        return "failed", [], str(error.get("message") or payload.get("message") or "")
    if _no_data(payload):
        return "no_data", [], message or "No data for this period"
    if data.get("status") == 1:
        return "pending", [], message or "Portal is preparing the file"
    return "pending", [], message or "Portal is preparing the file"


# --------------------------------------------------------------------------
# Returns
# --------------------------------------------------------------------------

async def portal_json(session, url: str, *, attempts: int = 4,
                      recover=None) -> tuple[dict | None, str]:
    """GET a portal API URL, retrying transport/WAF failures.

    Returns ``(body, error)``. Nothing here triggers file generation: a
    transport failure is reported, never treated as a portal answer.
    """
    delay = 2
    last = ""
    for attempt in range(attempts):
        result = await session.get_json(url)
        if not _is_transport_error(result):
            return result.get("body"), ""
        last = str(result.get("text") or result.get("status") or "no response")
        if attempt == 1 and recover is not None:
            try:
                await recover()
            except Exception:
                pass
        if attempt < attempts - 1:
            await asyncio.sleep(delay)
            delay *= 2
    return None, f"Portal not reachable ({last[:80]})"


async def _fetch_offline_report(session: GstSession, definition, period: Period,
                                target_dir: str, client_dir: str,
                                record: ReturnRecord, *, force: bool,
                                check_only: bool) -> ReturnRecord:
    base = (f"https://{definition.host}{definition.path}"
            f"?rtn_typ={definition.code}&rtn_prd={period.key}")

    body, error = await portal_json(session, f"{base}&flag=0",
                                    recover=session.open_returns)
    if body is None:
        record.status = STATUS_FAILED
        record.error_message = error
        return record
    state, urls, message = _generation_state(body)

    if state != "ready" and not check_only and state != "no_data":
        requested, error = await portal_json(
            session, f"{base}&flag=1", attempts=2, recover=session.open_returns)
        if requested is None:
            record.status = STATUS_FAILED
            record.error_message = error
            return record
        state, urls, message = _generation_state(requested)

        # The portal builds the file in the background; poll the read-only
        # check, never the generate call, so we do not burn its allowance.
        attempt = 0
        while state == "pending" and attempt < GENERATE_POLL_ATTEMPTS:
            attempt += 1
            session.log(f"[GST] {definition.display} {period.key}: "
                        f"{message} (check {attempt}/{GENERATE_POLL_ATTEMPTS})")
            await asyncio.sleep(GENERATE_POLL_SECONDS)
            polled, error = await portal_json(
                session, f"{base}&flag=0", attempts=2, recover=session.open_returns)
            if polled is None:
                break
            state, urls, message = _generation_state(polled)

    if state == "pending":
        record.status = STATUS_PENDING
        record.error_message = message
        session.log(f"[GST] {definition.display} {period.key}: still generating")
        return record
    if state == "no_data":
        record.status = STATUS_NOT_APPLICABLE
        record.error_message = message
        return record
    if state == "failed":
        record.status = STATUS_FAILED
        record.error_message = message or "Portal refused the request"
        return record

    saved = 0
    for index, url in enumerate(urls, start=1):
        part = "main" if len(urls) == 1 else f"f{index}"
        zip_target = os.path.join(target_dir, f"{part}.zip")
        if not await session.download(url, zip_target):
            continue
        try:
            extracted = _extract(zip_target, target_dir)
        except Exception as exc:
            session.log(f"[GST] Generated file not readable: {str(exc)[:80]}")
            os.path.exists(zip_target) and os.unlink(zip_target)
            continue
        json_members = [path for path in extracted if path.lower().endswith(".json")]
        for member_index, member in enumerate(json_members, start=1):
            suffix = "" if len(json_members) == 1 else str(member_index)
            filename = f"{definition.code}_{safe_segment(record.gstin)}_{period.key}"
            if len(urls) > 1:
                filename += f"_{part}"
            if suffix:
                filename += f"_{suffix}"
            final = dedupe_path(target_dir, f"{filename}.json")
            os.replace(member, final)
            attach_file(client_dir, record.files, final, format="json", part=part)
            saved += 1
        os.unlink(zip_target)
    if saved:
        record.status = STATUS_OK
        record.files = [item for item in record.files if item.format == "json"]
    elif urls:
        record.status = STATUS_FAILED
        record.error_message = "Download failed"
    return record


def url_any(urls) -> bool:
    return bool(urls)


def _extract(zip_path: str, target_dir: str) -> list[str]:
    import zipfile
    out = []
    root = os.path.abspath(target_dir)
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            if member.is_dir() or not member.filename:
                continue
            destination = os.path.abspath(os.path.join(root, member.filename))
            if os.path.commonpath([root, destination]) != root:
                raise ValueError("unsafe zip entry")
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            with archive.open(member) as source, open(destination, "wb") as handle:
                handle.write(source.read())
            out.append(destination)
    return out


async def _fetch_gstr3b(session: GstSession, period: Period, target_dir: str,
                        client_dir: str, record: ReturnRecord) -> ReturnRecord:
    body, error = await portal_json(
        session,
        f"https://{RETURN_HOST}/returns/auth/api/gstr3b/summary?rtn_prd={period.key}",
        attempts=3, recover=session.open_returns)
    if body is None:
        record.status = STATUS_FAILED
        record.error_message = error or "3B summary not available"
        return record
    if _no_data(body):
        record.status = STATUS_NOT_APPLICABLE
        record.error_message = "GSTR-3B has no data for this period"
        return record
    payable_body, _ = await portal_json(
        session,
        f"https://{RETURN_HOST}/returns/auth/api/gstr3b/taxpayble?rtn_prd={period.key}",
        attempts=2, recover=session.open_returns)
    combined = dict(body)
    data = dict(combined.get("data") or {})
    if isinstance(payable_body, dict) and isinstance(payable_body.get("data"), dict):
        data["taxpayble"] = payable_body["data"]
    combined["data"] = data

    path = dedupe_path(target_dir,
                       f"{record.report_code}_{safe_segment(record.gstin)}_"
                       f"{period.key}.json")
    _write_json(path, combined)
    attach_file(client_dir, record.files, path, format="json")
    record.status = STATUS_OK
    return record


async def _fetch_gstr2b(session: GstSession, period: Period, target_dir: str,
                        client_dir: str, record: ReturnRecord) -> ReturnRecord:
    if not await session.open_gstr2b():
        record.status = STATUS_FAILED
        record.error_message = "GSTR-2B page not reachable"
        return record
    base = f"https://{GSTR2B_HOST}/gstr2b/auth/api/gstr2b/getjson?rtnprd={period.key}"
    body, error = await portal_json(session, base, attempts=3,
                                    recover=session.open_gstr2b)
    if body is None:
        record.status = STATUS_FAILED
        record.error_message = error or "GSTR-2B not available"
        return record
    if str(body.get("status_cd")) == "0" or _no_data(body):
        record.status = STATUS_NOT_APPLICABLE
        record.error_message = "GSTR-2B not generated for this period"
        return record
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    file_count = int(data.get("fc") or 0)
    parts = [("main", body)]
    for index in range(1, file_count + 1):
        extra_body, _ = await portal_json(session, f"{base}&fn={index}",
                                          attempts=2, recover=session.open_gstr2b)
        if isinstance(extra_body, dict):
            parts.append((f"f{index}", extra_body))
    for part, payload in parts:
        filename = (f"{record.report_code}_{safe_segment(record.gstin)}_"
                    f"{period.key}" + ("" if part == "main" else f"_{part}") + ".json")
        path = dedupe_path(target_dir, filename)
        _write_json(path, payload)
        attach_file(client_dir, record.files, path, format="json", part=part)
    record.status = STATUS_OK
    record.counts = {"parts": len(parts)}
    return record


def _write_json(path: str, payload) -> None:
    import json
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def build_workbook(client_dir: str, record: ReturnRecord, *,
                   client_name: str = "", today: date | None = None) -> str | None:
    """Build the Excel workbook beside the stored JSON, if the JSON is there.

    Multi-file records (2A/2B split by the portal) are merged first, so the
    workbook contains every row rather than only the first part.
    """
    from core.gst_returns.query import json_files as record_json_files
    paths = record_json_files(client_dir, record)
    if not paths:
        return None
    tables: list[ReportTable] = []
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            continue
        tables.extend(tables_for(record.report_code, payload))
    if not tables:
        return None
    target_dir = os.path.dirname(paths[0])
    path = dedupe_path(target_dir, f"{record.report_code}_"
                                   f"{safe_segment(record.gstin)}_"
                                   f"{record.period_key}.xlsx")
    try:
        label = Period.parse(record.period_key,
                             kind=period_kind(record.period_key)).label
    except ValueError:
        label = record.period_key
    return_workbook(
        path, tables, client=client_name, gstin=record.gstin,
        report=get_report(record.report_code).display,
        period=record.period_key, fy=record.fy_key,
        fetched=(record.fetched_at or "")[:19],
        source="GST portal (Excel built by the app)")
    attach_file(client_dir, record.files, path, format="xlsx", origin="built")
    return path


async def download_return(session: GstSession, client_dir: str, client: dict,
                          report_code: str, period: Period, *,
                          client_name: str = "", force: bool = False,
                          meta_cache: dict | None = None) -> ReturnRecord:
    """Fetch one report for one period and store it with its workbook."""
    definition = get_report(report_code.upper())
    gstin = str(client.get("gstin") or client.get("gst_username") or "")
    existing = get_return(client_dir, period.fy_key, definition.code, gstin,
                          period.key)
    if existing is not None and record_complete(client_dir, existing) and not force:
        session.log(f"[GST] {definition.display} {period.key} already saved")
        return existing

    target_dir = os.path.dirname(report_path(
        client_dir, period.fy_key, definition.code, gstin, period.key))
    os.makedirs(target_dir, exist_ok=True)
    record = ReturnRecord(
        report_uid=report_uid(os.path.basename(client_dir), gstin,
                              definition.code, period.key),
        client_key=os.path.basename(client_dir),
        gstin=gstin, fy_key=period.fy_key, period_key=period.key,
        report_code=definition.code, source_host=definition.host,
        fetched_at=_now(),
        provenance=Provenance(host=definition.host,
                              endpoint_path=definition.path,
                              params={"rtn_prd": period.key}),
    )
    if definition.requires_filing:
        record.arn, record.filed_on, record.due_on, record.portal_status = \
            await _return_meta(session, definition, period, cache=meta_cache)
    else:
        record.portal_status = "READY"

    if definition.requires_filing and str(record.portal_status).upper() in {"NF", "FRZ"}:
        record.status = STATUS_NOT_FILED
        record.error_message = f"{definition.display} is not filed for {period.key}"
        upsert_return(client_dir, record)
        return record

    if definition.code == "GSTR3B":
        record = await _fetch_gstr3b(session, period, target_dir, client_dir, record)
    elif definition.code == "GSTR2B":
        record = await _fetch_gstr2b(session, period, target_dir, client_dir, record)
    else:
        record = await _fetch_offline_report(session, definition, period, target_dir,
                                             client_dir, record, force=force,
                                             check_only=False)

    if record.status == STATUS_OK and record.files:
        build_workbook(client_dir, record, client_name=client_name)
    upsert_return(client_dir, record)
    return record


async def _return_meta(session: GstSession, definition, period: Period,
                       cache: dict | None = None):
    """Filing status, ARN and dates from ``rolestatus`` when it answers.

    One call serves every report of a period (``cache`` keyed by period). A
    failure here is never fatal: an empty status simply means the generation
    check decides.
    """
    key = period.key
    if cache is not None and key in cache:
        arn, filed, due, statuses = cache[key]
        return arn.get(definition.code, ""), filed.get(definition.code, ""), \
            due.get(definition.code, ""), statuses.get(definition.code, "")

    body, _error = await portal_json(
        session,
        f"https://{RETURN_HOST}/returns/auth/api/rolestatus?rtn_prd={period.key}",
        attempts=2, recover=session.open_returns)
    statuses: dict[str, str] = {}
    arn: dict[str, str] = {}
    filed: dict[str, str] = {}
    due: dict[str, str] = {}
    if isinstance(body, dict):
        try:
            users = body.get("data", {}).get("user", [])
        except AttributeError:
            users = []
        for user in users if isinstance(users, list) else []:
            for item in (user or {}).get("returns", []) or []:
                code = str(item.get("return_ty", "")).upper()
                if not code:
                    continue
                statuses[code] = str(item.get("status", "") or "")
                arn[code] = str(item.get("arn") or "")
                filed[code] = str(item.get("dof") or "")
                due[code] = str(item.get("due_dt") or item.get("duedt") or "")
    if cache is not None:
        cache[key] = (arn, filed, due, statuses)
    # Statements are read-only: an unfiled status means nothing to gate on.
    return arn.get(definition.code, ""), filed.get(definition.code, ""), \
        due.get(definition.code, ""), statuses.get(definition.code, "")


def entry_status(portal_status: str, requires_filing: bool) -> str:
    """``FIL`` / ``NF`` style portal status mapped for the report list."""
    value = str(portal_status or "").upper()
    if value == "FIL":
        return "FIL"
    if not requires_filing:
        return "READY"
    return value or "READY"


async def check_availability(session: GstSession, periods: list[Period],
                             codes: list[str]) -> dict[str, dict]:
    """Return ``{"period|code": {"status": ..., "arn": ...}}``."""
    out: dict[str, dict] = {}
    for period in periods:
        payload = await session.get_json(
            f"https://{RETURN_HOST}/returns/auth/api/rolestatus?rtn_prd={period.key}")
        body = payload.get("body") or {}
        users = body.get("data", {}).get("user", []) if isinstance(body, dict) else []
        statuses = {}
        for user in users if isinstance(users, list) else []:
            for item in (user or {}).get("returns", []) or []:
                statuses[str(item.get("return_ty", "")).upper()] = item
        for code in codes:
            item = statuses.get(code.upper(), {})
            out[f"{period.key}|{code.upper()}"] = {
                "status": str(item.get("status", "") or ""),
                "arn": str(item.get("arn", "") or ""),
            }
    return out


# --------------------------------------------------------------------------
# Ledgers
# --------------------------------------------------------------------------

LEDGER_APIS = {
    "CASH": (PAYMENT_HOST, "/payment/auth/api/cashdetls", "dates"),
    "CREDIT": (RETURN_HOST, "/returns/auth/api/itcdtls", "dates"),
    "LIABILITY_I": (RETURN_HOST, "/returns/auth/api/retdtl", "periods"),
    "LIABILITY_II": (RETURN_HOST, "/returns/auth/api/getopenliabilities", "none"),
    "REVERSAL": (RETURN_HOST, "/returns/auth/internalapi/getRevRclmDetls", "dates"),
    "RCM": (RETURN_HOST, "/returns/auth/internalapi/getRcmDetls", "dates"),
    "NEGATIVE_LIABILITY": ("statement.gst.gov.in",
                           "/ledgersw/auth/api/getnegliabdetfor3B", "dates"),
}


def ledger_url(code: str, start: date, end: date, client: dict) -> str:
    gstin = str(client.get("gstin") or client.get("gst_username") or "")
    if code == "CASH":
        return (f"https://{PAYMENT_HOST}/payment/auth/api/cashdetls"
                f"?fdate={start:%d/%m/%Y}&tdate={end:%d/%m/%Y}")
    if code == "CREDIT":
        return (f"https://{RETURN_HOST}/returns/auth/api/itcdtls"
                f"?fdate={start:%d/%m/%Y}&tdate={end:%d/%m/%Y}")
    if code == "REVERSAL":
        return (f"https://{RETURN_HOST}/returns/auth/internalapi/getRevRclmDetls"
                f"?fdate={start:%d/%m/%Y}&tdate={end:%d/%m/%Y}")
    if code == "RCM":
        return (f"https://{RETURN_HOST}/returns/auth/internalapi/getRcmDetls"
                f"?fdate={start:%d/%m/%Y}&tdate={end:%d/%m/%Y}")
    if code == "LIABILITY_I":
        # Confirmed live: the portal wants MMYYYY here (042026), and rejects
        # the DD/MM/YYYY and MM/YYYY forms.
        return (f"https://{RETURN_HOST}/returns/auth/api/retdtl"
                f"?fdate={start:%m%Y}&to_dt={end:%m%Y}&gstin={gstin}")
    if code == "LIABILITY_II":
        return f"https://{RETURN_HOST}/returns/auth/api/getopenliabilities"
    if code == "NEGATIVE_LIABILITY":
        # Confirmed live: this page calls getnegliabdetfor3B with fromdate/todate.
        return (f"https://statement.gst.gov.in/ledgersw/auth/api/"
                f"getnegliabdetfor3B?fromdate={start:%d/%m/%Y}"
                f"&todate={end:%d/%m/%Y}")
    return ""


async def download_ledger(session: GstSession, client_dir: str, client: dict,
                          code: str, start: date, end: date, *,
                          code_windows: bool = True, force: bool = False) -> list[dict]:
    """Fetch one ledger over a date range, chunked to the portal's 12 months.

    Each window is stored as a raw JSON/CSV file plus an app-built workbook,
    and remembered as a ``ReturnRecord`` so the Returns page lists it like any
    other report.
    """
    windows = ledger_windows(start, end) if code_windows else [(start, end)]
    results = []
    gstin = str(client.get("gstin") or client.get("gst_username") or "")
    if code == "CASH" and windows and not await session.open_cash_ledger():
        session.log("[GST] Cash ledger page not reachable")
    elif code == "NEGATIVE_LIABILITY" and windows and \
            not await session.open_negative_liability():
        session.log("[GST] Negative liability page not reachable")
    elif code not in {"CASH", "NEGATIVE_LIABILITY"} and windows:
        # Credit, liability, reversal and RCM are all served from the returns
        # host, so the page must be sitting on that dashboard.
        await session.open_returns()
    definition = get_report(code.upper())
    for window_start, window_end in windows:
        period_key = f"{window_start:%Y%m%d}-{window_end:%Y%m%d}"
        existing = get_return(client_dir, _fy_of(window_start), definition.code,
                              gstin, period_key)
        if existing is not None and record_complete(client_dir, existing) and not force:
            results.append({"ledger": code, "status": STATUS_OK,
                            "path": "", "message": "already saved",
                            "rows": 0})
            continue
        url = ledger_url(code, window_start, window_end, client)
        if not url:
            results.append({"ledger": code, "status": STATUS_NOT_APPLICABLE,
                            "message": "Route not captured yet"})
            continue
        body, error = await portal_json(session, url, attempts=3,
                                        recover=session.open_returns)
        status = STATUS_OK
        message = ""
        if body is None:
            status, message = STATUS_FAILED, error or "No response"
        else:
            rows = _ledger_rows(body if isinstance(body, dict) else {})
            if _no_data(body if isinstance(body, dict) else {}) or not rows:
                status, message = STATUS_NOT_APPLICABLE, "No records in this window"
        if status != STATUS_OK:
            results.append({"ledger": code, "status": status, "message": message})
            continue
        fy_key = _fy_of(window_start)
        target = ledger_path(client_dir, fy_key, code, gstin,
                             window_start.isoformat(), window_end.isoformat())
        _write_json(target, body)
        record = ReturnRecord(
            report_uid=report_uid(os.path.basename(client_dir), gstin, code,
                                  period_key),
            client_key=os.path.basename(client_dir), gstin=gstin, fy_key=fy_key,
            period_key=period_key,
            report_code=code, status=STATUS_OK, fetched_at=_now(),
            source_host=definition.host,
            portal_status="READY",
            provenance=Provenance(host=definition.host,
                                  endpoint_path=url.split("?")[0],
                                  params={"from": window_start.isoformat(),
                                          "to": window_end.isoformat()}),
        )
        attach_file(client_dir, record.files, target, format="json")
        build_ledger_workbook(client_dir, record)
        upsert_return(client_dir, record)
        results.append({"ledger": code, "status": status, "path": target,
                        "message": message, "rows": len(rows)})
    return results


def build_ledger_workbook(client_dir: str, record: ReturnRecord) -> str | None:
    """Write the ledger workbook beside its stored file."""
    from core.gst_returns.ledger_tables import ledger_tables
    from core.gst_returns.query import load_payload
    from core.gst_returns.workbook import write_workbook
    try:
        payload = load_payload(client_dir, record)
    except Exception:
        payload = None
    if payload is None:
        return None
    tables = ledger_tables(payload, record.report_code, gstin=record.gstin)
    paths = [os.path.join(client_dir, item.rel_path.replace("/", os.sep))
             for item in record.files]
    folder = os.path.dirname(paths[0]) if paths else client_dir
    name = f"{record.report_code}_{safe_segment(record.gstin)}_{record.period_key}.xlsx"
    target = dedupe_path(folder, name)
    header = {
        "Ledger": get_report(record.report_code).display,
        "GSTIN": record.gstin,
        "From": record.period_key.split("-")[0],
        "To": record.period_key.split("-")[-1],
        "Source": "GST portal (Excel built by the app)",
    }
    try:
        write_workbook(target, tables, {k: v for k, v in header.items() if v})
    except Exception:
        return None
    attach_file(client_dir, record.files, target, format="xlsx", origin="built")
    return target


def _ledger_rows(payload: dict) -> list:
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("tr", "transactions", "rows"):
            if isinstance(data.get(key), list):
                return data[key]
    for key in ("tr", "transactions", "rows"):
        if isinstance(payload.get(key), list):
            return payload[key]
    return []


def _fy_of(day: date) -> str:
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{str(start + 1)[-2:]}"
