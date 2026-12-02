"""Portal client for GST returns and ledgers (F-51, WS0/WS2).

Every call runs inside the logged-in portal tab: the GST WAF rejects plain
HTTP requests, so the browser's own session has to make the call. Nothing in
this module prints or stores credentials, captcha text, cookies or signed
download URLs.
"""

from __future__ import annotations

import asyncio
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


@dataclass
class GstSession:
    """One logged-in portal tab plus the hosts it can reach."""

    page: Page
    log: callable = field(default=lambda _msg: None)
    _host_ready: dict = field(default_factory=dict)

    async def get_json(self, url: str, timeout_ms: int = 60000) -> dict:
        """GET a portal JSON URL from inside the current page."""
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
        """Download a portal file through the browser context's session."""
        try:
            response = await self.page.context.request.get(url, timeout=120000,
                                                           fail_on_status_code=False)
            body = await response.body()
            if response.status != 200 or not body:
                return False
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(body)
            return True
        except Exception as exc:
            self.log(f"[GST] Download failed: {str(exc)[:100]}")
            return False

    async def open_welcome(self) -> None:
        for _ in range(2):
            try:
                await self.page.goto(WELCOME_URL, wait_until="domcontentloaded",
                                     timeout=60000)
                await self.page.wait_for_timeout(2500)
                if "fowelcome" in self.page.url:
                    return
            except Exception:
                await self.page.wait_for_timeout(1500)
        self.log("[GST] Welcome page not reached; continuing anyway.")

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

    async def open_returns(self) -> bool:
        """Reach the returns dashboard, the host that owns the report APIs."""
        if "return.gst.gov.in" in self.page.url and "dashboard" in self.page.url:
            return True
        for label in ("RETURN DASHBOARD", "CONTINUE TO DASHBOARD"):
            if await self.click_text(label):
                await self.page.wait_for_timeout(6000)
                break
        target = next((p for p in self.page.context.pages
                       if "return.gst.gov.in" in p.url), None)
        if target is not None:
            self.page = target
        if "return.gst.gov.in" not in self.page.url:
            self.log("[GST] Returns dashboard not opened by click; trying the URL.")
            try:
                await self.page.goto(DASHBOARD_URL, wait_until="domcontentloaded",
                                     timeout=60000)
                await self.page.wait_for_timeout(4000)
            except Exception:
                return False
        return "return.gst.gov.in" in self.page.url and "accessdenied" not in self.page.url

    async def open_gstr2b(self) -> bool:
        if "gstr2b.gst.gov.in" in self.page.url:
            return True
        await self.open_welcome()
        for label in ("GSTR-2B", "GSTR2B", "Auto-drafted ITC"):
            if await self.click_text(label):
                await self.page.wait_for_timeout(6000)
                break
        target = next((p for p in self.page.context.pages
                       if "gstr2b.gst.gov.in" in p.url), None)
        if target is not None:
            self.page = target
        if "gstr2b.gst.gov.in" not in self.page.url:
            try:
                await self.page.goto(GSTR2B_URL, wait_until="domcontentloaded",
                                     timeout=60000)
                await self.page.wait_for_timeout(4000)
            except Exception:
                return False
        return ("gstr2b.gst.gov.in" in self.page.url
                and "accessdenied" not in self.page.url)

    async def open_cash_ledger(self) -> bool:
        if "payment.gst.gov.in" in self.page.url:
            return True
        await self.open_welcome()
        if not await self.click_text("Electronic Cash Ledger"):
            try:
                await self.page.goto(PAYMENT_LEDGER_URL, wait_until="domcontentloaded",
                                     timeout=60000)
                await self.page.wait_for_timeout(3500)
            except Exception:
                return False
        target = next((p for p in self.page.context.pages
                       if "payment.gst.gov.in" in p.url), None)
        if target is not None:
            self.page = target
        await self.page.wait_for_timeout(1500)
        return ("payment.gst.gov.in" in self.page.url
                and "accessdenied" not in self.page.url)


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


def _generation_state(payload) -> tuple[str, list[str], str]:
    """Classify an offline-generate response into (state, urls, message)."""
    if not isinstance(payload, dict):
        return "failed", [], "no response"
    if payload.get("status") not in (1, "1", True):
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        return "failed", [], str(error.get("message") or payload.get("message") or "")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    status = data.get("status")
    urls = [str(url) for url in (data.get("url") or []) if url]
    message = str(data.get("msg") or "")
    if status == 1:
        return "pending", urls, message or "Portal is preparing the file"
    if urls:
        return "ready", urls, message
    return "pending", urls, message or "Portal is preparing the file"


# --------------------------------------------------------------------------
# Returns
# --------------------------------------------------------------------------

