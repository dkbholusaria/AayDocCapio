"""core/litigation/gcal_auth.py — Google Calendar sign-in (F-45).

Google's device flow ("TVs and Limited Input devices") does not allow
Calendar scopes, so this module uses the supported desktop pattern instead:
OAuth 2.0 authorization code with a loopback redirect and PKCE. Consent
requests the calendar.app.created scope so the app can only manage the
calendar it creates itself; the openid/email scopes are optional identity
scopes used to fill in the account email after sign-in.

The user creates a "Desktop app" OAuth client in their own Google Cloud
project and pastes the client ID and (optional) client secret into the app.
Nothing is uploaded anywhere: tokens stay in the local encrypted vault.

Pure helpers (URL building, callback parsing, token request/response
shapes) are separated from the socket work so they can be unit-tested
without a browser or a network. Tokens are never logged.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import requests

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
USERINFO_ENDPOINT = "https://www.googleapis.com/oauth2/v3/userinfo"

DEFAULT_SCOPE = (
    "https://www.googleapis.com/auth/calendar.app.created openid email")
DEFAULT_TIMEOUT = 20
DEFAULT_CALLBACK_TIMEOUT = 300

# Token endpoint errors that mean the grant itself is no longer usable.
_GRANT_ERRORS = {"invalid_grant", "expired_token", "invalid_request"}


class GoogleAuthError(Exception):
    """A safe-to-show Google sign-in failure."""


class GoogleAuthDenied(GoogleAuthError):
    """The user cancelled the Google consent screen."""


# --- pure helpers -------------------------------------------------------

def new_code_verifier() -> str:
    """Return a PKCE code verifier (43-128 URL-safe characters)."""
    return secrets.token_urlsafe(64)


def code_challenge_for(verifier: str) -> str:
    """Return the S256 PKCE challenge for a code verifier."""
    digest = hashlib.sha256((verifier or "").encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def build_authorization_url(client_id: str, redirect_uri: str, state: str,
                            code_challenge: str,
                            scope: str = DEFAULT_SCOPE) -> str:
    """Build the Google consent-screen URL for the loopback flow."""
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTH_ENDPOINT}?{urlencode(params)}"


def parse_callback_query(path: str) -> dict:
    """Turn a callback request path (``/?code=...&state=...``) into a dict."""
    query = parse_qs(urlparse(path or "").query, keep_blank_values=True)
    return {key: values[0] for key, values in query.items() if values}


def validate_callback(query: dict, expected_state: str) -> str:
    """Return the authorization code, or raise a typed error.

    A missing or mismatched ``state`` is rejected so a stray request cannot
    complete the sign-in. ``error=access_denied`` means the user cancelled.
    """
    error = (query or {}).get("error") or ""
    if error:
        if error == "access_denied":
            raise GoogleAuthDenied(
                "Sign-in was cancelled on the Google page. Nothing was saved.")
        raise GoogleAuthError(f"Google refused the sign-in ({error}).")
    state = (query or {}).get("state") or ""
    if not expected_state or not secrets.compare_digest(state, expected_state):
        raise GoogleAuthError(
            "The Google reply did not match this sign-in attempt. Try again.")
    code = (query or {}).get("code") or ""
    if not code:
        raise GoogleAuthError("Google did not return an authorization code.")
    return code


def build_token_request(client_id: str, client_secret: str, code: str,
                        code_verifier: str, redirect_uri: str) -> tuple:
    """Return ``(url, form_data)`` for the authorization-code exchange."""
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": code_verifier,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
    }
    if client_secret:
        data["client_secret"] = client_secret
    return TOKEN_ENDPOINT, data


def build_refresh_request(client_id: str, client_secret: str,
                          refresh_token: str) -> tuple:
    """Return ``(url, form_data)`` for a refresh-token exchange."""
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    if client_secret:
        data["client_secret"] = client_secret
    return TOKEN_ENDPOINT, data


def parse_token_response(payload: dict, now: float | None = None) -> dict:
    """Normalise a token endpoint JSON body.

    Returns ``{access_token, refresh_token, expires_at, scope, token_type}``
    with ``expires_at`` as an epoch timestamp. A refresh response has no new
    refresh token, so the caller keeps the old one.
    """
    now = time.time() if now is None else now
    try:
        expires_in = int(payload.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires_in = 0
    return {
        "access_token": payload.get("access_token") or "",
        "refresh_token": payload.get("refresh_token") or "",
        "expires_at": int(now + expires_in) if expires_in else 0,
        "scope": payload.get("scope") or "",
        "token_type": payload.get("token_type") or "",
    }


def _error_from_response(response) -> Exception:
    """Map a token endpoint error body to a typed, token-free exception."""
    error = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            error = str(body.get("error") or "")
    except Exception:
        error = ""
    if error in ("access_denied", "admin_policy_enforced"):
        return GoogleAuthDenied(
            "Google did not allow access for this account.")
    if error in _GRANT_ERRORS:
        return GoogleAuthError(
            "Google rejected the sign-in. Connect the account again.")
    return GoogleAuthError(
        f"Google returned an error while signing in ({response.status_code}).")


def _post_token(url: str, data: dict) -> dict:
    try:
        response = requests.post(url, data=data, timeout=DEFAULT_TIMEOUT)
    except requests.RequestException:
        raise GoogleAuthError(
            "Could not reach Google. Check your internet connection.") from None
    if response.status_code >= 400:
        raise _error_from_response(response)
    try:
        payload = response.json()
    except (ValueError, json.JSONDecodeError):
        raise GoogleAuthError("Google sent an unexpected reply.") from None
    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise GoogleAuthError("Google did not return an access token.")
    return payload


def exchange_code(client_id: str, client_secret: str, code: str,
                  code_verifier: str, redirect_uri: str,
                  now: float | None = None) -> dict:
    """Exchange an authorization code for tokens."""
    url, data = build_token_request(
        client_id, client_secret, code, code_verifier, redirect_uri)
    return parse_token_response(_post_token(url, data), now=now)


def refresh_access_token(client_id: str, client_secret: str,
                         refresh_token: str,
                         now: float | None = None) -> tuple:
    """Return ``(access_token, expires_at)`` for a stored refresh token."""
    if not refresh_token:
        raise GoogleAuthError(
            "No Google account is connected. Connect the account first.")
    url, data = build_refresh_request(client_id, client_secret, refresh_token)
    token = parse_token_response(_post_token(url, data), now=now)
    return token["access_token"], token["expires_at"]


class GoogleTokenProvider:
    """Cache an access token and refresh it with the stored refresh token.

    The Calendar client calls ``provider(refresh=False)`` before each request
    and ``provider(refresh=True)`` once after a 401. No vault access here: the
    caller reads the settings and can persist ``state()`` after the sync.
    """

    def __init__(self, client_id: str, client_secret: str,
                 refresh_token: str, access_token: str = "",
                 expires_at: int = 0):
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.refresh_token = (refresh_token or "").strip()
        self._access_token = (access_token or "").strip()
        self._expires_at = int(expires_at or 0)
        self.updated = False

    def __call__(self, refresh: bool = False) -> str:
        if not refresh and self._access_token \
                and self._expires_at > time.time() + 60:
            return self._access_token
        if not self.refresh_token:
            raise GoogleAuthError(
                "Connect your Google account before syncing the calendar.")
        access, expires_at = refresh_access_token(
            self.client_id, self.client_secret, self.refresh_token)
        if not access:
            raise GoogleAuthError(
                "Google did not return an access token. Connect again.")
        self._access_token = access
        self._expires_at = int(expires_at or 0)
        self.updated = True
        return self._access_token

    def state(self) -> dict:
        return {
            "google_access_token": self._access_token,
            "google_token_expires": self._expires_at,
        }


def revoke_token(token: str) -> bool:
    """Ask Google to revoke a refresh (or access) token; never raises."""
    if not token:
        return False
    try:
        response = requests.post(
            REVOKE_ENDPOINT, params={"token": token},
            timeout=DEFAULT_TIMEOUT)
    except requests.RequestException:
        return False
    return response.status_code < 400


def fetch_userinfo(access_token: str) -> dict:
    """Return ``{"email": ..., "email_verified": ...}`` for the account.

    Only usable when the consent included an identity scope (openid/email).
    """
    if not access_token:
        raise GoogleAuthError("Sign in to Google first.")
    try:
        response = requests.get(
            USERINFO_ENDPOINT,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=DEFAULT_TIMEOUT)
    except requests.RequestException:
        raise GoogleAuthError(
            "Could not reach Google to read the account email.") from None
    if response.status_code >= 400:
        raise GoogleAuthError(
            "Google did not share the account email for this sign-in.")
    try:
        body = response.json()
    except (ValueError, json.JSONDecodeError):
        raise GoogleAuthError("Google sent an unexpected reply.") from None
    if not isinstance(body, dict):
        raise GoogleAuthError("Google sent an unexpected reply.")
    return {
        "email": body.get("email") or "",
        "email_verified": bool(body.get("email_verified")),
    }


# --- loopback listener --------------------------------------------------

_CLOSE_PAGE = (
    "<!doctype html><html><head><meta charset='utf-8'>"
    "<title>Google Calendar sign-in</title></head>"
    "<body style='font-family:sans-serif;padding:40px'>"
    "<h2>{heading}</h2><p>{message}</p>"
    "<p>You can close this window and return to AayDocCapio.</p></body></html>"
)


def _message_page(heading: str, message: str) -> bytes:
    return _CLOSE_PAGE.format(heading=heading, message=message).encode("utf-8")


class _CallbackHandler(BaseHTTPRequestHandler):
    server_version = "AayDocCapioOAuth/1.0"

    def do_GET(self):  # noqa: N802 - stdlib naming
        status, heading, message = self.server.on_callback(self.path)
        self._send(status, _message_page(heading, message))

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        # Default handler writes the full URL to stderr, which can include
        # the authorization code. Keep the log silent.
        return

    def _send(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


class _CallbackServer(HTTPServer):
    def __init__(self, address, on_callback):
        super().__init__(address, _CallbackHandler)
        self.on_callback = on_callback
        self.daemon_threads = True


class GoogleCalendarAuth:
    """Run one loopback sign-in.

    ``start()`` opens a one-shot local listener and returns the consent URL
    to open in the browser. ``wait(timeout)`` blocks until Google redirects
    back, closes the listener and returns the token dict. ``poll()`` is the
    non-blocking variant: it returns ``None`` until the callback arrives.
    """

    def __init__(self, client_id: str, client_secret: str = "",
                 scope: str = DEFAULT_SCOPE, port: int = 0,
                 callback_timeout: int = DEFAULT_CALLBACK_TIMEOUT):
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.scope = scope or DEFAULT_SCOPE
        self._requested_port = int(port or 0)
        self.callback_timeout = int(callback_timeout or DEFAULT_CALLBACK_TIMEOUT)

        self.redirect_uri = ""
        self.state = ""
        self.code_verifier = ""
        self.auth_url = ""

        self._server = None
        self._thread = None
        self._done = threading.Event()
        self._query = None
        self._error = None
        self._token = None
        self._closed = False

    # -- flow ------------------------------------------------------------

    def start(self) -> dict:
        """Open the listener and return the browser URL plus flow details."""
        if not self.client_id:
            raise GoogleAuthError(
                "Enter the Google OAuth client ID first. See the setup guide.")
        if self._server is not None:
            raise GoogleAuthError("This sign-in attempt is already running.")

        self.state = secrets.token_urlsafe(24)
        self.code_verifier = new_code_verifier()
        self._server = _CallbackServer(
            ("127.0.0.1", self._requested_port), self._handle_callback)
        host, port = self._server.server_address[:2]
        self.redirect_uri = f"http://{host}:{port}/"
        self.auth_url = build_authorization_url(
            self.client_id, self.redirect_uri, self.state,
            code_challenge_for(self.code_verifier), self.scope)

        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.2},
            name="gcal-oauth-listener", daemon=True)
        self._thread.start()
        return {
            "auth_url": self.auth_url,
            "redirect_uri": self.redirect_uri,
            "state": self.state,
            "code_verifier": self.code_verifier,
            "expires_in": self.callback_timeout,
        }

    def _handle_callback(self, path: str) -> tuple:
        """Listener callback: validate the reply, describe the browser page."""
        query = parse_callback_query(path)
        try:
            validate_callback(query, self.state)
        except GoogleAuthDenied as exc:
            self._error = exc
            self._done.set()
            return 400, "Sign-in cancelled", str(exc)
        except GoogleAuthError as exc:
            # A stray or malformed request must not end the real attempt.
            return 400, "Sign-in failed", str(exc)
        self._query = query
        self._done.set()
        return 200, "Google Calendar connected", (
            "AayDocCapio received the sign-in reply.")

    def poll(self) -> dict | None:
        """Return the token dict once the browser reply has arrived."""
        if self._token is not None:
            return self._token
        if not self._done.is_set():
            return None
        self._finish()
        self._token = self._exchange()
        return self._token

    def wait(self, timeout: float | None = None) -> dict:
        """Block until the browser reply arrives, then exchange the code."""
        if self._token is not None:
            return self._token
        if self._server is None:
            raise GoogleAuthError("Start the Google sign-in first.")
        seconds = self.callback_timeout if timeout is None else timeout
        if not self._done.wait(seconds):
            self.close()
            raise GoogleAuthError(
                "Google sign-in timed out. Try again when you are ready.")
        self._finish()
        self._token = self._exchange()
        return self._token

    def _exchange(self) -> dict:
        if self._error is not None:
            raise self._error
        code = validate_callback(self._query or {}, self.state)
        return exchange_code(self.client_id, self.client_secret, code,
                            self.code_verifier, self.redirect_uri)

    def _finish(self):
        """Stop the listener thread once the single callback is in."""
        if self._closed:
            return
        self._closed = True
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def close(self):
        """Stop the listener early (user cancelled or gave up)."""
        if not self._done.is_set() and self._error is None:
            self._error = GoogleAuthError("Google sign-in was cancelled.")
            self._done.set()
        self._finish()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


__all__ = [
    "AUTH_ENDPOINT",
    "DEFAULT_SCOPE",
    "GoogleAuthDenied",
    "GoogleAuthError",
    "GoogleCalendarAuth",
    "GoogleTokenProvider",
    "REVOKE_ENDPOINT",
    "TOKEN_ENDPOINT",
    "USERINFO_ENDPOINT",
    "build_authorization_url",
    "build_refresh_request",
    "build_token_request",
    "code_challenge_for",
    "exchange_code",
    "fetch_userinfo",
    "new_code_verifier",
    "parse_callback_query",
    "parse_token_response",
    "refresh_access_token",
    "revoke_token",
    "validate_callback",
]
