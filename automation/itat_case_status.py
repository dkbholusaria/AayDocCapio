"""Fetch ITAT case status / next hearing using Playwright.

Designed for app integration: fills form, solves audio captcha with
``audio_captcha.py`` (strict 6-char gate + AJAX pre-verify), returns
structured result rows including Date of Next Hearing. Does not click
"More Details".
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Callable

from playwright.async_api import async_playwright

CASESTATUS_URL = "https://itat.gov.in/judicial/casestatus"
ACCORDION = "button:has-text('Search by Appeal Number')"
_REFRESH_JS = "() => { const img=document.getElementById('captchaImage'); if(img) img.src='https://itat.gov.in/captcha/show?rnd='+Date.now(); }"

BENCH_OPTIONS = [
    ("Agra", "203"), ("Ahmedabad", "205"), ("Allahabad", "207"), ("Amritsar", "209"),
    ("Bangalore", "211"), ("Chandigarh", "215"), ("Chennai", "217"), ("Cochin", "219"),
    ("Cuttack", "221"), ("Dehradun", "260"), ("Delhi", "201"), ("Guwahati", "223"),
    ("Hyderabad", "225"), ("Indore", "227"), ("Jabalpur", "229"), ("Jaipur", "231"),
    ("Jodhpur", "233"), ("Kolkata", "235"), ("Lucknow", "237"), ("Mumbai", "199"),
    ("Nagpur", "239"), ("Panaji", "241"), ("Patna", "243"), ("Pune", "245"),
    ("Raipur", "247"), ("Rajkot", "249"), ("Ranchi", "251"), ("Surat", "256"),
    ("Varanasi", "258"), ("Visakhapatnam", "253"),
]
TYPE_OPTIONS = [
    ("Income Tax Appeal", "ITA"), ("Cross Objection", "CO"),
    ("Income Tax (Search & Seizure) Appeal", "ITSSA"),
    ("Income Tax (Transfer Pricing) Appeal", "ITTPA"),
    ("Income Tax (International Taxation) Appeal", "ITITA"),
    ("Wealth Tax Appeal", "WTA"), ("Black Money Appeal", "BMA"),
    ("Gift Tax Appeal", "GTA"), ("Stay Application", "SA"),
    ("Miscellaneous Application", "MA"),
]


def _digits(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


async def _select(page, selector, value):
    value = str(value or "").strip()
    if not value:
        return
    try:
        await page.select_option(selector, value=value)
        return
    except Exception:
        pass
    await page.select_option(selector, label=value)


async def _fill_form(page, bench, appeal_type, appeal_number, year):
    if not await page.locator("#app_number").is_visible():
        await page.click(ACCORDION)
        await page.wait_for_selector("#app_number", state="visible", timeout=30000)
    await _select(page, "#bench_name_1", bench)
    await _select(page, "#app_type_1", appeal_type)
    await page.fill("#app_number", _digits(appeal_number))
    await _select(page, "#app_year_1", str(year))
    try:
        await page.fill("#hp", "")
    except Exception:
        pass


async def fetch_itat_case_status(*, bench: str, appeal_type: str, appeal_number: str, year: str,
                                  max_attempts: int = 6, pace_ms: int = 4000,
                                  wait_ms: int = 3500, wall_limit_s: int = 240,
                                  headless: bool = True,
                                  log: Callable[[str], None] | None = None) -> dict:
    log = log or (lambda _: None)
    dialogs: list[str] = []

    def on_dialog(dialog):
        dialogs.append(dialog.message)
        log(f"[ITAT] dialog: {dialog.message}")
        asyncio.create_task(dialog.accept())

    try:
        from automation import audio_captcha
    except Exception:
        try:
            import audio_captcha  # type: ignore
        except Exception as e:
            return {"ok": False, "reason": f"audio-captcha-unavailable:{e.__class__.__name__}", "rows": [], "dialogs": []}

    t0 = time.monotonic()
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        context = await browser.new_context(ignore_https_errors=True)
        page = await context.new_page()
        page.on("dialog", on_dialog)
        try:
            await page.goto(CASESTATUS_URL, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(2500)
            await _fill_form(page, bench, appeal_type, appeal_number, year)

            for attempt in range(1, max_attempts + 1):
                if time.monotonic() - t0 > wall_limit_s:
                    return {"ok": False, "reason": "wall-limit", "rows": [], "dialogs": dialogs}
                dialogs.clear()
                try:
                    await page.fill("#captcha", "")
                except Exception:
                    pass

                audio = await page.evaluate("""async ()=>{const r=await fetch('https://itat.gov.in/captcha/listen/',{credentials:'include'}); const b=await r.arrayBuffer(); return Array.from(new Uint8Array(b));}""")
                audio = bytes(audio)
                res = await asyncio.to_thread(audio_captcha.solve_audio_bytes, audio)
                candidates = []
                for c in [res.get("code")] + list(res.get("candidates") or []):
                    c = (c or "").strip().upper()
                    if re.fullmatch(r"[A-Z0-9]{6}", c) and c not in candidates:
                        candidates.append(c)

                chosen = ""
                for cand in candidates[:3]:
                    ok = await page.evaluate("""async (code)=>{const csrf=document.querySelector('#csrftkn1')?.value||''; const r=await fetch('/Ajax/checkCaptcha',{method:'POST',credentials:'include',headers:{'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','X-Requested-With':'XMLHttpRequest','X-CSRF-TOKEN':csrf},body:'captcha='+encodeURIComponent(code)}); const j=await r.json().catch(()=>null); return j?.rslt==='true';}""", cand)
                    if ok:
                        chosen = cand
                        break
                log(f"[ITAT] attempt {attempt}: candidates={candidates} chosen={chosen or '-'} reason={res.get('reason')}")
                if not chosen:
                    await page.evaluate(_REFRESH_JS)
                    await page.wait_for_timeout(pace_ms)
                    continue

                await page.fill("#captcha", chosen)
                await page.click("#b1")
                await page.wait_for_timeout(max(wait_ms, 1000))

                if any("valid captcha" in d.lower() or "captcha" in d.lower() for d in dialogs):
                    await page.evaluate(_REFRESH_JS)
                    await page.wait_for_timeout(pace_ms)
                    continue

                info = await page.evaluate("""() => {
                  const root = document.querySelector('#results') || document.querySelector('#collapseOne');
                  if (!root) return {hasRows:false, rows:[], text:''};
                  const text = (root.innerText || '').trim();
                  const tables = Array.from(root.querySelectorAll('table'));
                  let target = null;
                  for (const t of tables) {
                    const txt = (t.innerText || '').toLowerCase();
                    if (txt.includes('appeal number') && (txt.includes('date of next hearing') || txt.includes('case status'))) { target = t; break; }
                  }
                  if (!target) target = tables[0];
                  if (!target) return {hasRows:false, rows:[], text};
                  const trs = Array.from(target.querySelectorAll('tr'));
                  const headers = Array.from(trs[0]?.querySelectorAll('th,td') || []).map(x => (x.innerText||'').replace(/\\s+/g,' ').trim());
                  const h = n => headers.findIndex(x => x.toLowerCase().includes(n));
                  const iA=h('appeal number'), iP=h('parties'), iN=h('next hearing'), iS=h('case status'), iB=h('alpha bench'), iM=h('more details');
                  const rows=[];
                  for (const tr of trs.slice(1)) {
                    const cells=Array.from(tr.querySelectorAll('td')).map(x => (x.innerText||'').replace(/\\s+/g,' ').trim());
                    if (!cells.some(Boolean)) continue;
                    const more = tr.querySelector('a[href*="casedetails"], a');
                    rows.push({
                      appeal_number: iA>=0?cells[iA]:'',
                      parties: iP>=0?cells[iP]:'',
                      next_hearing: iN>=0?cells[iN]:'',
                      case_status: iS>=0?cells[iS]:'',
                      bench: iB>=0?cells[iB]:'',
                      details_url: more ? (more.href || '') : '',
                    });
                  }
                  return {hasRows: rows.length>0, rows, text};
                }""")
                if info.get("hasRows"):
                    return {"ok": True, "reason": "result", "rows": info.get("rows") or [], "dialogs": dialogs}
                text = (info.get("text") or "").lower()
                if any(m in text for m in ["no record", "no data", "not found", "no such"]):
                    return {"ok": True, "reason": "no-record", "rows": [], "dialogs": dialogs}
                await page.evaluate(_REFRESH_JS)
                await page.wait_for_timeout(pace_ms)

            return {"ok": False, "reason": "exhausted", "rows": [], "dialogs": dialogs}
        finally:
            await browser.close()
