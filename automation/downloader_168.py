import os, asyncio, re, time
from playwright.async_api import Page, Locator
from automation.downloader import update_browser_status
from automation.diagnostics import capture_failure
from automation.fs_util import is_present
from utils import migrate_flat_docs_to_subfolders, migrate_168_subfolder_name


async def _open_hamburger(page: Page, log_callback):
    try:
        await page.evaluate("window.scrollTo(0, 0)")
        await asyncio.sleep(0.5)
    except Exception:
        pass
    for sel in ("#hamburgerOpen", "button[aria-label*='menu' i]", ".hamburger"):
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=500):
                log_callback(f"[168] Opening hamburger menu: {sel}")
                try:
                    await btn.click(timeout=3000)
                except Exception:
                    await btn.click(force=True, timeout=3000)
                await asyncio.sleep(1)
                return
        except Exception:
            continue


async def _click_efile_168(page: Page, log_callback) -> None:
    """e-File is a stock Angular Material MatMenuTrigger, which opens on
    CLICK natively — see automation/_nav_helpers.py's matching function for
    the full writeup (a live diagnostics capture confirmed .hover() can
    "succeed" per Playwright without the menu actually opening). Retries the
    full wait+click cycle — dashboard Angular nav may take time to mount
    even after the overlay clears."""
    for _attempt in range(4):
        try:
            efile = page.locator("//*[normalize-space(.)='e-File']").first
            await efile.wait_for(state="visible", timeout=30000)
            await efile.click(timeout=10000)
            return
        except Exception:
            if _attempt == 3:
                await capture_failure(page, log_callback, "168_efile_hover_failed")
                raise
            log_callback(f"[168] e-File menu not ready (attempt {_attempt + 1}/4) — waiting...")
            try:
                await page.keyboard.press("Escape")
                await page.evaluate("window.scrollTo(0, 0)")
            except Exception:
                pass
            await asyncio.sleep(5)


# Exact label historically shipped on the ITD e-File -> Income Tax Returns
# submenu. Kept as the first matcher, but NOT required: the live portal has
# rendered this item as a `button` or an `a`, and its label has drifted
# (e.g. dropping the ", Income Tax Act 2025" suffix), which used to make
# `view_168.wait_for(...)` time out with no evidence saved. See issue #57.
VIEW_FORM168_LABEL = "View Form 168, Income Tax Act 2025"


def view_form168_matchers() -> list[dict]:
    """Ordered (selector, has_text) matchers for the 'View Form 168' e-File
    menu item, most specific first. `has_text=None` means no text filter.
    Tag-agnostic (`.mat-mdc-menu-item` covers both `button` and `a`); the
    final XPath fallback drops the Angular-Material class requirement
    entirely so a portal markup change can't hide the item."""
    return [
        {"selector": ".mat-mdc-menu-item", "has_text": VIEW_FORM168_LABEL},
        {"selector": ".mat-mdc-menu-item",
         "has_text": re.compile(r"view\s+form\s+168", re.IGNORECASE)},
        {"selector": ".mat-mdc-menu-item",
         "has_text": re.compile(r"form\s+168", re.IGNORECASE)},
        # Some ITD portal versions don't label this 'View Form 168'; Form 168
        # IS the 'Annual Tax Statement' (ATS). The TY-2026-27+ entry is the
        # Form 168 one ('View ATS (TDS/TCS) from TY 2026-27'); 'up to AY
        # 2026-27' is Form 26AS. Observed live 2026-12-04. 'from TY' also
        # matches the portal's capitalisation drift ('From TY' vs 'from TY').
        {"selector": ".mat-mdc-menu-item",
         "has_text": re.compile(r"view\s+ats.*from\s+ty", re.IGNORECASE | re.DOTALL)},
        {"selector": ".mat-mdc-menu-item", "has_text": "from TY"},
        {"selector": "xpath=//*[contains(normalize-space(.), 'View Form 168')]",
         "has_text": None},
        {"selector": "xpath=//*[contains(@class, 'mat-mdc-menu-item')]"
                     "[contains(translate(normalize-space(.), "
                     "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
                     "'view ats')]"
                     "[contains(translate(normalize-space(.), "
                     "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
                     "'from ty')]", "has_text": None},
    ]


def _view_form168_candidates(page: Page) -> list[Locator]:
    return [page.locator(m["selector"], has_text=m["has_text"]).first
            if m["has_text"] is not None else page.locator(m["selector"]).first
            for m in view_form168_matchers()]


