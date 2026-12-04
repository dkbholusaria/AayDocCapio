"""Issue #57 — robust matching for the ITD e-File 'View Form 168' /
'View Form 26AS' menu items (tag-agnostic, label-tolerant, ordered
fallbacks) + bounded 'first visible' polling.

Synthetic data only — no real portal snapshots.
"""
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.downloader_168 import (
    VIEW_FORM168_LABEL,
    view_form168_matchers,
    _wait_first_visible,
)
from automation.downloader_26as import (
    VIEW_FORM26AS_LABEL,
    view_form26as_matchers,
)


# ── matcher tables ──────────────────────────────────────────────────────────

def test_form168_matchers_ordered_most_specific_first():
    ms = view_form168_matchers()
    assert len(ms) == 7, ms
    # first = exact historical label on any Angular Material menu item
    assert ms[0]["selector"] == ".mat-mdc-menu-item"
    assert ms[0]["has_text"] == VIEW_FORM168_LABEL == "View Form 168, Income Tax Act 2025"
    # NOT restricted to <button> — `a.mat-mdc-menu-item` must also match
    assert not ms[0]["selector"].startswith("button")
    # 'View Form 168' XPath fallback with no text filter of its own
    assert any(m["selector"].startswith("xpath=") and m["has_text"] is None
               and "View Form 168" in m["selector"] for m in ms)
    # Annual-Tax-Statement fallback: 'View ATS (TDS/TCS) from TY 2026-27'
    assert any(m["selector"] == ".mat-mdc-menu-item" and m["has_text"] == "from TY"
               for m in ms)


def test_form168_label_matcher_is_substring_and_case_insensitive():
    # Playwright `has_text` string matching semantic: case-insensitive substring.
    label = ms_text(view_form168_matchers()[0])
    assert label.lower() in "view form 168, income tax act 2025".lower()


def test_form168_regex_matchers_tolerate_label_drift():
    ms = view_form168_matchers()
    view_re = ms[1]["has_text"]
    assert isinstance(view_re, re.Pattern)
    assert view_re.search("View Form 168")                       # suffix dropped
    assert view_re.search("View Form 168, Income Tax Act 2025")  # exact
    assert view_re.search("VIEW FORM 168")                       # case
    assert view_re.search("View   Form   168")                   # spacing
    assert not view_re.search("View Form 26AS")
    form_re = ms[2]["has_text"]
    assert isinstance(form_re, re.Pattern)
    assert form_re.search("Form 168")                            # no 'View'
    assert form_re.search("View Form 168, Income Tax Act 2025")
    assert not form_re.search("Form 26AS")


def test_form168_ats_fallback_matches_annual_tax_statement():
    ms = view_form168_matchers()
    ats_re = next(m["has_text"] for m in ms
                  if isinstance(m["has_text"], re.Pattern) and "ats" in m["has_text"].pattern)
    assert ats_re.search("View ATS (TDS/TCS) from TY 2026-27")
    assert ats_re.search("View ATS (TDS/TCS) From TY 2026-27")
    assert not ats_re.search("View ATS (TDS/TCS) up to AY 2026-27")


def test_form26as_matchers_ordered_most_specific_first():
    ms = view_form26as_matchers()
    assert len(ms) == 4, ms
    assert ms[0]["selector"] == ".mat-mdc-menu-item"
    assert ms[0]["has_text"] == VIEW_FORM26AS_LABEL == "View Form 26AS"
    assert not ms[0]["selector"].startswith("button")
    assert ms[-1]["selector"].startswith("xpath=")
    assert ms[-1]["has_text"] is None
    assert "View Form 26AS" in ms[-1]["selector"]


def test_form26as_regex_matchers_tolerate_label_drift():
    ms = view_form26as_matchers()
    view_re = ms[1]["has_text"]
    assert isinstance(view_re, re.Pattern)
    assert view_re.search("View Form 26AS")
    assert view_re.search("VIEW FORM 26AS")
    assert not view_re.search("View Form 168")
    form_re = ms[2]["has_text"]
    assert isinstance(form_re, re.Pattern)
    assert form_re.search("Form 26AS")
    assert not form_re.search("Form 168")


def ms_text(matcher):
    return matcher["has_text"]


# ── bounded first-visible polling ───────────────────────────────────────────

class FakeLocator:
    def __init__(self, visible):
        self._visible = visible
        self.calls = 0

    async def is_visible(self):
        self.calls += 1
        return self._visible


class FlipLocator:
    """Hidden for the first `n_hidden` checks, visible afterwards."""
    def __init__(self, n_hidden):
        self.n_hidden = n_hidden
        self.calls = 0

    async def is_visible(self):
        self.calls += 1
        return self.calls > self.n_hidden


def test_wait_first_visible_returns_first_visible():
    a = FakeLocator(False)
    b = FakeLocator(True)
    c = FakeLocator(True)
    got = asyncio.run(_wait_first_visible([a, b, c], timeout_ms=1000))
    assert got is b


def test_wait_first_visible_polls_until_visible():
    slow = FlipLocator(n_hidden=2)
    got = asyncio.run(_wait_first_visible([slow], timeout_ms=5000))
    assert got is slow
    assert slow.calls >= 3


def test_wait_first_visible_timeout_raises():
    never = FakeLocator(False)
    try:
        asyncio.run(_wait_first_visible([never], timeout_ms=100))
    except TimeoutError:
        return
    raise AssertionError("expected TimeoutError when nothing becomes visible")


def test_wait_first_visible_total_wait_bounded_by_timeout():
    # many candidates must NOT multiply the total wait
    cands = [FakeLocator(False) for _ in range(50)]
    import time
    t0 = time.monotonic()
    try:
        asyncio.run(_wait_first_visible(cands, timeout_ms=200))
    except TimeoutError:
        pass
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0, elapsed


def test_wait_first_visible_ignores_locator_errors():
    class Broken:
        async def is_visible(self):
            raise RuntimeError("detached")
    ok = FakeLocator(True)
    got = asyncio.run(_wait_first_visible([Broken(), ok], timeout_ms=1000))
    assert got is ok


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"ERROR {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
