"""ui/calendar_sync_dialog.py — calendar sync and reminders (F-45).

Three delivery channels for litigation deadlines:

- CalDAV: open deadlines are pushed into the user's own calendar.
- Google Calendar: the same, into an app-created secondary Google calendar.
- ntfy: push reminders, used when neither calendar is connected or a sync
  fails.
"""

from __future__ import annotations

import json
import threading
import webbrowser

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QTabWidget, QVBoxLayout, QWidget,
)

from core.litigation import gcal_auth, gcal_service, ntfy
from core.litigation.caldav_client import CalDAVError
from core.litigation.caldav_service import (
    DEFAULT_CALENDAR_NAME, create_app_calendar, status_text as caldav_status,
    sync_calendar, test_connection,
)
from core.litigation.gcal_client import (
    GoogleAPIError, GoogleCalendarClient, GoogleGone, GoogleNotFound,
)
from ui._theme import _t
from ui.helpers import _btn, _lbl

GOOGLE_CALENDAR_NAME = "AayDocCapio Litigation"

_PRESETS = [
    {
        "key": "icloud",
        "name": "iCloud",
        "server": "https://caldav.icloud.com",
        "help": "Use an App-Specific Password from appleid.apple.com → "
                "Sign-In and Security → App-Specific Passwords.",
    },
    {
        "key": "fastmail",
        "name": "Fastmail",
        "server": "https://caldav.fastmail.com/dav/",
        "help": "Use an app password from Fastmail → Settings → Privacy & "
                "Security → App Passwords. Your username is your full email.",
    },
    {
        "key": "yandex",
        "name": "Yandex",
        "server": "https://caldav.yandex.ru",
        "help": "Create an app password at id.yandex.ru → Security → "
                "App passwords, then use your full Yandex email as username.",
    },
    {
        "key": "nextcloud",
        "name": "Nextcloud",
        "server": "",
        "placeholder": "https://cloud.example.com/remote.php/dav/",
        "help": "Enter your Nextcloud address followed by /remote.php/dav/. "
                "Use your normal login or an app password.",
    },
    {
        "key": "custom",
        "name": "Custom CalDAV",
        "server": "",
        "help": "Any CalDAV server: Radicale, Baikal, Synology, a firm server. "
                "Enter its CalDAV address, username and app password.",
    },
]

_NTFY_SEVERITIES = [
    ("default", "Default"),
    ("high", "High"),
    ("max", "Urgent"),
    ("low", "Low"),
    ("min", "Minimal"),
]

_NTFY_AUTH_MODES = [
    ("", "No login (public or reserved topic)"),
    ("basic", "Username and password"),
    ("token", "Access token"),
]

_DAYS = [(7, "7 days before"), (5, "5 days before"), (3, "3 days before"),
         (2, "2 days before"), (1, "1 day before")]


class _Bridge(QObject):
    """Signal bridge for a daemon worker thread (safe on app exit)."""

    done = pyqtSignal(object)
    failed = pyqtSignal(str)