async def _wait_first_visible(candidates: list[Locator], timeout_ms: float) -> Locator:
    """Poll `candidates` and return the first currently-visible one.
    Unlike chaining `wait_for` per candidate, the total wait is bounded by
    `timeout_ms` no matter how many candidates there are."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        for cand in candidates:
            try:
                if await cand.is_visible():
                    return cand
            except Exception:
                pass
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Timeout {timeout_ms:.0f}ms exceeded: none of "
                               f"{len(candidates)} candidate(s) became visible")
        await asyncio.sleep(0.25)


async def _log_visible_menu_items(page: Page, log_callback, prefix: str = "[168]") -> None:
    """Log which menu items are actually on screen — evidence for label drift."""
    try:
        items = page.locator(".mat-mdc-menu-item:visible")
        n = await items.count()
        log_callback(f"{prefix} {n} visible menu item(s) at failure:")
        for i in range(min(n, 40)):
            try:
                txt = (await items.nth(i).inner_text()).strip().replace("\n", " ")
            except Exception:
                txt = ""
            log_callback(f"{prefix}   - {txt!r}")
    except Exception as e:
        log_callback(f"{prefix} Could not list visible menu items: {e}")


async def _find_view_form_168(page: Page, log_callback, timeout_ms: int = 30000) -> Locator:
    """Find the 'View Form 168' e-File menu item, retrying the full
    re-hover / re-open cycle (like `_click_efile_168` and
    `hover_to_income_tax_returns`) and trying tag/label-tolerant matchers.
    On final failure, saves diagnostics + logs what's actually visible."""
    attempts = 4
    deadline = time.monotonic() + timeout_ms / 1000.0
    last_err: Exception | None = None
    for attempt in range(attempts):
        returns = page.locator("//*[text()='Income Tax Returns']").first
        try:
            await returns.hover()  # (re-)trigger the nested CDK submenu
        except Exception:
            pass
        await asyncio.sleep(1.0 if attempt == 0 else 1.5)
        window = max(1.0, min(8.0, deadline - time.monotonic()))
        try:
            return await _wait_first_visible(_view_form168_candidates(page), window * 1000)
        except Exception as e:
            last_err = e
        if attempt == attempts - 1:
            break
        log_callback(f"[168] View Form 168 not ready (attempt {attempt + 1}/{attempts}) — "
                     f"reopening e-File...")
        try:
            await page.keyboard.press("Escape")
            await asyncio.sleep(1)
        except Exception:
            pass
        try:
            await _click_efile_168(page, log_callback)
            await asyncio.sleep(1.0)
        except Exception:
            pass
        try:
            await page.locator("//*[text()='Income Tax Returns']").first.wait_for(
                state="visible", timeout=10000)
        except Exception:
            pass
    await _log_visible_menu_items(page, log_callback)
    await capture_failure(page, log_callback, "168_view_form168_menu_failed")
    raise last_err or TimeoutError("Timeout — View Form 168 menu item not found")


async def _enable_flutter_semantics(page: Page, log_callback):
    try:
        await page.evaluate(
            "document.querySelector('flt-semantics-placeholder')?.click()"
        )
        await asyncio.sleep(2)
        count = await page.locator("flt-semantics").count()
        log_callback(f"[168] Flutter semantics enabled — {count} flt-semantics element(s) found.")
        return count > 0
    except Exception as e:
        log_callback(f"[168] Could not enable Flutter semantics: {e}")
        return False


async def _log_semantics(page: Page, log_callback):
    try:
        elements = page.locator("flt-semantics[aria-label]")
        count = await elements.count()
        log_callback(f"[168] --- Semantics ({count} elements) ---")
        for i in range(min(count, 60)):
            el = elements.nth(i)
            lbl = await el.get_attribute("aria-label")
            role = await el.get_attribute("role") or ""
            box = await el.bounding_box()
            bstr = f"rect=({box['x']:.0f},{box['y']:.0f} {box['width']:.0f}×{box['height']:.0f})" if box else "rect=none"
            if lbl:
                log_callback(f"[168]   [{i}] role={role or'—'} {bstr} label={lbl!r}")
        log_callback(f"[168] --- End semantics ---")
    except Exception as e:
        log_callback(f"[168] Semantics dump failed: {e}")


