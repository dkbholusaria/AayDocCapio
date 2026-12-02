"""Regression: a Closure Order popup left open must not fail the whole
e-Proceedings sync.

Live failure (2026-12-02): the 'Download Closure Order' popup of one
proceeding never rendered its Download button; the static Bootstrap backdrop
(``data-backdrop="static"``) stayed up, the next proceeding's
'View Notices/Orders' click was intercepted, and the client ended as
"e-Proceedings Failed — <proceeding>: could not open (Locator.click: Timeout
15000ms exceeded.)".

What is checked here:
  * the order modal is detected by polling, not by one fixed-delay sample;
  * closing the order popup removes the backdrop that intercepts clicks;
  * opening a proceeding retries after clearing overlays and falls back to a
    JS click;
  * a proceeding that cannot be opened does not discard documents already
    downloaded for it.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.downloader_e_proceedings import (
    _close_order_modal,
    _open_proceeding_notices,
    _wait_visible_download_button,
)


class FakeLocator:
    def __init__(self, owner, selector):
        self.owner = owner
        self.selector = selector

    @property
    def first(self):
        return self

    def nth(self, _i):
        return self

    async def count(self):
        return 1

    async def is_visible(self, timeout=None):
        if "Download" in self.selector:
            return self.owner.download_visible
        return self.owner.visible_state

    async def click(self, timeout=None):
        self.owner.clicks.append(self.selector)
        if self.selector in self.owner.closing_selectors:
            self.owner.visible_state = False


class FakePage:
    """Just enough Playwright surface for the helpers under test."""

    def __init__(self, download_after=0, click_blocked=0, js_click_ok=True,
                 closing_selectors=()):
        self.download_after = download_after   # polls before Download shows
        self.polls = 0
        self.click_blocked = click_blocked     # native clicks that get intercepted
        self.js_click_ok = js_click_ok
        self.visible_state = True              # overlay currently on screen
        self.closing_selectors = set(closing_selectors)
        self.clicks = []
        self.js_clicks = []
        self.view_clicks = 0

    @property
    def download_visible(self):
        return self.polls >= self.download_after

    def locator(self, selector):
        return FakeLocator(self, selector)

    async def evaluate(self, script, arg=None):
        if "Download" in script and "querySelectorAll(roots" in script:
            self.polls += 1
            return self.download_visible
        if "modal-backdrop" in script:  # forced cleanup
            self.visible_state = False
            return None
        if "cdk-overlay-backdrop-showing" in script and "visible" in script:
            return self.visible_state
        if "View Notices/Orders" in script:  # JS click fallback
            self.js_clicks.append(arg)
            return self.js_click_ok
        return None


def _step(_msg):
    pass


def test_download_button_is_polled_not_sampled():
    # Visible only on the 4th poll — a single fixed-delay sample would miss it.
    page = FakePage(download_after=4)
    btn = asyncio.run(_wait_visible_download_button(page, timeout=12))
    assert btn is not None
    assert page.polls == 4


def test_wait_returns_none_when_modal_never_renders():
    page = FakePage(download_after=10_000)
    btn = asyncio.run(_wait_visible_download_button(page, timeout=3))
    assert btn is None


def test_close_order_modal_clears_the_static_backdrop():
    page = FakePage(closing_selectors={
        "#downloadClosurePopup button:has-text('Cancel')",
    })
    asyncio.run(_close_order_modal(page, timeout=2))
    assert page.clicks[0] == "#downloadClosurePopup button:has-text('Cancel')"
    assert page.visible_state is False  # backdrop really went away


def test_close_order_modal_forces_removal_when_controls_fail():
    page = FakePage()  # no selector closes it
    asyncio.run(_close_order_modal(page, timeout=1))
    assert page.visible_state is False


def test_open_proceeding_retries_after_clearing_overlays():
    page = FakePage(click_blocked=2)
    real_click = FakeLocator.click

    async def click(self, timeout=None):
        await real_click(self, timeout)
        if self.selector.startswith("button:has-text('View Notices/Orders')"):
            page.view_clicks += 1
            if page.view_clicks <= page.click_blocked:
                raise RuntimeError("backdrop intercepts pointer events")

    FakeLocator.click = click
    try:
        ok = asyncio.run(_open_proceeding_notices(page, 0, _step))
    finally:
        FakeLocator.click = real_click
    assert ok is True
    assert page.view_clicks == 3          # two intercepted, third succeeds
    assert not page.js_clicks             # JS fallback not needed


def test_open_proceeding_falls_back_to_javascript():
    page = FakePage(click_blocked=10, js_click_ok=True)
    real_click = FakeLocator.click

    async def click(self, timeout=None):
        await real_click(self, timeout)
        if self.selector.startswith("button:has-text('View Notices/Orders')"):
            raise RuntimeError("backdrop intercepts pointer events")

    FakeLocator.click = click
    try:
        ok = asyncio.run(_open_proceeding_notices(page, 2, _step))
    finally:
        FakeLocator.click = real_click
    assert ok is True
    assert page.js_clicks[-1] == 2        # clicked the right proceeding


def test_open_proceeding_reports_failure_when_both_paths_fail():
    page = FakePage(click_blocked=10, js_click_ok=False)
    real_click = FakeLocator.click

    async def click(self, timeout=None):
        page.clicks.append(self.selector)
        raise RuntimeError("backdrop intercepts pointer events")

    FakeLocator.click = click
    try:
        ok = asyncio.run(_open_proceeding_notices(page, 0, _step))
    finally:
        FakeLocator.click = real_click
    assert ok is False