class CalendarSyncDialog(QDialog):
    """Connect a CalDAV account and/or ntfy reminders to the litigation calendar."""

    synced = pyqtSignal()

    def __init__(self, parent, vault, data_provider):
        super().__init__(parent)
        self._vault = vault
        self._data_provider = data_provider
        self._bridge: _Bridge | None = None
        self._busy = False
        self._help = ""
        self._last_preset_server = ""
        self._google_auth = None
        self._google_cfg: dict = {}
        self._google_calendar_id = ""
        self._google_calendar_name = ""
        self._google_tokens = {
            "access_token": "", "refresh_token": "", "expires_at": 0,
            "scope": "", "email": "",
        }
        self.setWindowTitle("Calendar Sync")
        self.setMinimumWidth(680)
        self.setModal(True)
        self._build_ui()
        self._load()

    # -- build ----------------------------------------------------------

    def _field_ss(self, t):
        return (
            f"QLineEdit{{border:1px solid {t.border};border-radius:6px;"
            f"padding:6px 10px;font-size:12px;background:{t.bg_input};"
            f"color:{t.text_primary};}}"
            f"QLineEdit:focus{{border-color:{t.border_focus};}}"
            f"QComboBox{{border:1px solid {t.border};border-radius:6px;"
            f"padding:5px 10px;font-size:12px;background:{t.bg_input};"
            f"color:{t.text_primary};}}"
            f"QComboBox QAbstractItemView{{background:{t.bg_input};"
            f"color:{t.text_primary};selection-background-color:{t.accent};}}"
        )

    def _apply_theme(self):
        t = _t()
        self.setStyleSheet(
            f"QDialog{{background:{t.bg_window};}}"
            f"QLabel{{color:{t.text_primary};background:transparent;}}"
            f"QTabBar::tab{{background:{t.bg_panel};color:{t.text_muted};"
            f"padding:6px 14px;border:1px solid {t.border};"
            f"border-bottom:none;border-radius:6px 6px 0 0;margin-right:2px;"
            f"font-size:12px;}}"
            f"QTabBar::tab:selected{{background:{t.accent};color:{t.accent_text};"
            f"border-color:{t.accent};font-weight:600;}}"
            f"QTabWidget::pane{{border:1px solid {t.border};border-radius:0 6px 6px 6px;}}"
            + self._field_ss(t)
        )
        self._status.setStyleSheet(
            f"background:{t.bg_panel};border:1px solid {t.border};"
            f"border-radius:6px;padding:8px 10px;font-size:11px;"
            f"color:{t.text_muted};")
        self._help_lbl.setStyleSheet(
            f"background:{t.accent_light};color:{t.accent};"
            f"border-left:3px solid {t.accent};border-radius:0 6px 6px 0;"
            f"padding:8px 10px;font-size:11px;")
        self._ntfy_help.setStyleSheet(self._help_lbl.styleSheet())

    def _build_ui(self):
        t = _t()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(10)

        outer.addWidget(_lbl("Calendar Sync", 15, bold=True))
        outer.addWidget(_lbl(
            "Send litigation deadlines to your own calendar, or push "
            "reminders to your phone.", 10, color=t.text_muted))

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_caldav_tab(), "CalDAV Calendar")
        self._tabs.addTab(self._build_google_tab(), "Google Calendar")
        self._tabs.addTab(self._build_ntfy_tab(), "ntfy Reminders (fallback)")
        outer.addWidget(self._tabs, 1)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setMinimumHeight(38)
        outer.addWidget(self._status)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._disconnect_btn = _btn("Disconnect CalDAV", "outline", height=34)
        self._disconnect_btn.clicked.connect(self._disconnect)
        footer.addWidget(self._disconnect_btn)
        footer.addStretch(1)
        self._save_btn = _btn("Save", "secondary", height=34)
        self._save_btn.clicked.connect(lambda: self._save_all(notify=True))
        footer.addWidget(self._save_btn)
        self._sync_btn = _btn("Sync Now", "primary", height=34)
        self._sync_btn.setToolTip("Push open deadlines to CalDAV and send any due ntfy reminders")
        self._sync_btn.clicked.connect(self._sync)
        footer.addWidget(self._sync_btn)
        self._close_btn = _btn("Close", "outline", height=34)
        self._close_btn.clicked.connect(self.reject)
        footer.addWidget(self._close_btn)
        outer.addLayout(footer)
        self._apply_theme()

    def _build_caldav_tab(self):
        t = _t()
        page = QVBoxLayout()
        page.setContentsMargins(14, 12, 14, 12)
        page.setSpacing(4)

        page.addWidget(_lbl("Provider", 10, bold=True, color=t.text_muted))
        self._provider = QComboBox()
        for preset in _PRESETS:
            self._provider.addItem(preset["name"], preset["key"])
        self._provider.currentIndexChanged.connect(self._on_provider)
        page.addWidget(self._provider)

        page.addWidget(_lbl("Server address", 10, bold=True, color=t.text_muted))
        self._server = QLineEdit()
        self._server.setFixedHeight(34)
        page.addWidget(self._server)

        page.addWidget(_lbl("Username / email", 10, bold=True, color=t.text_muted))
        self._username = QLineEdit()
        self._username.setFixedHeight(34)
        page.addWidget(self._username)

        page.addWidget(_lbl("App password", 10, bold=True, color=t.text_muted))
        pwd_row = QHBoxLayout()
        pwd_row.setSpacing(8)
        self._password = QLineEdit()
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.setFixedHeight(34)
        pwd_row.addWidget(self._password, 1)
        self._show_pwd = QCheckBox("Show password")
        self._show_pwd.toggled.connect(
            lambda on: self._password.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        pwd_row.addWidget(self._show_pwd)
        page.addLayout(pwd_row)

        self._help_lbl = QLabel("")
        self._help_lbl.setWordWrap(True)
        self._help_lbl.hide()
        page.addWidget(self._help_lbl)

        page.addWidget(_lbl("Calendar", 10, bold=True, color=t.text_muted))
        cal_row = QHBoxLayout()
        cal_row.setSpacing(8)
        self._calendar = QComboBox()
        self._calendar.setMinimumWidth(300)
        cal_row.addWidget(self._calendar, 1)
        self._test_btn = _btn("Test & Load", "outline", height=34)
        self._test_btn.clicked.connect(self._test)
        cal_row.addWidget(self._test_btn)
        self._create_btn = _btn("Create", "outline", height=34)
        self._create_btn.setToolTip(
            f"Create a new calendar named {DEFAULT_CALENDAR_NAME}")
        self._create_btn.clicked.connect(self._create)
        cal_row.addWidget(self._create_btn)
        page.addLayout(cal_row)

        page.addSpacing(4)
        self._hide_details = QCheckBox("Hide client name and case details")
        self._hide_details.setToolTip(
            "Off by default: events show the client, court, case type and AY. "
            "Turn on if you share this calendar with other people.")
        page.addWidget(self._hide_details)
        self._include_pan = QCheckBox("Include PAN in the event description")
        page.addWidget(self._include_pan)
        self._auto_sync = QCheckBox("Sync automatically after a refresh")
        page.addWidget(self._auto_sync)

        self._caldav_status = QLabel("")
        self._caldav_status.setWordWrap(True)
        self._caldav_status.setStyleSheet(
            f"color:{t.text_muted};font-size:11px;padding-top:6px;")
        page.addWidget(self._caldav_status)
        page.addStretch(1)

        host = QWidget()
        host.setLayout(page)
        return host

    def _build_google_tab(self):
        t = _t()
        page = QVBoxLayout()
        page.setContentsMargins(14, 12, 14, 12)
        page.setSpacing(4)

        help_lbl = QLabel(
            "Connect your own Google account. The app asks only for the "
            "calendar.app.created permission, so it can create and manage a "
            "separate 'AayDocCapio Litigation' calendar and never reads your "
            "personal calendars. You need a Desktop app OAuth client from "
            "your own Google Cloud project; the setup guide is in "
            "Documentation/google_calendar_setup.md.")
        help_lbl.setWordWrap(True)
        help_lbl.setStyleSheet(
            f"background:{t.accent_light};color:{t.accent};"
            f"border-left:3px solid {t.accent};border-radius:0 6px 6px 0;"
            f"padding:8px 10px;font-size:11px;")
        page.addWidget(help_lbl)

        page.addWidget(_lbl("OAuth client ID", 10, bold=True, color=t.text_muted))
        client_row = QHBoxLayout()
        client_row.setSpacing(8)
        self._g_client_id = QLineEdit()
        self._g_client_id.setFixedHeight(34)
        client_row.addWidget(self._g_client_id, 1)
        self._g_import_btn = _btn("Import JSON…", "outline", height=34)
        self._g_import_btn.setToolTip(
            "Load the Desktop app client JSON downloaded from Google Cloud.")
        self._g_import_btn.clicked.connect(self._google_import_client)
        client_row.addWidget(self._g_import_btn)
        page.addLayout(client_row)

        page.addWidget(_lbl("OAuth client secret (optional)", 10, bold=True,
                            color=t.text_muted))
        self._g_client_secret = QLineEdit()
        self._g_client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self._g_client_secret.setFixedHeight(34)
        page.addWidget(self._g_client_secret)

        connect_row = QHBoxLayout()
        connect_row.setSpacing(8)
        self._g_connect_btn = _btn("Connect Google Account", "primary", height=34)
        self._g_connect_btn.clicked.connect(self._google_connect)
        connect_row.addWidget(self._g_connect_btn)
        self._g_disconnect_btn = _btn("Disconnect", "outline", height=34)
        self._g_disconnect_btn.clicked.connect(self._google_disconnect)
        connect_row.addWidget(self._g_disconnect_btn)
        self._g_cancel_btn = _btn("Cancel Sign-in", "outline", height=34)
        self._g_cancel_btn.clicked.connect(self._google_cancel)
        self._g_cancel_btn.hide()
        connect_row.addWidget(self._g_cancel_btn)
        connect_row.addStretch(1)
        page.addLayout(connect_row)

        self._g_account_lbl = QLabel("")
        self._g_account_lbl.setWordWrap(True)
        self._g_account_lbl.setStyleSheet(
            f"color:{t.text_muted};font-size:11px;padding-top:4px;")
        page.addWidget(self._g_account_lbl)

        self._g_auth_link = QLabel("")
        self._g_auth_link.setOpenExternalLinks(True)
        self._g_auth_link.setTextFormat(Qt.TextFormat.RichText)
        self._g_auth_link.setWordWrap(True)
        self._g_auth_link.hide()
        page.addWidget(self._g_auth_link)

        page.addWidget(_lbl("Calendar", 10, bold=True, color=t.text_muted))
        cal_row = QHBoxLayout()
        cal_row.setSpacing(8)
        self._g_calendar_lbl = QLabel("")
        self._g_calendar_lbl.setWordWrap(True)
        cal_row.addWidget(self._g_calendar_lbl, 1)
        self._g_calendar_btn = _btn("Create / Repair", "outline", height=34)
        self._g_calendar_btn.setToolTip(
            "Verify the app calendar; create it if it is missing.")
        self._g_calendar_btn.clicked.connect(lambda: self._google_ensure_calendar())
        cal_row.addWidget(self._g_calendar_btn)
        self._g_new_calendar_btn = _btn("New Calendar…", "outline", height=34)
        self._g_new_calendar_btn.setToolTip(
            "Create a fresh calendar and forget the old ownership map. Old "
            "events stay in the old calendar until you delete it in Google.")
        self._g_new_calendar_btn.clicked.connect(self._google_new_calendar)
        cal_row.addWidget(self._g_new_calendar_btn)
        page.addLayout(cal_row)

        page.addSpacing(4)
        self._g_hide = QCheckBox("Hide client name and case details")
        self._g_hide.setToolTip(
            "Off by default: events show the client, court, case type and AY.")
        page.addWidget(self._g_hide)
        self._g_pan = QCheckBox("Include PAN in the event description")
        page.addWidget(self._g_pan)
        self._g_auto = QCheckBox("Sync automatically after a refresh")
        page.addWidget(self._g_auto)

        self._g_status = QLabel("")
        self._g_status.setWordWrap(True)
        self._g_status.setStyleSheet(
            f"color:{t.text_muted};font-size:11px;padding-top:6px;")
        page.addWidget(self._g_status)
        page.addStretch(1)

        host = QWidget()
        host.setLayout(page)
        return host

    def _build_ntfy_tab(self):
        t = _t()
        page = QVBoxLayout()
        page.setContentsMargins(14, 12, 14, 12)
        page.setSpacing(4)

        self._ntfy_enabled = QCheckBox("Send deadline reminders with ntfy")
        page.addWidget(self._ntfy_enabled)

        self._ntfy_help = QLabel(
            "ntfy is a free push service for phones and desktops. Use it as a "
            "fallback when no CalDAV calendar is connected, or alongside it "
            "for alerts. Install the ntfy app, subscribe to your topic, and "
            "reminders arrive as notifications. Anyone who knows the topic "
            "name can read it, so pick a long, hard-to-guess topic or add a "
            "login.")
        self._ntfy_help.setWordWrap(True)
        page.addWidget(self._ntfy_help)

        page.addWidget(_lbl("Server", 10, bold=True, color=t.text_muted))
        self._ntfy_url = QLineEdit()
        self._ntfy_url.setFixedHeight(34)
        page.addWidget(self._ntfy_url)

        page.addWidget(_lbl("Topic (a private, hard-to-guess name)", 10,
                            bold=True, color=t.text_muted))
        self._ntfy_topic = QLineEdit()
        self._ntfy_topic.setFixedHeight(34)
        self._ntfy_topic.setPlaceholderText("e.g. aaydoc-7xk2m-9qp4v")
        page.addWidget(self._ntfy_topic)

        page.addWidget(_lbl("Login", 10, bold=True, color=t.text_muted))
        self._ntfy_auth = QComboBox()
        for value, label in _NTFY_AUTH_MODES:
            self._ntfy_auth.addItem(label, value)
        self._ntfy_auth.currentIndexChanged.connect(self._on_ntfy_auth)
        page.addWidget(self._ntfy_auth)

        self._ntfy_secret_lbl = _lbl("", 10, bold=True, color=t.text_muted)
        self._ntfy_secret = QLineEdit()
        self._ntfy_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self._ntfy_secret.setFixedHeight(34)
        page.addWidget(self._ntfy_secret_lbl)
        page.addWidget(self._ntfy_secret)

        page.addWidget(_lbl("Remind me", 10, bold=True, color=t.text_muted))
        days_row = QHBoxLayout()
        days_row.setSpacing(10)
        self._ntfy_days = {}
        for value, label in _DAYS:
            box = QCheckBox(label)
            self._ntfy_days[value] = box
            days_row.addWidget(box)
        days_row.addStretch(1)
        page.addLayout(days_row)
        self._ntfy_morning = QCheckBox("On the day itself")
        page.addWidget(self._ntfy_morning)

        page.addWidget(_lbl("Priority", 10, bold=True, color=t.text_muted))
        self._ntfy_priority = QComboBox()
        for value, label in _NTFY_SEVERITIES:
            self._ntfy_priority.addItem(label, value)
        page.addWidget(self._ntfy_priority)

        page.addSpacing(6)
        self._ntfy_fallback = QCheckBox(
            "Also push a digest when CalDAV sync fails or is not connected")
        self._ntfy_fallback.setChecked(True)
        self._ntfy_fallback.setToolTip(
            "Normal deadlines still appear in CalDAV. Use ntfy as the safety "
            "net so a broken sync never means a missed hearing.")
        page.addWidget(self._ntfy_fallback)

        test_row = QHBoxLayout()
        test_row.addStretch(1)
        self._ntfy_test_btn = _btn("Send Test Notification", "outline", height=34)
        self._ntfy_test_btn.clicked.connect(self._ntfy_test)
        test_row.addWidget(self._ntfy_test_btn)
        page.addLayout(test_row)
        page.addStretch(1)

        host = QWidget()
        host.setLayout(page)
        return host

    # -- load / collect -------------------------------------------------

    def _load(self):
        cfg = self._vault.get_calendar_settings()
        self._cfg = cfg
        key = (cfg.get("calendar_provider") or "custom").lower()
        idx = self._provider.findData(key)
        self._provider.setCurrentIndex(idx if idx >= 0 else self._provider.count() - 1)
        self._on_provider()
        self._server.setText(cfg.get("calendar_server_url") or "")
        self._last_preset_server = self._server.text()
        self._username.setText(cfg.get("calendar_username") or "")
        self._password.setText(cfg.get("calendar_password") or "")
        self._hide_details.setChecked(bool(cfg.get("calendar_hide_details")))
        self._include_pan.setChecked(bool(cfg.get("calendar_include_pan")))
        self._auto_sync.setChecked(bool(cfg.get("calendar_auto_sync")))
        if cfg.get("calendar_url"):
            self._calendar.addItem(
                cfg.get("calendar_name") or "Saved calendar",
                cfg["calendar_url"])
        self._caldav_status.setText(caldav_status(cfg))

        ncfg = self._vault.get_ntfy_settings()
        self._ntfy_enabled.setChecked(bool(ncfg.get("ntfy_enabled")))
        self._ntfy_url.setText(ncfg.get("ntfy_url") or ntfy.DEFAULT_URL)
        self._ntfy_topic.setText(ncfg.get("ntfy_topic") or "")
        mode = ncfg.get("ntfy_secret_mode") or ""
        idx = self._ntfy_auth.findData(mode)
        self._ntfy_auth.setCurrentIndex(idx if idx >= 0 else 0)
        self._ntfy_secret.setText(ncfg.get("ntfy_secret") or "")
        days = set(int(d) for d in (ncfg.get("ntfy_notify_days") or []))
        for value, box in self._ntfy_days.items():
            box.setChecked(value in days)
        if not days:
            self._ntfy_days[7].setChecked(True)
            self._ntfy_days[1].setChecked(True)
        self._ntfy_morning.setChecked(bool(ncfg.get("ntfy_notify_morning", True)))
        idx = self._ntfy_priority.findData(ncfg.get("ntfy_priority") or "default")
        self._ntfy_priority.setCurrentIndex(max(0, idx))
        self._on_ntfy_auth()
        self._set_ntfy_enabled(self._ntfy_enabled.isChecked())
        self._ntfy_enabled.toggled.connect(self._set_ntfy_enabled)

        gcfg = self._vault.get_google_calendar_settings()
        self._google_cfg = gcfg
        self._g_client_id.setText(gcfg.get("google_client_id") or "")
        self._g_client_secret.setText(gcfg.get("google_client_secret") or "")
        self._g_hide.setChecked(bool(gcfg.get("google_hide_details")))
        self._g_pan.setChecked(bool(gcfg.get("google_include_pan")))
        self._g_auto.setChecked(bool(gcfg.get("google_auto_sync")))
        self._google_calendar_id = gcfg.get("google_calendar_id") or ""
        self._google_calendar_name = (
            gcfg.get("google_calendar_name") or GOOGLE_CALENDAR_NAME)
        self._google_tokens = {
            "access_token": gcfg.get("google_access_token") or "",
            "refresh_token": gcfg.get("google_refresh_token") or "",
            "expires_at": int(gcfg.get("google_token_expires") or 0),
            "scope": gcfg.get("google_scope") or "",
            "email": gcfg.get("google_email") or "",
        }
        self._refresh_google_labels()
        self._caldav_status.setText(self._combined_status())
        self._status.setText(self._combined_status())

    def _combined_status(self) -> str:
        return caldav_status(
            self._vault.get_calendar_settings(),
            self._vault.get_ntfy_settings(),
            self._vault.get_google_calendar_settings())

    def _refresh_google_labels(self):
        email = self._google_tokens.get("email") or ""
        if self._google_tokens.get("refresh_token"):
            self._g_account_lbl.setText(
                f"Connected as {email}" if email
                else "Google account connected. The email was not shared.")
            self._g_connect_btn.setText("Reconnect Google Account")
        else:
            self._g_account_lbl.setText("No Google account connected.")
            self._g_connect_btn.setText("Connect Google Account")
        if self._google_calendar_id:
            name = self._google_calendar_name or GOOGLE_CALENDAR_NAME
            self._g_calendar_lbl.setText(f"Calendar: {name}")
        else:
            self._g_calendar_lbl.setText(
                "No app calendar yet. Connect, then click Create / Repair.")
        status = self._google_cfg.get("google_last_status") or ""
        self._g_status.setText(status)

    def _collect_caldav(self, require_calendar: bool = True) -> dict:
        calendar_url = self._calendar.currentData() or ""
        if require_calendar and not calendar_url:
            raise CalDAVError("Choose or create a calendar first.")
        return {
            "calendar_sync_enabled": bool(calendar_url),
            "calendar_provider": self._provider.currentData() or "custom",
            "calendar_server_url": self._server.text().strip(),
            "calendar_username": self._username.text().strip(),
            "calendar_password": self._password.text(),
            "calendar_url": calendar_url,
            "calendar_name": (self._calendar.currentText()
                              if calendar_url else ""),
            "calendar_hide_details": self._hide_details.isChecked(),
            "calendar_include_pan": self._include_pan.isChecked(),
            "calendar_auto_sync": self._auto_sync.isChecked(),
        }

    def _collect_ntfy(self) -> dict:
        mode = self._ntfy_auth.currentData() or ""
        return {
            "ntfy_enabled": self._ntfy_enabled.isChecked(),
            "ntfy_url": self._ntfy_url.text().strip() or ntfy.DEFAULT_URL,
            "ntfy_topic": self._ntfy_topic.text().strip(),
            "ntfy_secret_mode": mode,
            "ntfy_secret": self._ntfy_secret.text() if mode else "",
            "ntfy_priority": self._ntfy_priority.currentData() or "default",
            "ntfy_notify_days": sorted(
                (value for value, box in self._ntfy_days.items()
                 if box.isChecked()), reverse=True),
            "ntfy_notify_morning": self._ntfy_morning.isChecked(),
        }

    def _save_caldav(self) -> dict | None:
        try:
            cfg = self._collect_caldav(require_calendar=False)
        except CalDAVError as exc:
            self._status.setText(str(exc))
            return None
        old = self._vault.get_calendar_settings()
        cfg["calendar_event_map"] = old.get("calendar_event_map") or {}
        cfg["calendar_last_sync"] = old.get("calendar_last_sync") or ""
        cfg["calendar_last_status"] = old.get("calendar_last_status") or ""
        # A different target calendar must never inherit the old ownership map.
        if old.get("calendar_url") and old.get("calendar_url") != cfg["calendar_url"]:
            cfg["calendar_event_map"] = {}
            cfg["calendar_last_sync"] = ""
            cfg["calendar_last_status"] = ""
        self._vault.save_calendar_settings(cfg)
        self._cfg = self._vault.get_calendar_settings()
        return cfg

    def _save_ntfy(self) -> dict | None:
        cfg = self._collect_ntfy()
        old = self._vault.get_ntfy_settings()
        cfg["ntfy_last_sent"] = old.get("ntfy_last_sent") or {}
        cfg["ntfy_last_status"] = old.get("ntfy_last_status") or ""
        self._vault.save_ntfy_settings(cfg)
        return self._vault.get_ntfy_settings()

    def _save_all(self, notify: bool = False):
        self._save_caldav()
        self._save_ntfy()
        self._save_google()
        self._caldav_status.setText(self._combined_status())
        if notify:
            self._status.setText("Saved. " + self._combined_status())
        self.synced.emit()

    # -- Google Calendar -------------------------------------------------

    def _collect_google(self) -> dict:
        tokens = self._google_tokens
        return {
            "google_sync_enabled": bool(tokens.get("refresh_token")),
            "google_client_id": self._g_client_id.text().strip(),
            "google_client_secret": self._g_client_secret.text(),
            "google_refresh_token": tokens.get("refresh_token") or "",
            "google_access_token": tokens.get("access_token") or "",
            "google_token_expires": int(tokens.get("expires_at") or 0),
            "google_scope": tokens.get("scope") or "",
            "google_email": tokens.get("email") or "",
            "google_calendar_id": self._google_calendar_id,
            "google_calendar_name": self._google_calendar_name,
            "google_hide_details": self._g_hide.isChecked(),
            "google_include_pan": self._g_pan.isChecked(),
            "google_auto_sync": self._g_auto.isChecked(),
        }

    def _save_google(self) -> dict:
        cfg = self._collect_google()
        old = self._vault.get_google_calendar_settings()
        cfg["google_event_map"] = old.get("google_event_map") or {}
        cfg["google_last_sync"] = old.get("google_last_sync") or ""
        cfg["google_last_status"] = old.get("google_last_status") or ""
        if old.get("google_calendar_id") \
                and old["google_calendar_id"] != cfg["google_calendar_id"]:
            cfg["google_event_map"] = {}
            cfg["google_last_sync"] = ""
            cfg["google_last_status"] = ""
        self._vault.save_google_calendar_settings(cfg)
        self._google_cfg = self._vault.get_google_calendar_settings()
        return self._google_cfg

    def _google_provider(self):
        return gcal_auth.GoogleTokenProvider(
            self._g_client_id.text().strip(),
            self._g_client_secret.text(),
            self._google_tokens.get("refresh_token") or "",
            self._google_tokens.get("access_token") or "",
            int(self._google_tokens.get("expires_at") or 0))

    def _google_import_client(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Google OAuth client JSON", "",
            "JSON files (*.json);;All files (*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            body = data.get("installed") or data.get("web") or data
            client_id = str(body.get("client_id") or "").strip()
            secret = str(body.get("client_secret") or "").strip()
            if not client_id:
                raise ValueError("no client_id in this file")
        except Exception as exc:  # noqa: BLE001
            self._g_status.setText(f"Could not read that client JSON: {exc}")
            return
        self._g_client_id.setText(client_id)
        self._g_client_secret.setText(secret)
        self._g_status.setText(
            "Client loaded. Click Connect Google Account.")

    def _google_connect(self):
        self._save_google()
        client_id = self._g_client_id.text().strip()
        if not client_id:
            self._g_status.setText(
                "Enter the OAuth client ID first, or import the client JSON.")
            return
        auth = gcal_auth.GoogleCalendarAuth(
            client_id, self._g_client_secret.text())
        try:
            info = auth.start()
        except Exception as exc:  # noqa: BLE001
            self._g_status.setText(f"Could not start Google sign-in: {exc}")
            return
        self._google_auth = auth
        self._g_auth_link.setText(
            f'<a href="{info["auth_url"]}">Open the Google sign-in page</a>')
        self._g_auth_link.show()
        self._g_cancel_btn.show()
        self._g_status.setText(
            "Waiting for Google sign-in in your browser. If no window opened, "
            "use the link above.")
        try:
            webbrowser.open(info["auth_url"])
        except Exception:
            pass

        def work():
            tokens = auth.wait(180)
            try:
                tokens["email"] = gcal_auth.fetch_userinfo(
                    tokens["access_token"]).get("email", "")
            except gcal_auth.GoogleAuthError:
                tokens["email"] = ""
            return tokens

        self._run(work, self._on_google_tokens,
                  on_fail=self._on_google_auth_failed)

    def _on_google_tokens(self, tokens):
        self._google_auth = None
        self._g_auth_link.hide()
        self._g_cancel_btn.hide()
        self._google_tokens = {
            "access_token": tokens.get("access_token") or "",
            "refresh_token": tokens.get("refresh_token") or "",
            "expires_at": int(tokens.get("expires_at") or 0),
            "scope": tokens.get("scope") or "",
            "email": tokens.get("email") or "",
        }
        self._save_google()
        self._refresh_google_labels()
        self._g_status.setText(
            "Google account connected. Preparing the app calendar…")
        self._google_ensure_calendar()

    def _on_google_auth_failed(self, message):
        if self._google_auth is not None:
            self._google_auth.close()
            self._google_auth = None
        self._g_auth_link.hide()
        self._g_cancel_btn.hide()
        self._g_status.setText(f"Google sign-in failed: {message}")

    def _google_cancel(self):
        if self._google_auth is not None:
            self._google_auth.close()
            self._g_status.setText("Cancelling Google sign-in…")

    def _google_disconnect(self):
        token = self._google_tokens.get("refresh_token") or ""
        self._run(lambda: gcal_auth.revoke_token(token),
                  self._on_google_disconnected)

    def _on_google_disconnected(self, _revoked):
        self._google_tokens = {
            "access_token": "", "refresh_token": "", "expires_at": 0,
            "scope": "", "email": "",
        }
        self._save_google()
        self._refresh_google_labels()
        self._g_status.setText(
            "Google account disconnected. The app calendar and its events "
            "were left in place.")

    def _google_ensure_calendar(self, force_new: bool = False):
        if not self._google_tokens.get("refresh_token"):
            self._g_status.setText("Connect the Google account first.")
            return
        provider = self._google_provider()
        existing = "" if force_new else self._google_calendar_id
        name = self._google_calendar_name or GOOGLE_CALENDAR_NAME

        def work():
            client = GoogleCalendarClient(provider)
            if existing:
                try:
                    client.get_calendar(existing)
                    return {"id": existing, "name": name,
                            "state": provider.state()}
                except (GoogleNotFound, GoogleGone):
                    pass
            created = client.create_calendar(GOOGLE_CALENDAR_NAME)
            calendar_id = str(created.get("id") or "").strip()
            if not calendar_id:
                raise GoogleAPIError(
                    "Google created the calendar but did not return its id.")
            return {"id": calendar_id,
                    "name": created.get("summary") or GOOGLE_CALENDAR_NAME,
                    "state": provider.state()}

        self._run(work, self._on_google_calendar_ready,
                  on_fail=lambda msg: self._g_status.setText(
                      f"Could not prepare the Google calendar: {msg}"))

    def _on_google_calendar_ready(self, result):
        self._google_calendar_id = result["id"]
        self._google_calendar_name = result["name"]
        state = result.get("state") or {}
        self._google_tokens["access_token"] = state.get(
            "google_access_token", self._google_tokens.get("access_token", ""))
        self._google_tokens["expires_at"] = state.get(
            "google_token_expires", self._google_tokens.get("expires_at", 0))
        self._save_google()
        self._refresh_google_labels()
        self._g_status.setText(
            "Ready. Click Sync Now to push the open deadlines.")

    def _google_new_calendar(self):
        answer = QMessageBox.question(
            self, "Create a new Google calendar?",
            "This creates a fresh 'AayDocCapio Litigation' calendar and "
            "forgets which events the app owns. Events in the old calendar "
            "are not deleted; you can remove that calendar in Google.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._google_calendar_id = ""
        self._google_calendar_name = GOOGLE_CALENDAR_NAME
        self._save_google()
        self._google_ensure_calendar(force_new=True)

    def _google_sync_config(self):
        if not (self._g_client_id.text().strip()
                and self._google_tokens.get("refresh_token")):
            return None, None
        cfg = self._collect_google()
        cfg["google_event_map"] = (
            self._vault.get_google_calendar_settings().get("google_event_map")
            or {})
        provider = self._google_provider()
        cfg["access_token_provider"] = provider
        return cfg, provider

    # -- provider -------------------------------------------------------

    def _on_provider(self):
        preset = _PRESETS[self._provider.currentIndex()]
        server = preset.get("server", "")
        current = self._server.text().strip()
        if not current or current == self._last_preset_server:
            self._server.setText(server)
            self._last_preset_server = server
        self._server.setPlaceholderText(preset.get("placeholder", server))
        self._help = preset.get("help", "")
        self._help_lbl.setText(self._help)
        self._help_lbl.setVisible(bool(self._help))

    def _on_ntfy_auth(self):
        mode = self._ntfy_auth.currentData() or ""
        enabled = self._ntfy_enabled.isChecked() if hasattr(self, "_ntfy_enabled") else True
        show = bool(mode)
        if mode == "basic":
            self._ntfy_secret_lbl.setText("Username and password (user:password)")
            self._ntfy_secret.setPlaceholderText("user:password")
        else:
            self._ntfy_secret_lbl.setText("Access token")
            self._ntfy_secret.setPlaceholderText("tk_…")
        self._ntfy_secret.setVisible(show)
        self._ntfy_secret_lbl.setVisible(show)
        self._ntfy_secret.setEnabled(enabled and show)

    def _set_ntfy_enabled(self, enabled: bool):
        mode = self._ntfy_auth.currentData() or ""
        for widget in (self._ntfy_url, self._ntfy_topic, self._ntfy_auth,
                       self._ntfy_priority, self._ntfy_morning,
                       self._ntfy_fallback, self._ntfy_test_btn,
                       self._ntfy_secret_lbl):
            widget.setEnabled(enabled)
        for box in self._ntfy_days.values():
            box.setEnabled(enabled)
        self._on_ntfy_auth()
        self._ntfy_secret.setEnabled(enabled and bool(mode))

    # -- worker ---------------------------------------------------------

    def _run(self, fn, on_done, on_fail=None):
        if self._busy:
            return
        self._busy = True
        self._set_busy(True, "Working…")
        bridge = _Bridge(self)
        self._bridge = bridge

        def work():
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 — surfaced to the dialog
                try:
                    bridge.failed.emit(str(exc))
                except RuntimeError:
                    pass
                return
            try:
                bridge.done.emit(result)
            except RuntimeError:
                pass

        bridge.done.connect(lambda result: self._finish(on_done, result))
        bridge.failed.connect(
            lambda message: self._finish_fail(message, on_fail))
        threading.Thread(target=work, daemon=True).start()

    def _finish(self, on_done, result):
        self._busy = False
        self._bridge = None
        self._set_busy(False)
        on_done(result)

    def _finish_fail(self, message: str, on_fail=None):
        self._busy = False
        self._bridge = None
        self._set_busy(False)
        if on_fail is not None:
            on_fail(message)
        else:
            self._status.setText(f"Could not connect: {message}")

    def _on_failed(self, message: str):
        self._finish_fail(message)

    def _set_busy(self, busy: bool, message: str = ""):
        for button in (self._test_btn, self._create_btn, self._save_btn,
                       self._sync_btn, self._disconnect_btn, self._close_btn,
                       self._ntfy_test_btn, self._g_connect_btn,
                       self._g_disconnect_btn, self._g_calendar_btn,
                       self._g_new_calendar_btn, self._g_import_btn):
            button.setEnabled(not busy)
        if not busy:
            self._g_cancel_btn.hide()
        if busy and message:
            self._status.setText(message)

    # -- CalDAV actions -------------------------------------------------

    def _test(self):
        try:
            cfg = self._collect_caldav(require_calendar=False)
        except CalDAVError as exc:
            self._status.setText(str(exc))
            return
        self._run(lambda: test_connection(cfg), self._on_calendars)

    def _on_calendars(self, calendars):
        saved = self._calendar.currentData()
        self._calendar.clear()
        for calendar in calendars:
            self._calendar.addItem(calendar["name"], calendar["url"])
        if saved:
            idx = self._calendar.findData(saved)
            if idx >= 0:
                self._calendar.setCurrentIndex(idx)
        if self._calendar.findData(saved) < 0:
            idx = self._calendar.findText(DEFAULT_CALENDAR_NAME)
            if idx >= 0:
                self._calendar.setCurrentIndex(idx)
        self._status.setText(
            f"Connected. {len(calendars)} calendar(s) found. "
            "Choose one, then Save or Sync Now.")

    def _create(self):
        try:
            cfg = self._collect_caldav(require_calendar=False)
        except CalDAVError as exc:
            self._status.setText(str(exc))
            return
        self._run(lambda: create_app_calendar(cfg), self._on_created)

    def _on_created(self, calendar):
        idx = self._calendar.findData(calendar["url"])
        if idx < 0:
            self._calendar.addItem(calendar["name"], calendar["url"])
            idx = self._calendar.count() - 1
        self._calendar.setCurrentIndex(idx)
        self._status.setText(
            f"Calendar '{calendar['name']}' is ready. Click Save, then Sync Now.")

    # -- ntfy actions ---------------------------------------------------

    def _ntfy_test(self):
        cfg = self._collect_ntfy()
        if not cfg["ntfy_topic"]:
            self._status.setText("Enter an ntfy topic first.")
            return
        self._run(lambda: ntfy.test_settings(cfg), self._on_ntfy_tested)

    def _on_ntfy_tested(self, result):
        self._status.setText(result.get("status", "Test notification sent."))

    def _record_ntfy(self, result: dict):
        cfg = self._vault.get_ntfy_settings()
        if result.get("state") is not None:
            cfg["ntfy_last_sent"] = result["state"]
        cfg["ntfy_last_status"] = result.get("status", "")
        self._vault.save_ntfy_settings(cfg)

    # -- sync -----------------------------------------------------------

    def _data(self):
        try:
            data = self._data_provider() or ([], [], {})
            cases, events, matters = data
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"Could not read litigation data: {exc}")
            return None
        return cases, events, matters

    def _sync(self):
        caldav_cfg = self._save_caldav()
        ntfy_cfg = self._save_ntfy()
        self._save_google()
        google_cfg, provider = self._google_sync_config()
        data = self._data()
        if data is None:
            return
        cases, events, matters = data

        fallback_enabled = self._ntfy_fallback.isChecked()

        def work():
            result = {"caldav": None, "caldav_error": "",
                      "google": None, "google_error": "",
                      "google_state": None, "ntfy": None}
            errors: list[str] = []

            if caldav_cfg and caldav_cfg.get("calendar_url"):
                try:
                    result["caldav"] = sync_calendar(
                        caldav_cfg, cases, events, matters)
                except Exception as exc:  # noqa: BLE001
                    result["caldav_error"] = str(exc)
                    errors.append(str(exc))
            if google_cfg:
                try:
                    result["google"] = gcal_service.sync_calendar(
                        google_cfg, cases, events, matters)
                    result["google_state"] = (
                        provider.state() if provider is not None else None)
                except Exception as exc:  # noqa: BLE001
                    result["google_error"] = str(exc)
                    errors.append(str(exc))
            if ntfy_cfg.get("ntfy_enabled"):
                sent = ntfy.send_reminders(
                    ntfy_cfg, cases, events, matters)
                if errors and fallback_enabled and not sent.get("sent"):
                    next_cfg = dict(
                        ntfy_cfg, ntfy_last_sent=sent.get("state") or {})
                    digest = ntfy.send_digest(
                        next_cfg, cases, events, matters, force=True)
                    if digest.get("state") is not None:
                        state = dict(digest["state"])
                        state["reminders"] = (
                            (sent.get("state") or {}).get("reminders") or {})
                        sent["state"] = state
                    sent["status"] = (
                        f"{sent.get('status', '')} — {digest.get('status', '')}")
                result["ntfy"] = sent
            return result

        self._run(work, self._on_sync_done)

    def _on_sync_done(self, result):
        lines = []
        caldav = result.get("caldav")
        if caldav:
            cfg = self._vault.get_calendar_settings()
            cfg["calendar_event_map"] = caldav["map"]
            cfg["calendar_last_sync"] = caldav["timestamp"]
            cfg["calendar_last_status"] = caldav["status"]
            self._vault.save_calendar_settings(cfg)
            lines.append(f"CalDAV: {caldav['status']} ({caldav['timestamp']}).")
            if caldav["errors"]:
                lines.append(f"First CalDAV problem: {caldav['errors'][0]}")
        elif result.get("caldav_error"):
            lines.append(f"CalDAV sync failed: {result['caldav_error']}")

        google = result.get("google")
        if google:
            gcfg = self._vault.get_google_calendar_settings()
            gcfg["google_event_map"] = google["map"]
            gcfg["google_calendar_id"] = (
                google.get("calendar_id") or gcfg.get("google_calendar_id"))
            gcfg["google_last_sync"] = google["timestamp"]
            gcfg["google_last_status"] = google["status"]
            state = result.get("google_state") or {}
            gcfg["google_access_token"] = state.get(
                "google_access_token", gcfg.get("google_access_token", ""))
            gcfg["google_token_expires"] = state.get(
                "google_token_expires", gcfg.get("google_token_expires", 0))
            self._vault.save_google_calendar_settings(gcfg)
            self._google_cfg = gcfg
            self._google_calendar_id = gcfg.get("google_calendar_id") or ""
            self._google_calendar_name = (
                gcfg.get("google_calendar_name") or GOOGLE_CALENDAR_NAME)
            self._google_tokens["access_token"] = gcfg.get(
                "google_access_token") or ""
            self._google_tokens["expires_at"] = int(
                gcfg.get("google_token_expires") or 0)
            self._refresh_google_labels()
            self._g_status.setText(
                f"{google['status']} ({google['timestamp']}).")
            lines.append(
                f"Google: {google['status']} ({google['timestamp']}).")
            if google["errors"]:
                lines.append(f"First Google problem: {google['errors'][0]}")
        elif result.get("google_error"):
            lines.append(f"Google sync failed: {result['google_error']}")

        ntfy_result = result.get("ntfy")
        if ntfy_result:
            self._record_ntfy(ntfy_result)
            lines.append(f"ntfy: {ntfy_result.get('status', '')}")
        self._caldav_status.setText(self._combined_status())
        self._status.setText(" ".join(l for l in lines if l))
        self.synced.emit()

    def _disconnect(self):
        cfg = self._vault.get_calendar_settings()
        cfg.update({
            "calendar_sync_enabled": False,
            "calendar_url": "",
            "calendar_name": "",
            "calendar_event_map": {},
            "calendar_last_sync": "",
            "calendar_last_status": "",
        })
        self._vault.save_calendar_settings(cfg)
        self._calendar.clear()
        self._caldav_status.setText(self._combined_status())
        self._status.setText("Disconnected. Existing external events were left untouched.")
        self.synced.emit()

    # -- close ----------------------------------------------------------

    def closeEvent(self, event):
        if self._busy:
            self._status.setText("Please wait for the current request to finish.")
            event.ignore()
            return
        super().closeEvent(event)

    def reject(self):
        if self._busy:
            self._status.setText("Please wait for the current request to finish.")
            return
        self._save_caldav()
        self._save_ntfy()
        self._save_google()
        super().reject()