async def _enable_coord_overlay(page: Page, log_callback):
    """Debug aid, opt-in only (see AAYDOC_168_COORD_DEBUG): overlays a
    fixed, always-on-top red label showing the live mouse position, so a
    human can hover the visible (non-headless) browser over each radio
    option and read off its real (x, y) — the same "red-dot sweep" method
    originally used to calibrate _select_radio()'s fallback coordinates.
    Purely visual — the code never reads this back, a human reports the
    numbers they see."""
    try:
        await page.evaluate("""() => {
            if (document.getElementById('__coord_overlay__')) return;
            const el = document.createElement('div');
            el.id = '__coord_overlay__';
            el.style.cssText = 'position:fixed;top:8px;left:8px;z-index:999999;' +
                'background:red;color:white;font:bold 16px monospace;' +
                'padding:4px 8px;border-radius:4px;pointer-events:none;';
            el.textContent = 'x, y';
            document.body.appendChild(el);
            window.addEventListener('mousemove', (e) => {
                el.textContent = e.clientX + ', ' + e.clientY;
            });
        }""")
        log_callback("[168] Coordinate overlay enabled — hover the visible browser to read live (x, y).")
    except Exception as e:
        log_callback(f"[168] Could not enable coordinate overlay: {e}")


async def _js_tap(page: Page, x: float, y: float, log_callback):
    """
    Dispatch touch+mouse events on the Flutter canvas (inside flt-glass-pane shadow DOM).
    Used for dropdown and listbox interactions where page.mouse.click() doesn't reach Flutter.
    """
    result = await page.evaluate(f"""() => {{
        const gp = document.querySelector('flt-glass-pane');
        if (!gp) return 'no flt-glass-pane';
        const target = gp.shadowRoot?.querySelector('canvas') || gp.shadowRoot?.firstElementChild || gp;
        const base = {{
            bubbles: true, cancelable: true, composed: true,
            clientX: {x}, clientY: {y},
            screenX: {x}, screenY: {y},
        }};
        target.dispatchEvent(new PointerEvent('pointermove', {{...base, pointerId:1, pointerType:'touch', isPrimary:true, pressure:0}}));
        target.dispatchEvent(new PointerEvent('pointerdown', {{...base, pointerId:1, pointerType:'touch', isPrimary:true, pressure:1}}));
        target.dispatchEvent(new MouseEvent('mousedown', {{...base, button:0, buttons:1}}));
        target.dispatchEvent(new PointerEvent('pointerup', {{...base, pointerId:1, pointerType:'touch', isPrimary:true, pressure:0}}));
        target.dispatchEvent(new MouseEvent('mouseup',  {{...base, button:0, buttons:0}}));
        target.dispatchEvent(new MouseEvent('click',    {{...base, button:0, buttons:0}}));
        return target.tagName;
    }}""")
    log_callback(f"[168] JS tap on {result} at ({x:.0f}, {y:.0f})")


async def _click_form168_card(page: Page, log_callback):
    """Click the Form 168 card on the TRACES 2.0 auth bridge dashboard by coordinates."""
    dims = await page.evaluate("""() => ({
        w: document.querySelector('flutter-view')?.clientWidth || window.innerWidth,
        h: document.querySelector('flutter-view')?.clientHeight || window.innerHeight
    })""")
    w, h = dims["w"], dims["h"]
    x = int(w * 0.264)
    y = int(h * 0.405)
    log_callback(f"[168] Canvas {w}×{h} — clicking Form 168 card at ({x}, {y})")
    await page.mouse.move(x, y)
    await asyncio.sleep(0.2)
    await page.mouse.click(x, y)


async def _find_dropdown_opener(page: Page) -> "Locator | None":
    """Find the Tax Year combo-box semantic across Flutter markup variants.

    Historically `flt-semantics[aria-label*='Select option']`; this TRACES 2.0
    build renders `role='button'` + a `combo box, collapsed` aria-label /
    'Tax Year ...' text instead (observed live 2026-12-04)."""
    candidates = [
        page.locator("flt-semantics[aria-label*='Select option']").first,
        page.locator("flt-semantics[aria-label*='combo box']").first,
        page.locator("flt-semantics[role='button'][aria-label*='Tax Year']").first,
        page.locator("flt-semantics[role='button']", has_text="Tax Year").first,
        page.locator("flt-semantics[aria-label*='Tax Year']").first,
    ]
    for cand in candidates:
        try:
            if await cand.count() and await cand.is_visible():
                return cand
        except Exception:
            continue
    for cand in candidates:
        try:
            if await cand.count():
                return cand
        except Exception:
            continue
    return None


