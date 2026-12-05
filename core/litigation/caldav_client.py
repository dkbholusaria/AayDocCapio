"""core/litigation/caldav_client.py — minimal CalDAV transport (F-45).

Only the operations the calendar sync needs: discover the principal and
calendar home, list calendars, create one dedicated calendar, and PUT /
DELETE events. Built on ``requests`` + ``xml.etree`` so the app does not pull
in a large CalDAV/iCalendar stack for the Windows build.

The class never logs or re-raises the password.
"""

from __future__ import annotations

import hashlib
from urllib.parse import quote, urljoin, urlparse

import requests
from xml.etree import ElementTree as ET

DAV = "{DAV:}"
CALDAV = "{urn:ietf:params:xml:ns:caldav}"
DEFAULT_TIMEOUT = 25
USER_AGENT = "AayDocCapio-Calendar/1.0"


class CalDAVError(Exception):
    """A CalDAV operation failed; the message is safe to show to the user."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class CalDAVAuthError(CalDAVError):
    """Wrong server, username or app password."""


class CalDAVConnectionError(CalDAVError):
    """The server could not be reached."""


class CalDAVConflict(CalDAVError):
    """The event changed on the server (HTTP 412)."""


_PROP_PRINCIPAL = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    '<d:current-user-principal/>'
    '</d:prop></d:propfind>'
)

_PROP_HOME = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
    '<d:prop><c:calendar-home-set/><d:resourcetype/>'
    '<d:displayname/></d:prop></d:propfind>'
)

_PROP_CALENDARS = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
    '<d:prop><d:resourcetype/><d:displayname/>'
    '<c:supported-calendar-component-set/>'
    '</d:prop></d:propfind>'
)

_PROP_ETAG = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>'
)


def _text(element, tag: str) -> str:
    found = element.find(f".//{tag}")
    return (found.text or "").strip() if found is not None else ""


def _first_href(element, tag: str) -> str:
    found = element.find(f".//{tag}")
    if found is None:
        return ""
    href = found.find(f"{DAV}href")
    return (href.text or "").strip() if href is not None else ""


def _calendar_props(response) -> dict | None:
    href_el = response.find(f"{DAV}href")
    href = (href_el.text or "").strip() if href_el is not None else ""
    prop = None
    for propstat in response.findall(f"{DAV}propstat"):
        status = _text(propstat, f"{DAV}status")
        if " 200 " in f" {status} ":
            prop = propstat.find(f"{DAV}prop")
            break
    if prop is None or not href:
        return None
    resourcetype = prop.find(f"{DAV}resourcetype")
    is_calendar = (
        resourcetype is not None
        and resourcetype.find(f"{CALDAV}calendar") is not None
    )
    if not is_calendar:
        return None
    comps = prop.find(f"{CALDAV}supported-calendar-component-set")
    if comps is not None:
        names = {(c.get("name") or "").upper()
                 for c in comps.findall(f"{CALDAV}comp")}
        if names and "VEVENT" not in names:
            return None
    name = _text(prop, f"{DAV}displayname")
    if not name:
        name = urlparse(href).path.rstrip("/").rsplit("/", 1)[-1] or "Calendar"
    return {"url": href, "name": name}


def parse_calendar_list(xml_text: str) -> list[dict]:
    """Parse a Depth:1 PROPFIND response into ``[{url, name}]``."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    calendars = []
    for response in root.findall(f"{DAV}response"):
        props = _calendar_props(response)
        if props:
            calendars.append(props)
    return calendars


def parse_principal(xml_text: str) -> str:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    return _first_href(root, f"{DAV}current-user-principal")


def parse_calendar_home(xml_text: str) -> str:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    return _first_href(root, f"{CALDAV}calendar-home-set")


def parse_etag(xml_text: str) -> str:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    return _text(root, f"{DAV}getetag")


