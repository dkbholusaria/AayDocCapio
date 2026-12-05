"""Shared presentation helpers for the e-Proceedings workspaces.

Income Tax (``ui/eproceedings.py``) and GST (``ui/gst_proceedings.py``) show the
same visual grammar — status pills, tinted counters, panels, muted captions.
The helpers used to live inside the Income Tax module; they are here so the GST
screen can reuse them without importing the whole Income Tax workspace.

Pure presentation only: every colour comes from the active theme (``_t()``),
nothing here reads data or knows about a module.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui._theme import _t


def _pill(text: str, bg: str, fg: str, size: int = 9) -> QLabel:
    """Small rounded status badge sized to its own text."""
    label = QLabel(text)
    label.setStyleSheet(
        f"background:{bg}; color:{fg}; border:none; border-radius:8px;"
        f"padding:2px 7px; font-size:{size}px; font-weight:600;")
    # The badge is sized by its own text — without an explicit size policy Qt
    # lets the parent layout squash it, which clipped the "3d ov" countdown at
    # the card's right edge. Fixed horizontal policy keeps the full text.
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    label.setMinimumWidth(label.fontMetrics().horizontalAdvance(text) + 16)
    return label


def _status_tint(status: str):
    """(background, foreground) for a case/document status word."""
    t = _t()
    key = (status or "").strip().lower()
    if key in ("replied", "closed", "satisfied"):
        return t.success_bg, t.success
    if key in ("overdue", "urgent overdue", "limitation expired"):
        return t.error_bg, t.error
    if key in ("under appeal", "remanded"):
        return t.accent_light, t.accent
    if key in ("open", "appeal window", "2nd appeal window", "pending",
               "window open", "due soon", "scheduled"):
        return t.warning_bg, t.warning
    return t.bg_table_alt, t.text_muted


def _limitation_tint(status: str):
    """(background, foreground) for a limitation row status."""
    t = _t()
    key = (status or "").strip().lower()
    if key == "satisfied":
        return t.success_bg, t.success
    if key == "overdue":
        return t.error_bg, t.error
    if key == "due soon":
        return t.warning_bg, t.warning
    if key in ("open", "scheduled"):
        return t.accent_light, t.accent
    return t.bg_table_alt, t.text_muted


def _urgency_color(urgency: str) -> str:
    t = _t()
    key = (urgency or "").strip().lower()
    if key == "high":
        return t.error
    if key == "medium":
        return t.warning
    return t.text_muted


def _countdown(days) -> tuple[str, str, str]:
    """(text, bg, fg) for a "Nd left" / "Nd ov" countdown badge."""
    t = _t()
    if days is None:
        return "", t.bg_table_alt, t.text_muted
    if days < 0:
        return f"{abs(days)}d ov", t.error_bg, t.error
    if days <= 7:
        return f"{days}d", t.error_bg, t.error
    if days <= 30:
        return f"{days}d", t.warning_bg, t.warning
    return f"{days}d", t.bg_table_alt, t.text_muted


def _clear_layout(layout) -> None:
    """Remove every widget and nested layout from ``layout``."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)
            child.deleteLater()


def _panel(object_name: str = "EprocPanel") -> tuple[QFrame, QVBoxLayout]:
    """A bordered card frame and its body layout."""
    t = _t()
    frame = QFrame()
    frame.setObjectName(object_name)
    frame.setStyleSheet(
        f"QFrame#{object_name} {{ background:{t.bg_panel};"
        f"border:1px solid {t.border}; border-radius:10px; }}")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 11, 12, 11)
    layout.setSpacing(6)
    return frame, layout


def _muted(text: str, size: int = 10) -> QLabel:
    """A wrapped, muted caption label."""
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet(
        f"background:transparent; border:none; color:{_t().text_muted};"
        f"font-size:{size}px;")
    return label


def _scroll_panel() -> tuple[QScrollArea, QVBoxLayout]:
    """A frameless vertical scroll area over a transparent content widget."""
    t = _t()
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setStyleSheet(
        f"QScrollArea {{ background:{t.bg_window}; border:none; }}")
    content = QWidget()
    content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    content.setStyleSheet(f"background:{t.bg_window};")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 2, 0)
    layout.setSpacing(8)
    area.setWidget(content)
    return area, layout


def limitation_note(text: str = "Computed guidance, not legal advice.") -> QLabel:
    """The standing caption every screen that shows limitation dates carries."""
    label = _muted(text, 9)
    label.setObjectName("LimitationNote")
    return label


__all__ = [
    "_pill", "_status_tint", "_limitation_tint", "_urgency_color",
    "_countdown", "_clear_layout", "_panel", "_muted", "_scroll_panel",
    "limitation_note",
]