async def _select_year(page: Page, tax_year: str, log_callback):
    """Open the Tax Year dropdown and select the target year via JS tap on canvas."""
    # Open dropdown — JS tap works for this Flutter widget. Locator is
    # tag/label-tolerant (see _find_dropdown_opener).
    el = await _find_dropdown_opener(page)
    if el is None:
        raise Exception("Tax Year dropdown opener not found (flt-semantics combo box)")
    await el.wait_for(state="attached", timeout=10000)
    box = await el.bounding_box()
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    log_callback(f"[168] Opening dropdown at ({cx:.0f}, {cy:.0f})")
    await _js_tap(page, cx, cy, log_callback)
    await asyncio.sleep(2.0)

    # Select the listbox item. Historically aria-label*='results available';
    # this build renders `<year> not selected 1 of 1`. Try, in order:
    #   1. 'results available' aria-label
    #   2. a semantic whose text contains the target year (listbox item),
    #      excluding the combo box itself — pick last (appended on top)
    #   3. keyboard ArrowDown+Enter
    listbox_el = page.locator("flt-semantics[aria-label*='results available']").first
    try:
        await listbox_el.wait_for(state="attached", timeout=3000)
        box = await listbox_el.bounding_box()
        if box and box["width"] > 0:
            item_cx = box["x"] + box["width"] / 2
            item_cy = box["y"] + box["height"] / 2
            log_callback(f"[168] Tapping year option at ({item_cx:.0f}, {item_cy:.0f})")
            await _js_tap(page, item_cx, item_cy, log_callback)
            await asyncio.sleep(1.5)
            log_callback(f"[168] Tax Year selected: {tax_year}")
            return
    except Exception:
        pass

    year_items = page.locator("flt-semantics", has_text=tax_year)
    try:
        cnt = await year_items.count()
        for idx in range(cnt - 1, -1, -1):
            cand = year_items.nth(idx)
            try:
                b = await cand.bounding_box()
            except Exception:
                b = None
            if b and b["width"] > 0 and b["height"] > 0:
                # skip the combo box itself (same rect as opener, wide 418)
                item_cx = b["x"] + b["width"] / 2
                item_cy = b["y"] + b["height"] / 2
                log_callback(f"[168] Tapping year '{tax_year}' at ({item_cx:.0f}, {item_cy:.0f})")
                await _js_tap(page, item_cx, item_cy, log_callback)
                await asyncio.sleep(1.5)
                log_callback(f"[168] Tax Year selected: {tax_year}")
                return
    except Exception:
        pass

    # Fallback: keyboard
    log_callback(f"[168] Listbox not found — trying ArrowDown+Enter")
    await page.keyboard.press("ArrowDown")
    await asyncio.sleep(0.3)
    await page.keyboard.press("Enter")
    await asyncio.sleep(1.0)
    log_callback(f"[168] Tax Year selected (keyboard): {tax_year}")


async def _select_radio(page: Page, label_text: str, log_callback):
    """
    Select a radio button using page.mouse.move()+click() at confirmed
    coordinates.

    BUG FIX (2026-09-22): confirmed live — the original coordinates
    (x=415, y=430/465/495/525) went stale; the radio group had drifted
    ~20px higher than when those were measured, so each click landed on
    the row below the one intended ("Download PDF" actually selected
    Excel, "Download Excel" actually selected Text — files saved under
    the wrong extension with the wrong content). A prior attempt to fix
    this via a live aria-label locator never worked (these radios never
    exposed matching Flutter semantics — confirmed: every run fell back
    to the fixed coordinates), so that approach was dropped. Re-measured
    live via the AAYDOC_168_COORD_DEBUG overlay (see _enable_coord_overlay)
    and updated below. If this drifts again, re-run with
    AAYDOC_168_COORD_DEBUG=1 to remeasure rather than guessing.
    """
    radio_xy = {
        "View Online":    (414, 412),
        "Download PDF":   (414, 444),
        "Download Excel": (414, 473),
        "Download Text":  (414, 507),
    }
    if label_text not in radio_xy:
        raise Exception(f"Unknown radio option: {label_text}")

    # Prefer LIVE geometry over hardcoded coordinates. On current TRACES 2.0
    # builds the radios are unlabeled `role='button'` semantics ~28px at x≈400
    # on the same row as a `Download PDF`/`Download Excel`/`Download Text`
    # label semantic; hardcoded y's have drifted (mis-selecting the row).
    # Find the label, then click the radio button on its row. Real Playwright
    # mouse is required — JS-dispatched events do NOT trigger Flutter radios
    # (and mouse coordinates differ from dispatched-event coordinates).
    clicked = await _click_radio_by_label(page, label_text, log_callback)
    if clicked:
        return

    x, y = radio_xy[label_text]
    log_callback(f"[168] Selecting radio '{label_text}' at hardcoded ({x}, {y})")
    await page.mouse.move(x, y)
    await asyncio.sleep(0.15)
    await page.mouse.click(x, y)
    await asyncio.sleep(0.3)
    log_callback(f"[168] Radio selected: {label_text}")