class CalDAVClient:
    """One connection to a CalDAV server."""

    def __init__(self, server_url: str, username: str, password: str,
                 timeout: int = DEFAULT_TIMEOUT):
        server_url = (server_url or "").strip()
        if server_url and not server_url.startswith(("http://", "https://")):
            server_url = "https://" + server_url
        self.server_url = server_url.rstrip("/") + "/" if server_url else ""
        self.username = (username or "").strip()
        self._password = password or ""
        self.timeout = timeout
        self.home_url = ""
        self._session = requests.Session()
        self._session.auth = (self.username, self._password)
        self._session.headers.update({"User-Agent": USER_AGENT})

    # -- transport ------------------------------------------------------

    def _request(self, method: str, url: str, *, body: str | None = None,
                 headers: dict | None = None, allow: tuple = ()):
        try:
            response = self._session.request(
                method, url, data=body.encode("utf-8") if body is not None else None,
                headers=headers, timeout=self.timeout, allow_redirects=True)
        except requests.RequestException:
            raise CalDAVConnectionError(
                "Could not reach the calendar server. Check the server address "
                "and your internet connection.") from None

        if response.status_code in (401, 403):
            raise CalDAVAuthError(
                "The calendar server rejected the username or app password.",
                response.status_code)
        if response.status_code == 412:
            raise CalDAVConflict(
                "This event changed on the server. Sync again to pick it up.",
                response.status_code)
        if response.status_code >= 400 and response.status_code not in allow:
            raise CalDAVError(
                f"The calendar server returned an error ({response.status_code}).",
                response.status_code)
        return response

    def _propfind(self, url: str, body: str, depth: str = "0"):
        return self._request(
            "PROPFIND", url, body=body,
            headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
            allow=(207,))

    def _resolve(self, href: str) -> str:
        if not href:
            return ""
        return urljoin(self.server_url, href)

    # -- discovery ------------------------------------------------------

    def discover_calendars(self) -> list[dict]:
        """Return the calendars visible to this account, with absolute URLs."""
        direct = self._direct_calendar(self.server_url)
        if direct:
            self.home_url = self.server_url
            return [direct]

        principal = ""
        for base in (self.server_url, urljoin(self.server_url, "/.well-known/caldav")):
            try:
                response = self._propfind(base, _PROP_PRINCIPAL)
            except CalDAVError:
                continue
            principal = parse_principal(response.text)
            if principal:
                break
        if not principal:
            # Some servers expose calendars directly under the given root.
            calendars = self._list_calendars(self.server_url)
            if calendars:
                self.home_url = self.server_url
                return calendars
            raise CalDAVError(
                "Could not find the calendar home for this account. "
                "Check the server address.")

        principal_url = self._resolve(principal)
        home = ""
        try:
            response = self._propfind(principal_url, _PROP_HOME)
            home = parse_calendar_home(response.text)
        except CalDAVError:
            home = ""
        self.home_url = self._resolve(home) or principal_url.rstrip("/") + "/"

        calendars = self._list_calendars(self.home_url)
        if not calendars:
            raise CalDAVError(
                "The account connected, but no CalDAV calendar was found. "
                "Create a calendar in your provider first.")
        return calendars

    def _direct_calendar(self, url: str) -> dict | None:
        try:
            response = self._propfind(url, _PROP_CALENDARS, depth="0")
        except CalDAVError:
            return None
        for response_el in ET.fromstring(response.text).findall(f"{DAV}response"):
            props = _calendar_props(response_el)
            if props:
                return {"url": self._resolve(props["url"]),
                        "name": props["name"]}
        return None

    def _list_calendars(self, url: str) -> list[dict]:
        response = self._propfind(url, _PROP_CALENDARS, depth="1")
        calendars = []
        for item in parse_calendar_list(response.text):
            absolute = self._resolve(item["url"])
            if absolute.rstrip("/") == url.rstrip("/"):
                continue
            calendars.append({"url": absolute, "name": item["name"]})
        calendars.sort(key=lambda c: c["name"].lower())
        return calendars

    # -- calendar management -------------------------------------------

    def create_calendar(self, name: str) -> dict:
        if not self.home_url:
            self.discover_calendars()
        safe_name = name.strip() or "AayDocCapio Litigation"
        slug = quote(safe_name.replace(" ", "-"), safe="")
        url = urljoin(self.home_url, slug + "/")
        display = (safe_name.replace("&", "&amp;").replace("<", "&lt;")
                   .replace(">", "&gt;"))
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:set><d:prop>'
            f'<d:displayname>{display}</d:displayname>'
            '<c:supported-calendar-component-set>'
            '<c:comp name="VEVENT"/>'
            '</c:supported-calendar-component-set>'
            '</d:prop></d:set></c:mkcalendar>'
        )
        try:
            self._request(
                "MKCALENDAR", url, body=body,
                headers={"Content-Type": "application/xml; charset=utf-8"},
                allow=(405, 409))
        except CalDAVError as exc:
            if exc.status not in (405, 409):
                raise
        # Verify by listing; some providers answer 405 when it already exists.
        for calendar in self.discover_calendars():
            if calendar["url"].rstrip("/") == url.rstrip("/") or \
                    calendar["name"].lower() == safe_name.lower():
                return calendar
        return {"url": url, "name": safe_name}

    # -- events ---------------------------------------------------------

    @staticmethod
    def event_url(calendar_url: str, uid: str) -> str:
        name = hashlib.sha1((uid or "").encode("utf-8")).hexdigest()[:32] + ".ics"
        return urljoin(calendar_url.rstrip("/") + "/", name)

    def put_event(self, url: str, ics: str, etag: str | None = None) -> str:
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if etag:
            headers["If-Match"] = etag
        else:
            headers["If-None-Match"] = "*"
        response = self._request(
            "PUT", url, body=ics, headers=headers, allow=(204, 201))
        return (response.headers.get("ETag") or "").strip()

    def fetch_etag(self, url: str) -> str:
        try:
            response = self._propfind(url, _PROP_ETAG, depth="0")
        except CalDAVError as exc:
            if exc.status == 404:
                return ""
            raise
        return parse_etag(response.text)

    def delete_event(self, url: str, etag: str | None = None) -> None:
        headers = {"If-Match": etag} if etag else {}
        self._request("DELETE", url, headers=headers, allow=(404, 204, 200))