async def _fetch_offline_report(session: GstSession, definition, period: Period,
                                target_dir: str, client_dir: str,
                                record: ReturnRecord, *, force: bool,
                                check_only: bool) -> ReturnRecord:
    base = (f"https://{definition.host}{definition.path}"
            f"?rtn_typ={definition.code}&rtn_prd={period.key}")
    check = await session.get_json(f"{base}&flag=0")
    state, urls, message = _generation_state(check)
    if state == "failed" and _no_data(check):
        state, message = "no_data", "No data for this period"
    if state != "ready" and not check_only and state != "no_data":
        request = await session.get_json(f"{base}&flag=1")
        state, urls, message = _generation_state(request)
        if state == "pending":
            record.status = STATUS_PENDING
            record.error_message = message
            session.log(f"[GST] {definition.display} {period.key}: {message}")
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
        extracted = _extract(zip_target, target_dir)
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
    summary = await session.get_json(
        f"https://{RETURN_HOST}/returns/auth/api/gstr3b/summary?rtn_prd={period.key}")
    if summary.get("status") != 200 or not isinstance(summary.get("body"), dict):
        record.status = STATUS_FAILED
        record.error_message = "3B summary not available"
        return record
    if _no_data(summary.get("body")):
        record.status = STATUS_NOT_APPLICABLE
        return record
    payable = await session.get_json(
        f"https://{RETURN_HOST}/returns/auth/api/gstr3b/taxpayble?rtn_prd={period.key}")
    combined = dict(summary["body"])
    data = dict(combined.get("data") or {})
    body = payable.get("body")
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        data["taxpayble"] = body["data"]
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
    first = await session.get_json(base)
    body = first.get("body")
    if first.get("status") != 200 or not isinstance(body, dict):
        record.status = STATUS_FAILED
        record.error_message = "GSTR-2B not available"
        return record
    if str(body.get("status_cd")) == "0" or _no_data(body):
        record.status = STATUS_NOT_APPLICABLE
        record.error_message = "GSTR-2B not generated for this period"
        return record
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    file_count = int(data.get("fc") or 0)
    parts = [("main", body)]
    for index in range(1, file_count + 1):
        extra = await session.get_json(f"{base}&fn={index}")
        if isinstance(extra.get("body"), dict):
            parts.append((f"f{index}", extra["body"]))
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
    """Build the Excel workbook beside the stored JSON, if the JSON is there."""
    json_files = [os.path.join(client_dir, item.rel_path.replace("/", os.sep))
                  for item in record.files if item.format == "json"]
    json_files = [path for path in json_files if os.path.isfile(path)]
    if not json_files:
        return None
    import json
    tables: list[ReportTable] = []
    for path in json_files:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            continue
        tables.extend(tables_for(record.report_code, payload))
    if not tables:
        return None
    target_dir = os.path.dirname(json_files[0])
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
                          client_name: str = "", force: bool = False) -> ReturnRecord:
    """Fetch one report for one period and store it with its workbook."""
    definition = get_report(report_code.upper())
    gstin = str(client.get("gstin") or client.get("gst_username") or "")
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
    record.arn, record.filed_on, record.due_on, record.portal_status = \
        await _return_meta(session, definition, period)

    existing = get_return(client_dir, period.fy_key, definition.code, gstin,
                          period.key)
    if existing is not None and record_complete(client_dir, existing) and not force:
        session.log(f"[GST] {definition.display} {period.key} already saved")
        return existing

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


async def _return_meta(session: GstSession, definition, period: Period):
    """Filing status, ARN and dates from ``rolestatus`` when it answers."""
    payload = await session.get_json(
        f"https://{RETURN_HOST}/returns/auth/api/rolestatus?rtn_prd={period.key}")
    body = payload.get("body")
    status = filing_status(body, definition.code)
    arn = filed = due = ""
    try:
        users = body.get("data", {}).get("user", [])
        for user in users:
            for item in (user or {}).get("returns", []) or []:
                if str(item.get("return_ty", "")).upper() != definition.code:
                    continue
                arn = str(item.get("arn") or "")
                filed = str(item.get("dof") or "")
                due = str(item.get("duedt") or "")
    except AttributeError:
        pass
    # Statements are read-only: an unfiled status simply means nothing to gate.
    return arn, filed, due, status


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
    "REVERSAL": (RETURN_HOST, "/returns/auth/internalapi/getRevRclmDetls", "dates"),
    "RCM": (RETURN_HOST, "/returns/auth/internalapi/getRcmDetls", "dates"),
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
        return (f"https://{RETURN_HOST}/returns/auth/api/retdtl"
                f"?fdate={start:%m%Y}&to_dt={end:%m%Y}&gstin={gstin}")
    if code == "LIABILITY_II":
        return (f"https://{RETURN_HOST}/returns/auth/api/getopenliabilities")
    return ""


async def download_ledger(session: GstSession, client_dir: str, client: dict,
                          code: str, start: date, end: date, *,
                          code_windows: bool = True) -> list[dict]:
    """Fetch one ledger over a date range, chunked to the portal's 12 months."""
    windows = ledger_windows(start, end) if code_windows else [(start, end)]
    results = []
    if code == "CASH" and not await session.open_cash_ledger():
        session.log("[GST] Cash ledger page not reachable")
    for window_start, window_end in windows:
        url = ledger_url(code, window_start, window_end, client)
        if not url:
            results.append({"ledger": code, "status": STATUS_NOT_APPLICABLE,
                            "message": "Route not captured yet"})
            continue
        payload = await session.get_json(url, timeout_ms=90000)
        body = payload.get("body")
        status = STATUS_OK
        message = ""
        if not isinstance(body, dict):
            status, message = STATUS_FAILED, "No response"
        elif _no_data(body) or not _ledger_rows(body):
            status, message = STATUS_NOT_APPLICABLE, "No records in this window"
        if status == STATUS_OK:
            gstin = str(client.get("gstin") or client.get("gst_username") or "")
            target = ledger_path(client_dir, _fy_of(window_start), code, gstin,
                                 window_start.isoformat(), window_end.isoformat())
            _write_json(target, body)
            results.append({"ledger": code, "status": status,
                            "path": target, "message": message,
                            "rows": len(_ledger_rows(body))})
        else:
            results.append({"ledger": code, "status": status, "message": message})
    return results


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