async def _click_radio_by_label(page: Page, label_text: str, log_callback) -> bool:
    """Click the radio `role='button'` on the same row as `label_text`.
    Returns True if a real mouse click was issued on a radio rect."""
    try:
        labels = page.get_by_text(label_text, exact=True)
        lcount = await labels.count()
        for li in range(lcount):
            lab = labels.nth(li)
            try:
                lbox = await lab.bounding_box()
            except Exception:
                lbox = None
            if not lbox or lbox["width"] <= 0 or lbox["height"] <= 0:
                continue
            lcy = lbox["y"] + lbox["height"] / 2
            # candidate radios: unlabeled small role=button semantics to the LEFT
            radios = page.locator("flt-semantics[role='button']")
            rcount = await radios.count()
            best = None
            for ri in range(rcount):
                r = radios.nth(ri)
                try:
                    rbox = await r.bounding_box()
                except Exception:
                    rbox = None
                if not rbox or rbox["width"] <= 0 or rbox["height"] <= 0:
                    continue
                if rbox["width"] > 48 or rbox["height"] > 48:
                    continue  # radios are small
                if (await r.get_attribute("aria-label")) or "":
                    continue
                rcy = rbox["y"] + rbox["height"] / 2
                if abs(rcy - lcy) > max(12.0, lbox["height"] / 2 + 6):
                    continue
                if rbox["x"] + rbox["width"] > lbox["x"] + 4:
                    continue  # radio sits left of its label
                best = rbox
                break
            if best:
                cx = best["x"] + best["width"] / 2
                cy = best["y"] + best["height"] / 2
                log_callback(f"[168] Selecting radio '{label_text}' at live ({cx:.0f}, {cy:.0f})")
                await page.mouse.move(cx, cy)
                await asyncio.sleep(0.15)
                await page.mouse.click(cx, cy)
                await asyncio.sleep(0.3)
                log_callback(f"[168] Radio selected: {label_text}")
                return True
            # no radio found on row — click the label itself with real mouse
            cx = lbox["x"] + min(8.0, lbox["width"] / 2)
            cy = lcy
            log_callback(f"[168] Radio not found; clicking label '{label_text}' at ({cx:.0f}, {cy:.0f})")
            await page.mouse.move(cx, cy)
            await asyncio.sleep(0.15)
            await page.mouse.click(cx, cy)
            await asyncio.sleep(0.3)
            log_callback(f"[168] Radio selected (label click): {label_text}")
            return True
    except Exception as e:
        log_callback(f"[168] Live radio detection failed for '{label_text}': {e}")
    return False


async def _click_proceed(page: Page, log_callback):
    """Click the Proceed button using its live semantics bounding box."""
    el = page.locator("flt-semantics[aria-label*='Proceed']").first
    try:
        await el.wait_for(state="attached", timeout=5000)
        box = await el.bounding_box()
        if box and box["width"] > 0:
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            log_callback(f"[168] Clicking Proceed at ({cx:.0f}, {cy:.0f})")
            await _js_tap(page, cx, cy, log_callback)
        else:
            raise Exception("zero-size bbox")
    except Exception:
        log_callback("[168] Proceed fallback — JS tap at (709, 585)")
        await _js_tap(page, 709, 585, log_callback)
    log_callback("[168] Clicked Proceed — waiting for download...")
    await update_browser_status(page, "TRACES 2.0: Waiting for download...")
    await asyncio.sleep(3)


