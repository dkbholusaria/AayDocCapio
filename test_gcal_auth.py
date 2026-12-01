"""Tests for Google Calendar OAuth (F-45).

No network calls: the loopback listener is exercised over 127.0.0.1 only,
and every Google HTTP call goes through a fake ``requests`` function.
All data is synthetic.
"""

import json
import os
import sys
import tempfile
import threading
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import core.litigation.gcal_auth as gcal
from vault import VaultManager

CLIENT_ID = "sample-client-id.apps.googleusercontent.com"
CLIENT_SECRET = "sample-client-secret"
REDIRECT = "http://127.0.0.1:51234/"


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


def _capture_post(monkeypatch, *responses):
    calls = []
    queue = list(responses)

    def fake_post(url, data=None, headers=None, params=None, timeout=None):
        calls.append({"url": url, "data": dict(data or {}),
                      "headers": headers or {}, "params": params or {}})
        if not queue:
            raise AssertionError("unexpected extra POST")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(gcal.requests, "post", fake_post)
    return calls


def _capture_get(monkeypatch, response):
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append({"url": url, "headers": headers or {}})
        return response

    monkeypatch.setattr(gcal.requests, "get", fake_get)
    return calls


# --- pure helpers -------------------------------------------------------

def test_pkce_challenge_matches_rfc7636_vector():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert gcal.code_challenge_for(verifier) == (
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
    generated = gcal.new_code_verifier()
    assert 43 <= len(generated) <= 128
    assert generated != gcal.new_code_verifier()


def test_authorization_url_request_shape():
    url = gcal.build_authorization_url(
        CLIENT_ID, REDIRECT, "state-value", "challenge-value")
    assert url.startswith(gcal.AUTH_ENDPOINT + "?")
    params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert params["response_type"] == ["code"]
    assert params["client_id"] == [CLIENT_ID]
    assert params["redirect_uri"] == [REDIRECT]
    assert params["state"] == ["state-value"]
    assert params["code_challenge"] == ["challenge-value"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]
    scope = params["scope"][0]
    assert "https://www.googleapis.com/auth/calendar.app.created" in scope
    assert "openid email" in scope


def test_callback_parsing_and_state_validation():
    query = gcal.parse_callback_query("/?code=abc123&state=xyz")
    assert query == {"code": "abc123", "state": "xyz"}
    assert gcal.validate_callback(query, "xyz") == "abc123"

    for bad, expected in (
        ({"code": "abc123", "state": "other"}, "did not match"),
        ({"code": "abc123"}, "did not match"),
        ({"state": "xyz"}, "did not return"),
    ):
        try:
            gcal.validate_callback(bad, "xyz")
        except gcal.GoogleAuthError as exc:
            assert expected in str(exc)
        else:
            raise AssertionError("expected GoogleAuthError")

    try:
        gcal.validate_callback({"error": "access_denied", "state": "xyz"}, "xyz")
    except gcal.GoogleAuthDenied as exc:
        assert "cancelled" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthDenied")

    try:
        gcal.validate_callback({"error": "invalid_scope"}, "xyz")
    except gcal.GoogleAuthError as exc:
        assert "invalid_scope" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthError")


def test_token_request_shapes():
    url, data = gcal.build_token_request(
        CLIENT_ID, "", "the-code", "the-verifier", REDIRECT)
    assert url == gcal.TOKEN_ENDPOINT
    assert data["grant_type"] == "authorization_code"
    assert data["code"] == "the-code"
    assert data["code_verifier"] == "the-verifier"
    assert data["redirect_uri"] == REDIRECT
    assert "client_secret" not in data

    _, with_secret = gcal.build_token_request(
        CLIENT_ID, CLIENT_SECRET, "the-code", "the-verifier", REDIRECT)
    assert with_secret["client_secret"] == CLIENT_SECRET

    _, refresh = gcal.build_refresh_request(
        CLIENT_ID, CLIENT_SECRET, "refresh-value")
    assert refresh["grant_type"] == "refresh_token"
    assert refresh["refresh_token"] == "refresh-value"
    assert refresh["client_secret"] == CLIENT_SECRET


def test_parse_token_response_computes_expiry():
    token = gcal.parse_token_response({
        "access_token": "access-value",
        "refresh_token": "refresh-value",
        "expires_in": 3600,
        "scope": "openid",
        "token_type": "Bearer",
    }, now=1000)
    assert token == {
        "access_token": "access-value",
        "refresh_token": "refresh-value",
        "expires_at": 4600,
        "scope": "openid",
        "token_type": "Bearer",
    }


# --- HTTP exchange / refresh / revoke / userinfo ------------------------

def test_exchange_code_uses_code_verifier_and_returns_tokens(monkeypatch):
    calls = _capture_post(monkeypatch, _FakeResponse(200, {
        "access_token": "access-value",
        "refresh_token": "refresh-value",
        "expires_in": 3600,
        "scope": "openid email",
        "token_type": "Bearer",
    }))
    token = gcal.exchange_code(
        CLIENT_ID, CLIENT_SECRET, "the-code", "the-verifier", REDIRECT,
        now=2000)
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == gcal.TOKEN_ENDPOINT
    assert call["data"]["grant_type"] == "authorization_code"
    assert call["data"]["code"] == "the-code"
    assert call["data"]["code_verifier"] == "the-verifier"
    assert call["data"]["client_id"] == CLIENT_ID
    assert call["data"]["client_secret"] == CLIENT_SECRET
    assert token["access_token"] == "access-value"
    assert token["refresh_token"] == "refresh-value"
    assert token["expires_at"] == 5600


def test_refresh_returns_access_token_and_expiry(monkeypatch):
    calls = _capture_post(monkeypatch, _FakeResponse(200, {
        "access_token": "new-access",
        "expires_in": 1800,
        "token_type": "Bearer",
    }))
    access, expires_at = gcal.refresh_access_token(
        CLIENT_ID, "", "stored-refresh", now=500)
    assert calls[0]["data"]["grant_type"] == "refresh_token"
    assert calls[0]["data"]["refresh_token"] == "stored-refresh"
    assert "client_secret" not in calls[0]["data"]
    assert (access, expires_at) == ("new-access", 2300)


def test_refresh_without_token_is_refused(monkeypatch):
    calls = _capture_post(monkeypatch)
    try:
        gcal.refresh_access_token(CLIENT_ID, "", "")
    except gcal.GoogleAuthError as exc:
        assert "No Google account" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthError")
    assert calls == []


def test_token_endpoint_errors_are_typed(monkeypatch):
    _capture_post(monkeypatch, _FakeResponse(400, {"error": "invalid_grant"}))
    try:
        gcal.exchange_code(CLIENT_ID, "", "c", "v", REDIRECT)
    except gcal.GoogleAuthError as exc:
        assert "rejected" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthError")

    _capture_post(monkeypatch, _FakeResponse(403, {"error": "access_denied"}))
    try:
        gcal.exchange_code(CLIENT_ID, "", "c", "v", REDIRECT)
    except gcal.GoogleAuthDenied:
        pass
    else:
        raise AssertionError("expected GoogleAuthDenied")

    _capture_post(monkeypatch, gcal.requests.RequestException("boom"))
    try:
        gcal.exchange_code(CLIENT_ID, "", "c", "v", REDIRECT)
    except gcal.GoogleAuthError as exc:
        assert "Could not reach Google" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthError")

    _capture_post(monkeypatch, _FakeResponse(200, {"token_type": "Bearer"}))
    try:
        gcal.exchange_code(CLIENT_ID, "", "c", "v", REDIRECT)
    except gcal.GoogleAuthError as exc:
        assert "access token" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthError")


def test_revoke_and_userinfo(monkeypatch):
    calls = _capture_post(monkeypatch, _FakeResponse(200, {}))
    assert gcal.revoke_token("stored-refresh") is True
    assert calls[0]["url"] == gcal.REVOKE_ENDPOINT
    assert calls[0]["params"] == {"token": "stored-refresh"}

    _capture_post(monkeypatch, gcal.requests.RequestException("offline"))
    assert gcal.revoke_token("stored-refresh") is False
    assert gcal.revoke_token("") is False

    gets = _capture_get(monkeypatch, _FakeResponse(200, {
        "email": "client@example.com", "email_verified": True}))
    info = gcal.fetch_userinfo("access-value")
    assert info == {"email": "client@example.com", "email_verified": True}
    assert gets[0]["url"] == gcal.USERINFO_ENDPOINT
    assert gets[0]["headers"]["Authorization"] == "Bearer access-value"

    _capture_get(monkeypatch, _FakeResponse(401, {}))
    try:
        gcal.fetch_userinfo("access-value")
    except gcal.GoogleAuthError:
        pass
    else:
        raise AssertionError("expected GoogleAuthError")


# --- loopback listener --------------------------------------------------

def _get(url):
    result = {}

    def run():
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                result["status"] = response.status
                result["body"] = response.read().decode("utf-8")
        except Exception as exc:  # urllib raises HTTPError for 400
            result["status"] = getattr(exc, "code", 0)
            result["body"] = ""

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, result


def test_loopback_flow_ignores_stray_state_then_completes(monkeypatch):
    _capture_post(monkeypatch, _FakeResponse(200, {
        "access_token": "access-value",
        "refresh_token": "refresh-value",
        "expires_in": 3600,
        "token_type": "Bearer",
    }))
    auth = gcal.GoogleCalendarAuth(CLIENT_ID, CLIENT_SECRET)
    try:
        started = auth.start()
        assert started["auth_url"].startswith(gcal.AUTH_ENDPOINT)
        assert started["redirect_uri"].startswith("http://127.0.0.1:")

        stray = urllib.parse.urlencode({"code": "bad", "state": "wrong"})
        thread, result = _get(started["redirect_uri"] + "?" + stray)
        thread.join(5)
        assert result["status"] == 400
        assert auth.poll() is None

        good = urllib.parse.urlencode({"code": "the-code", "state": auth.state})
        thread, result = _get(started["redirect_uri"] + "?" + good)
        thread.join(5)
        assert result["status"] == 200
        assert "close this window" in result["body"]

        token = auth.wait(5)
        assert token["access_token"] == "access-value"
        assert token["refresh_token"] == "refresh-value"
        assert auth.poll() is token
    finally:
        auth.close()


def test_loopback_cancel_raises_denied(monkeypatch):
    _capture_post(monkeypatch)
    auth = gcal.GoogleCalendarAuth(CLIENT_ID)
    try:
        started = auth.start()
        query = urllib.parse.urlencode(
            {"error": "access_denied", "state": auth.state})
        thread, result = _get(started["redirect_uri"] + "?" + query)
        thread.join(5)
        assert result["status"] == 400
        try:
            auth.wait(5)
        except gcal.GoogleAuthDenied:
            pass
        else:
            raise AssertionError("expected GoogleAuthDenied")
    finally:
        auth.close()


def test_loopback_timeout_and_missing_client_id():
    auth = gcal.GoogleCalendarAuth(CLIENT_ID)
    try:
        auth.start()
        try:
            auth.wait(0.1)
        except gcal.GoogleAuthError as exc:
            assert "timed out" in str(exc)
        else:
            raise AssertionError("expected GoogleAuthError")
    finally:
        auth.close()

    try:
        gcal.GoogleCalendarAuth("").start()
    except gcal.GoogleAuthError as exc:
        assert "client ID" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthError")


# --- vault round trip ---------------------------------------------------

def test_token_provider_caches_then_refreshes(monkeypatch):
    provider = gcal.GoogleTokenProvider(
        CLIENT_ID, CLIENT_SECRET, "test-refresh-token",
        access_token="cached-token", expires_at=4102444800)
    assert provider(refresh=False) == "cached-token"
    assert provider.updated is False

    calls = []

    def fake_refresh(client_id, client_secret, refresh_token, now=None):
        calls.append((client_id, client_secret, refresh_token))
        return "fresh-token", 4102444900

    monkeypatch.setattr(gcal, "refresh_access_token", fake_refresh)
    assert provider(refresh=True) == "fresh-token"
    assert provider.updated is True
    assert provider.state() == {
        "google_access_token": "fresh-token",
        "google_token_expires": 4102444900,
    }
    assert calls == [(CLIENT_ID, CLIENT_SECRET, "test-refresh-token")]

    empty = gcal.GoogleTokenProvider(CLIENT_ID, CLIENT_SECRET, "")
    try:
        empty()
    except gcal.GoogleAuthError as exc:
        assert "Connect your Google account" in str(exc)
    else:
        raise AssertionError("expected GoogleAuthError without a refresh token")


def test_status_text_lists_every_active_channel():
    from core.litigation.caldav_service import status_text
    caldav = {"calendar_url": "", "calendar_name": ""}
    ntfy = {"ntfy_enabled": True, "ntfy_topic": "aaydoc-test-topic"}
    assert status_text(caldav, ntfy, {}) == (
        "ntfy reminders on (aaydoc-test-topic)")

    google = {
        "google_refresh_token": "test-refresh-token",
        "google_email": "client@example.com",
        "google_last_status": "2 created",
        "google_last_sync": "01-Dec-2026 10:00",
    }
    text = status_text(caldav, ntfy, google)
    assert "Google: 2 created (01-Dec-2026 10:00)" in text
    assert "ntfy reminders on (aaydoc-test-topic)" in text


def test_vault_google_calendar_round_trip_and_defaults():
    tmp = tempfile.TemporaryDirectory()
    try:
        vault = VaultManager(vault_path=os.path.join(tmp.name, "v.json"))
        cfg = vault.get_google_calendar_settings()
        assert cfg["google_sync_enabled"] is False
        assert cfg["google_client_id"] == ""
        assert cfg["google_client_secret"] == ""
        assert cfg["google_refresh_token"] == ""
        assert cfg["google_access_token"] == ""
        assert cfg["google_token_expires"] == 0
        assert cfg["google_hide_details"] is False
        assert cfg["google_include_pan"] is False
        assert cfg["google_auto_sync"] is False
        assert cfg["google_event_map"] == {}

        vault.save_google_calendar_settings({
            "google_sync_enabled": True,
            "google_client_id": CLIENT_ID,
            "google_client_secret": CLIENT_SECRET,
            "google_refresh_token": "test-refresh-token",
            "google_access_token": "test-access-token",
            "google_token_expires": 4600,
            "google_scope": "openid email",
            "google_email": "client@example.com",
            "google_calendar_id": "calendar-id",
            "google_calendar_name": "AayDocCapio - Deadlines",
            "google_hide_details": True,
            "google_include_pan": False,
            "google_auto_sync": True,
            "google_last_sync": "2026-12-01 10:00",
            "google_last_status": "Synced 2 event(s).",
            "google_event_map": {"event-1": {"etag": "abc"}},
        })
        saved = vault.get_google_calendar_settings()
        assert saved["google_sync_enabled"] is True
        assert saved["google_client_id"] == CLIENT_ID
        assert saved["google_client_secret"] == CLIENT_SECRET
        assert saved["google_refresh_token"] == "test-refresh-token"
        assert saved["google_access_token"] == "test-access-token"
        assert saved["google_token_expires"] == 4600
        assert saved["google_email"] == "client@example.com"
        assert saved["google_event_map"] == {"event-1": {"etag": "abc"}}

        with open(vault.vault_file, "r", encoding="utf-8") as handle:
            raw = handle.read()
        for secret in (CLIENT_SECRET, "test-refresh-token",
                       "test-access-token"):
            assert secret not in raw
        assert "google_refresh_token_enc" in raw

        # Blank secrets clear the stored encrypted copies.
        vault.save_google_calendar_settings({
            "google_client_secret": "",
            "google_refresh_token": "",
            "google_access_token": "",
        })
        cleared = vault.get_google_calendar_settings()
        assert cleared["google_client_secret"] == ""
        assert cleared["google_refresh_token"] == ""
        assert cleared["google_access_token"] == ""
    finally:
        tmp.cleanup()
