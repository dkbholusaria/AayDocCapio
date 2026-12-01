"""core/litigation/gcal_client.py — minimal Google Calendar v3 transport (F-45).

Built on ``requests`` only: the app does not ship ``google-api-python-client``,
so the Windows build stays small. Only the operations the litigation sync
needs are implemented — list (best effort), create a secondary calendar,
insert / update / delete an event.

The OAuth consent uses the narrow ``calendar.app.created`` scope with the
email field optional, so the app manages only the calendar it created itself.
``calendarList.list`` is not reliably granted under that scope: it is kept as
a best-effort helper and is never used by the sync.

Every event the app writes carries the marker
``extendedProperties.private = {"aaydoccapio": "1", "aaydoccapio_uid": <uid>}``.
Events without that marker are never updated or deleted, even when their id is
present in a stored ownership map — a safety net against touching a user's own
entries.

Access tokens are supplied by the caller through ``access_token_provider``:
a callable ``provider(refresh=False) -> str``; on a 401 the client asks once
for a fresh token with ``refresh=True`` and retries. Tokens are never logged
and never included in an error message.
"""

from __future__ import annotations

from urllib.parse import quote

import requests

API_BASE = "https://www.googleapis.com/calendar/v3"
DEFAULT_TIMEOUT = 25
USER_AGENT = "AayDocCapio-Calendar/1.0"

MARKER_KEY = "aaydoccapio"
MARKER_UID_KEY = "aaydoccapio_uid"
MARKER_VALUE = "1"

# Google answers 403 (not 429) for quota problems; the reason tells them apart
# from a genuine permission refusal.
_RATE_LIMIT_REASONS = frozenset({
    "rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded",
    "dailyLimitExceeded", "backendError",
})


class GoogleAPIError(Exception):
    """A Calendar API call failed; the message is safe to show to the user."""

    def __init__(self, message: str, status: int | None = None,
                 reason: str = ""):
        super().__init__(message)
        self.status = status
        self.reason = reason


class GoogleAuthRequired(GoogleAPIError):
    """HTTP 401 — the access token is missing, expired or was rejected."""


class GoogleForbidden(GoogleAPIError):
    """HTTP 403 — the account may not access this calendar or event."""


class GoogleNotFound(GoogleAPIError):
    """HTTP 404 — the calendar or event does not exist."""


class GoogleGone(GoogleAPIError):
    """HTTP 410 — the calendar or event was deleted."""


class GoogleRateLimited(GoogleAPIError):
    """HTTP 429 / 5xx — Google asked us to slow down; safe to retry later."""


def is_managed_event(event: dict) -> bool:
    """True when the event carries the AayDocCapio ownership marker."""
    if not isinstance(event, dict):
        return False
    private = (event.get("extendedProperties") or {}).get("private") or {}
    return str(private.get(MARKER_KEY, "")) == MARKER_VALUE


def managed_uid(event: dict) -> str:
    """The stored ``aaydoccapio_uid`` of a managed event, or ``""``."""
    private = (event.get("extendedProperties") or {}).get("private") or {}
    return str(private.get(MARKER_UID_KEY, "") or "")


def _reason(payload) -> str:
    """Pull the first ``error.errors[].reason`` value out of an error body."""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error") or {}
    if not isinstance(error, dict):
        return ""
    reasons = error.get("errors") or []
    for item in reasons:
        if isinstance(item, dict) and item.get("reason"):
            return str(item["reason"])
    return str(error.get("status") or "")


def _error_for(status: int, payload) -> GoogleAPIError:
    reason = _reason(payload)
    if status == 401:
        return GoogleAuthRequired(
            "Google sign-in expired. Reconnect your Google account.", 401, reason)
    if status == 403:
        if reason in _RATE_LIMIT_REASONS:
            return GoogleRateLimited(
                "Google asked the app to slow down. Try again in a minute.",
                403, reason)
        return GoogleForbidden(
            "Google refused access to this calendar. Check that the AayDocCapio "
            "calendar still exists and was created by this app.", 403, reason)
    if status == 404:
        return GoogleNotFound(
            "This calendar entry is no longer on Google.", 404, reason)
    if status == 410:
        return GoogleGone(
            "The Google calendar was deleted. Create a new one from settings.",
            410, reason)
    if status == 429 or status >= 500:
        return GoogleRateLimited(
            "Google Calendar is busy right now. Try again in a minute.",
            status, reason)
    return GoogleAPIError(
        f"Google Calendar returned an error ({status}).", status, reason)