async def _navigate_to_traces_2_0(page: Page, log_callback) -> Page:
    """One-time navigation to TRACES 2.0's Form 168 screen — everything up
    to (but not including) selecting a Tax Year, which is year-specific and
    belongs to the per-year step. F-14 (multi-year): this is the expensive/
    fragile part (e-File click + a new-tab TRACES 2.0 redirect + Flutter
    dashboard card click), so it runs ONCE per client regardless of how many
    TY years are requested; callers loop `_download_168_for_year()`
    afterward, which only reselects the Tax Year dropdown per year."""
    await _open_hamburger(page, log_callback)

    try:
        await page.locator(".customLoaderBackdrop").wait_for(state="hidden", timeout=30000)
    except Exception:
        pass

    log_callback("[168] Opening e-File menu...")
    await _click_efile_168(page, log_callback)
    await asyncio.sleep(1.0)

    log_callback("[168] Hovering over Income Tax Returns...")
    returns = page.locator("//*[text()='Income Tax Returns']").first
    for _attempt in range(4):
        try:
            await returns.wait_for(state="visible", timeout=15000)
            break
        except Exception:
            if _attempt == 3:
                await capture_failure(page, log_callback, "168_income_tax_returns_hover_failed")
                raise
            log_callback(f"[168] Income Tax Returns not ready (attempt {_attempt + 1}/4) — reopening e-File...")
            try:
                await page.keyboard.press("Escape")
                await asyncio.sleep(1)
            except Exception:
                pass
            await _click_efile_168(page, log_callback)
            await asyncio.sleep(1.0)
    await returns.hover()
    await asyncio.sleep(1.0)

    log_callback("[168] Clicking View Form 168 — waiting for TRACES 2.0 to load...")
    await update_browser_status(page, "168: Opening TRACES 2.0 portal...")
    # Tag/label-tolerant matching + retry + diagnostics (issue #57): the exact
    # `button.mat-mdc-menu-item` + full-label match timed out on live portal.
    view_168 = await _find_view_form_168(page, log_callback, timeout_ms=30000)

    try:
        async with page.context.expect_page(timeout=40000) as new_page_info:
            await view_168.click()
            try:
                confirm_btn = page.locator("button", has_text=re.compile(r"confirm|proceed", re.IGNORECASE)).first
                await confirm_btn.wait_for(state="visible", timeout=4000)
                await confirm_btn.click()
                log_callback("[168] Confirmed TRACES 2.0 redirect popup.")
            except Exception:
                pass
        traces2_page = await new_page_info.value
        await traces2_page.wait_for_load_state("domcontentloaded", timeout=40000)
        log_callback("[168] TRACES 2.0 opened in a new tab.")
    except Exception:
        traces2_page = page
        await page.wait_for_load_state("domcontentloaded", timeout=40000)
        log_callback("[168] TRACES 2.0 loaded in the same tab.")

    log_callback(f"[168] TRACES 2.0 URL: {traces2_page.url}")
    await update_browser_status(traces2_page, "TRACES 2.0: Connected.")

    screen = await traces2_page.evaluate("() => ({w: screen.width, h: screen.height})")
    await traces2_page.set_viewport_size({"width": screen["w"], "height": screen["h"]})

    if "authBridge" in traces2_page.url or "dashboard" in traces2_page.url:
        log_callback("[168] Auth bridge dashboard — clicking Form 168 card...")
        await update_browser_status(traces2_page, "TRACES 2.0: Navigating to Form 168...")
        for _attempt in range(5):
            await asyncio.sleep(3)
            await _click_form168_card(traces2_page, log_callback)
            await asyncio.sleep(3)
            if "authBridge" not in traces2_page.url and "dashboard" not in traces2_page.url:
                break
            log_callback(f"[168] Still on dashboard after attempt {_attempt + 1} — retrying...")
        await traces2_page.wait_for_load_state("domcontentloaded", timeout=30000)
        log_callback(f"[168] Now at: {traces2_page.url}")

    await update_browser_status(traces2_page, "TRACES 2.0: Loading Form 168 screen...")
    await _enable_flutter_semantics(traces2_page, log_callback)
    await _log_semantics(traces2_page, log_callback)

    return traces2_page


