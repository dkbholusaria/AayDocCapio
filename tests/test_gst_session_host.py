"""Host-parking discipline for :class:`GstSession`.

The GST WAF (and browser CORS) only let a portal page call the host it is
currently on. These tests pin down that every API call first makes the page
sit on the host that owns the URL -- the regression behind
``TypeError: Failed to fetch`` when the returns call ran from the services
dashboard.
"""

from __future__ import annotations

import asyncio

from automation.gst.returns import DASHBOARD_URL, GSTR2B_URL, GstSession


class FakeContext:
    def __init__(self):
        self.pages: list = []


class FakePage:
    def __init__(self, url: str):
        self.url = url
        self.gotos: list[str] = []
        self.evaluated: list[tuple[str, dict]] = []
        self.context = FakeContext()
        self.context.pages = [self]

    def is_closed(self) -> bool:
        return False

    async def goto(self, url: str, **_kwargs) -> None:
        self.gotos.append(url)
        self.url = url

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def evaluate(self, script: str, arg=None):
        self.evaluated.append((script, arg))
        if "fetch(" in script:
            return {"status": 200, "body": {"ok": True}, "text": ""}
        return True


def _session(url: str) -> tuple[GstSession, FakePage]:
    page = FakePage(url)
    return GstSession(page), page


def test_returns_call_navigates_from_services_to_returns_host():
    session, page = _session(
        "https://services.gst.gov.in/services/auth/dashboard")

    result = asyncio.run(session.get_json(
        "https://return.gst.gov.in/returns/auth/api/rolestatus?rtn_prd=042026"))

    assert result["status"] == 200
    assert DASHBOARD_URL in page.gotos
    assert page.url.startswith("https://return.gst.gov.in")


def test_open_welcome_accepts_any_authenticated_services_page():
    """After login the portal often lands on the dashboard, not ``fowelcome``."""
    session, page = _session(
        "https://services.gst.gov.in/services/auth/dashboard")

    assert asyncio.run(session.open_welcome()) is True
    assert page.gotos == []
    assert page.url.endswith("/services/auth/dashboard")


def test_returns_call_stays_put_when_already_on_host():
    url = "https://return.gst.gov.in/returns/auth/dashboard"
    session, page = _session(url)

    asyncio.run(session.get_json(
        "https://return.gst.gov.in/returns/auth/api/rolestatus?rtn_prd=042026"))

    assert page.gotos == []
    assert page.url == url


def test_gstr2b_call_parks_on_its_own_host():
    session, page = _session(
        "https://return.gst.gov.in/returns/auth/dashboard")
    session._host_urls["gstr2b.gst.gov.in"] = GSTR2B_URL

    asyncio.run(session.get_json(
        "https://gstr2b.gst.gov.in/gstr2b/auth/api/gstr2b/getjson?rtnprd=042026"))

    assert GSTR2B_URL in page.gotos
    assert page.url.startswith("https://gstr2b.gst.gov.in")