class GoogleCalendarClient:
    """One signed-in connection to the Calendar v3 API."""

    def __init__(self, access_token_provider, timeout: int = DEFAULT_TIMEOUT,
                 session=None):
        if not callable(access_token_provider):
            raise GoogleAuthRequired("Connect your Google account first.")
        self._provider = access_token_provider
        self.timeout = timeout
        self._session = session or requests.Session()
        self._session.headers.update({"User-Agent": USER_AGENT})

    # -- transport ------------------------------------------------------

    def _token(self, refresh: bool = False) -> str:
        token = self._provider(refresh=refresh)
        token = (token or "").strip() if isinstance(token, str) else ""
        if not token:
            raise GoogleAuthRequired("Connect your Google account first.", 401)
        return token

    def _send(self, method: str, url: str, token: str, *,
              params: dict | None = None, body: dict | None = None):
        try:
            return self._session.request(
                method, url, params=params, json=body, timeout=self.timeout,
                headers={"Authorization": f"Bearer {token}"},
                allow_redirects=False)
        except requests.RequestException:
            raise GoogleAPIError(
                "Could not reach Google Calendar. Check your internet "
                "connection.") from None

    @staticmethod
    def _payload(response) -> dict:
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 body: dict | None = None, retry_auth: bool = True) -> dict:
        url = path if path.startswith("http") else API_BASE + path
        token = self._token()
        response = self._send(method, url, token, params=params, body=body)

        if response.status_code == 401:
            if not retry_auth:
                raise _error_for(401, self._payload(response))
            # One fresh token, then one retry. A second 401 is a real failure.
            token = self._token(refresh=True)
            response = self._send(method, url, token, params=params, body=body)
            if response.status_code == 401:
                raise _error_for(401, self._payload(response))

        payload = self._payload(response)
        if response.status_code >= 400:
            raise _error_for(response.status_code, payload)
        return payload

    # -- helpers --------------------------------------------------------

    @staticmethod
    def _calendar_path(calendar_id: str) -> str:
        return "/calendars/" + quote((calendar_id or "").strip(), safe="")

    @classmethod
    def _events_path(cls, calendar_id: str) -> str:
        return cls._calendar_path(calendar_id) + "/events"

    @classmethod
    def _event_path(cls, calendar_id: str, event_id: str) -> str:
        return cls._events_path(calendar_id) + "/" + quote(event_id or "", safe="")

    # -- calendars ------------------------------------------------------

    def list_calendars(self) -> list[dict]:
        """Best-effort list of the account's calendars.

        ``calendarList.list`` is not reliably granted under the
        ``calendar.app.created`` scope, so callers must tolerate a
        ``GoogleForbidden`` here and must never depend on it to sync.
        """
        found: list[dict] = []
        params = {"maxResults": 250}
        while True:
            page = self._request("GET", "/users/me/calendarList", params=params)
            items = page.get("items") or []
            found.extend(item for item in items if isinstance(item, dict))
            token = page.get("nextPageToken")
            if not token:
                break
            params = {"maxResults": 250, "pageToken": token}
        found.sort(key=lambda c: str(c.get("summary") or "").lower())
        return found

    def get_calendar(self, calendar_id: str) -> dict:
        """Fetch one calendar, so a deleted calendar surfaces as ``GoogleGone``."""
        return self._request("GET", self._calendar_path(calendar_id))

    def create_calendar(self, summary: str, description: str = "") -> dict:
        body = {"summary": (summary or "").strip() or "AayDocCapio Litigation"}
        if description:
            body["description"] = description
        return self._request("POST", "/calendars", body=body)

    def ensure_litigation_calendar(self, existing_id: str = "",
                                   summary: str = "AayDocCapio Litigation") -> str:
        """Return the stored calendar id, creating the calendar only if needed."""
        existing = (existing_id or "").strip()
        if existing:
            return existing
        created = self.create_calendar(summary)
        calendar_id = str(created.get("id") or "").strip()
        if not calendar_id:
            raise GoogleAPIError(
                "Google created the calendar but did not return its id.")
        return calendar_id

    # -- events ---------------------------------------------------------

    def list_managed_events(self, calendar_id: str) -> list[dict]:
        """Every event on the calendar that carries the app's marker."""
        found: list[dict] = []
        params = {
            "maxResults": 250,
            "singleEvents": "false",
            "showDeleted": "false",
            "privateExtendedProperty": f"{MARKER_KEY}={MARKER_VALUE}",
        }
        while True:
            page = self._request(
                "GET", self._events_path(calendar_id), params=params)
            for item in page.get("items") or []:
                if is_managed_event(item):
                    found.append(item)
            token = page.get("nextPageToken")
            if not token:
                break
            params = dict(params, pageToken=token)
        return found

    def get_event(self, calendar_id: str, event_id: str) -> dict:
        return self._request("GET", self._event_path(calendar_id, event_id))

    def _require_managed(self, calendar_id: str, event_id: str) -> dict:
        """Fetch an event and refuse to touch it unless the app created it."""
        event = self.get_event(calendar_id, event_id)
        if not is_managed_event(event):
            raise GoogleForbidden(
                "Refusing to change an event AayDocCapio did not create.", 403)
        return event

    def insert_event(self, calendar_id: str, body: dict) -> dict:
        """Create one event. The body must already carry the ownership marker."""
        if not is_managed_event(body):
            raise GoogleAPIError(
                "Refusing to create a calendar event without the AayDocCapio "
                "marker.")
        return self._request(
            "POST", self._events_path(calendar_id), body=body)

    def update_event(self, calendar_id: str, event_id: str, body: dict) -> dict:
        self._require_managed(calendar_id, event_id)
        return self._request(
            "PUT", self._event_path(calendar_id, event_id), body=body)

    def delete_event(self, calendar_id: str, event_id: str) -> None:
        self._require_managed(calendar_id, event_id)
        self._request("DELETE", self._event_path(calendar_id, event_id))


__all__ = [
    "API_BASE",
    "GoogleAPIError",
    "GoogleAuthRequired",
    "GoogleCalendarClient",
    "GoogleForbidden",
    "GoogleGone",
    "GoogleNotFound",
    "GoogleRateLimited",
    "MARKER_KEY",
    "MARKER_UID_KEY",
    "MARKER_VALUE",
    "is_managed_event",
    "managed_uid",
]