async def _download_168_for_year(traces2_page: Page, tax_year: str, download_dir: str,
                                  log_callback, pan: str = "", dob: str = "") -> tuple[bool, str, str]:
    """Downloads Form 168 PDF+Excel+TXT for ONE Tax Year, assuming
    `_navigate_to_traces_2_0()` has already landed on the Form 168 screen.
    Does NOT close `traces2_page` — the caller reuses it across years and
    closes it once at the end."""
    try:
        ty_str = tax_year.replace("-", "_")
        prefix = f"{pan}-" if pan else ""
        migrate_flat_docs_to_subfolders(download_dir, log_callback)
        migrate_168_subfolder_name(download_dir, log_callback)
        download_dir = os.path.join(download_dir, "168")
        os.makedirs(download_dir, exist_ok=True)

        # F-14 (#14): a closed Tax Year's Form 168 is immutable — skip any
        # artifact already on disk instead of re-fetching it from the portal.
        output_pdf = os.path.join(download_dir, f"{prefix}168-{ty_str}.pdf")
        output_xls = os.path.join(download_dir, f"{prefix}168-{ty_str}-itd.xlsx")
        output_txt = os.path.join(download_dir, f"{prefix}168-{ty_str}.txt")
        need_pdf = not is_present(output_pdf)
        need_xls = not is_present(output_xls)
        need_txt = not is_present(output_txt)
        if not (need_pdf or need_xls or need_txt):
            log_callback(
                f"[168] TY {tax_year} already present (PDF + Excel + TXT) — nothing to download")
            return True, "Already present (PDF + Excel + TXT)", output_txt
        for _needed, _path in ((need_pdf, output_pdf), (need_xls, output_xls), (need_txt, output_txt)):
            if not _needed:
                log_callback(f"[168] Already present — skipping: {os.path.basename(_path)}")

        # ── Select Tax Year (once per year — persists for all downloads) ─────
        log_callback(f"[168] Selecting Tax Year: {tax_year}")
        await update_browser_status(traces2_page, f"TRACES 2.0: Selecting TY {tax_year}...")
        await _select_year(traces2_page, tax_year, log_callback)

        # DIAGNOSTIC (2026-09-22): _select_radio()'s aria-label locator for
        # "Download PDF"/"Download Excel"/"Download Text" never matches live
        # (confirmed: every run falls back to the old fixed coordinates,
        # which download the wrong content under each filename) — dump the
        # live semantics right here, after the Tax Year is selected and
        # before any radio/format interaction, to see what's actually on
        # screen at the moment _select_radio() runs.
        await _log_semantics(traces2_page, log_callback)

        # DIAGNOSTIC, opt-in only (set AAYDOC_168_COORD_DEBUG=1 before
        # launching the app, and run with "Run in background" unchecked so
        # the browser is visible): overlays a live (x, y) mouse-position
        # readout and pauses so a human can hover each radio option by hand
        # and read off its real coordinates — same "red-dot sweep" method
        # originally used to calibrate the fallback coordinates below. Pause
        # length defaults to 2 minutes; override with
        # AAYDOC_168_COORD_DEBUG_SECONDS if that's still not enough.
        if os.environ.get("AAYDOC_168_COORD_DEBUG") == "1":
            await _enable_coord_overlay(traces2_page, log_callback)
            try:
                pause_s = int(os.environ.get("AAYDOC_168_COORD_DEBUG_SECONDS", "120"))
            except ValueError:
                pause_s = 120
            log_callback(f"[168] COORD DEBUG: hover each radio option now — pausing {pause_s}s...")
            await asyncio.sleep(pause_s)

        # ── PDF download ──────────────────────────────────────────────────────
        if need_pdf:
            log_callback("[168] Selecting Download PDF...")
            await update_browser_status(traces2_page, "TRACES 2.0: Downloading PDF...")
            await _select_radio(traces2_page, "Download PDF", log_callback)
            async with traces2_page.expect_download(timeout=60000) as dl_info:
                await _click_proceed(traces2_page, log_callback)
            await (await dl_info.value).save_as(output_pdf)
            log_callback(f"[Victory] Form 168 PDF downloaded: {os.path.basename(output_pdf)}")
            await asyncio.sleep(1)

        # ── Excel download (ITD native) ───────────────────────────────────────
        _saved_xls = output_xls if not need_xls else ""
        if need_xls:
            try:
                log_callback("[168] Selecting Download Excel...")
                await update_browser_status(traces2_page, "TRACES 2.0: Downloading Excel...")
                await _select_radio(traces2_page, "Download Excel", log_callback)
                async with traces2_page.expect_download(timeout=60000) as xls_dl_info:
                    await _click_proceed(traces2_page, log_callback)
                await (await xls_dl_info.value).save_as(output_xls)
                log_callback(f"[Victory] Form 168 Excel (ITD) downloaded: {os.path.basename(output_xls)}")
                _saved_xls = output_xls
            except Exception as xls_err:
                log_callback(f"[Warning] Excel download failed: {xls_err}")
            await asyncio.sleep(1)

        # ── TXT download ──────────────────────────────────────────────────────
        _saved_txt = output_txt if not need_txt else ""
        tmp_path = ""
        if need_txt:
            try:
                log_callback("[168] Selecting Download Text...")
                await update_browser_status(traces2_page, "TRACES 2.0: Downloading TXT...")
                await _select_radio(traces2_page, "Download Text", log_callback)
                tmp_path = output_txt + ".download"
                async with traces2_page.expect_download(timeout=60000) as txt_dl_info:
                    await _click_proceed(traces2_page, log_callback)
                await (await txt_dl_info.value).save_as(tmp_path)
                os.replace(tmp_path, output_txt)
                log_callback(f"[Victory] Form 168 TXT downloaded: {os.path.basename(output_txt)}")
                _saved_txt = output_txt
            except Exception as txt_err:
                try:
                    if tmp_path and os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except Exception:
                    pass
                log_callback(f"[Warning] TXT download failed: {txt_err}")

        await update_browser_status(traces2_page, "TRACES 2.0: Form 168 Download Complete!")
        await asyncio.sleep(1)
        txt_warn = "" if _saved_txt else "PDF saved but TXT download failed"
        return True, txt_warn, _saved_txt

    except Exception as e:
        err = str(e)
        log_callback(f"[Error] Failed to download Form 168 for TY {tax_year}: {err}")
        if "Timeout" in err or "timeout" in err:
            if "e-File" in err or "normalize-space" in err:
                reason = "Timed out — ITD dashboard still loading (try again)"
            elif "Flutter" in err or "flt-semantics" in err:
                reason = "Timed out waiting for TRACES 2.0 Flutter UI (try again)"
            else:
                reason = "Timed out waiting for portal response (try again)"
        elif "net::" in err.lower():
            reason = "Network error — check internet connection"
        elif "Target page" in err or "browser has been closed" in err:
            reason = "Browser closed unexpectedly"
        else:
            reason = err[:80] if len(err) <= 80 else err[:77] + "..."
        return False, reason, ""


async def download_168(page: Page, tax_years: list[str], download_dir_for_year,
                        log_callback, pan: str = "", dob: str = "",
                        on_year_start=None) -> dict[str, tuple[bool, str, str]]:
    """F-14 (multi-year) entry point. Navigates to TRACES 2.0's Form 168
    screen ONCE, then for each Tax Year in `tax_years`: reselects the Tax
    Year dropdown on the same already-open TRACES 2.0 tab and downloads
    that year's PDF+Excel+TXT into `download_dir_for_year(tax_year)`.
    Returns {tax_year: (ok, msg, txt_path)}.

    `on_year_start(tax_year)`, if given, fires right before that year's
    download begins."""
    results: dict[str, tuple[bool, str, str]] = {}
    prefix = f"{pan}-" if pan else ""

    # F-14 (#14): resolve already-saved years before opening TRACES 2.0.
    pending: list[str] = []
    for ty in tax_years:
        _dir = download_dir_for_year(ty)
        migrate_flat_docs_to_subfolders(_dir, log_callback)
        migrate_168_subfolder_name(_dir, log_callback)
        _sub = os.path.join(_dir, "168")
        _ty_str = ty.replace("-", "_")
        _pdf = os.path.join(_sub, f"{prefix}168-{_ty_str}.pdf")
        _xls = os.path.join(_sub, f"{prefix}168-{_ty_str}-itd.xlsx")
        _txt = os.path.join(_sub, f"{prefix}168-{_ty_str}.txt")
        if is_present(_pdf) and is_present(_xls) and is_present(_txt):
            log_callback(f"[168] TY {ty} already present — skipping portal fetch")
            results[ty] = (True, "Already present (PDF + Excel + TXT)", _txt)
        else:
            pending.append(ty)
    if not pending:
        return results

    try:
        traces2_page = await _navigate_to_traces_2_0(page, log_callback)
    except Exception as e:
        err = str(e)
        log_callback(f"[Error] Failed to reach TRACES 2.0 for Form 168: {err}")
        reason = "Timed out — ITD dashboard still loading (try again)" if "Timeout" in err or "timeout" in err \
            else (err[:80] if len(err) <= 80 else err[:77] + "...")
        for ty in pending:
            results[ty] = (False, reason, "")
        return results

    try:
        for tax_year in pending:
            if on_year_start:
                on_year_start(tax_year)
            download_dir = download_dir_for_year(tax_year)
            results[tax_year] = await _download_168_for_year(
                traces2_page, tax_year, download_dir, log_callback, pan=pan, dob=dob)
    finally:
        try:
            await traces2_page.close()
        except Exception:
            pass
    return results
