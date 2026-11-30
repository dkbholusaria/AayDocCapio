"""Vertical GST case timeline (B-40 WS-2).

A thin subclass of :class:`ui.eproc_timeline.EprocTimeline`: the painted gutter,
chips and card look are reused verbatim, and only the three data hooks are
overridden so they consume :class:`ui.gst_proceedings_model.GstTimelineEntry`
objects (already ordered by the model — notice rows before their orders and
replies). Nothing in ``eproc_timeline.py`` is forked or rewritten.
"""

from __future__ import annotations

import os

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ui._theme import _t
from ui.eproc_timeline import (
    EprocTimeline,
    _chip,
    _Gutter,
    _kind_tint,
    _muted_label,
    _short,
    _status_tint,
)
from ui.widgets import ClickableCard

# GST adds a few kinds Income Tax does not have; their dot colour comes from
# the same theme tokens.
_GST_KIND_DOT = {
    "hearing": "warning",
    "adjournment": "text_muted",
    "manual": "accent",
    "notice": "accent",
    "reply": "success",
    "order": "accent_mca",
    "appeal-order": "warning",
    "remand": "warning",
}

_GST_KIND_TINT = {
    "hearing": ("warning_bg", "warning"),
    "adjournment": ("bg_table_alt", "text_muted"),
    "manual": ("accent_light", "accent"),
}


class GstCaseTimeline(EprocTimeline):
    """GST case timeline over :class:`GstTimelineEntry` rows."""

    entryActivated = pyqtSignal(str)   # entry key

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries: list = []
        self._root: str = ""

    def set_entries(self, entries, root: str) -> None:
        self._entries = list(entries or [])
        self._root = root or ""
        self._rebuild()

    # -- hooks -----------------------------------------------------------

    def _narrative_order(self, entries):
        # The model already sorts parent-then-children by date; keep it.
        return list(entries)

    @staticmethod
    def _entry_kind(entry) -> str:
        return getattr(entry, "kind", "notice")

    @staticmethod
    def _entry_tint(kind: str):
        if kind in _GST_KIND_TINT:
            bg_name, fg_name = _GST_KIND_TINT[kind]
            t = _t()
            return getattr(t, bg_name), getattr(t, fg_name)
        return _kind_tint(kind)

    def _make_card(self, entry) -> ClickableCard:
        t = _t()
        kind = self._entry_kind(entry)
        card = ClickableCard()
        card.setObjectName("EprocTimelineCard")
        card.setProperty("entryKey", getattr(entry, "key", ""))
        card.setStyleSheet(
            f"QFrame#EprocTimelineCard {{"
            f"background:{t.bg_panel}; border:1px solid {t.border};"
            f"border-radius:8px; }}"
            f"QFrame#EprocTimelineCard:hover {{"
            f"border:1px solid {t.accent}; }}")
        card.clicked.connect(
            lambda key=getattr(entry, "key", ""): self.entryActivated.emit(key))

        body = QVBoxLayout(card)
        body.setContentsMargins(12, 10, 12, 10)
        body.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        kind_bg, kind_fg = self._entry_tint(kind)
        top.addWidget(_chip(str(kind).replace("-", " "), kind_bg, kind_fg))
        status = getattr(entry, "status", "") or ""
        if status and status != "Info":
            status_bg, status_fg = _status_tint(status)
            top.addWidget(_chip(status, status_bg, status_fg))
        top.addStretch(1)
        if getattr(entry, "date_text", ""):
            top.addWidget(_muted_label(entry.date_text, 9))
        body.addLayout(top)

        title = QLabel(_short(getattr(entry, "title", ""), 70))
        title.setWordWrap(True)
        title.setStyleSheet(
            f"background:transparent; border:none; color:{t.text_primary};"
            f"font-size:11px; font-weight:bold;")
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        body.addWidget(title)

        note = getattr(entry, "note", "") or ""
        if note:
            body.addWidget(_muted_label(_short(note, 140), 10))

        files = list(getattr(entry, "files", []) or [])
        if files:
            if len(files) > 1:
                body.addWidget(_muted_label(
                    f"{len(files)} attachments", 9))
            path = self._file_path(files[0])
            open_btn = QPushButton("Open file")
            open_btn.setFlat(True)
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.setStyleSheet(
                f"QPushButton {{ background:transparent; color:{t.accent};"
                f"border:none; font-size:9px; padding:0; text-align:left; }}"
                f"QPushButton:hover {{ color:{t.accent_hover};"
                f"text-decoration:underline; }}")
            open_btn.clicked.connect(
                lambda _c=False, target=path: self._open_file(target))
            row = QHBoxLayout()
            row.addWidget(open_btn)
            row.addStretch(1)
            body.addLayout(row)
        return card

    def _annotation(self, entry):
        annotation = getattr(entry, "annotation", "") or ""
        if not annotation:
            return None
        label = QLabel(annotation)
        label.setWordWrap(True)
        label.setStyleSheet(
            f"background:transparent; border:none; color:{_t().text_muted};"
            f"font-size:10px;")
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return label

    def _file_path(self, rel: str) -> str:
        rel = (rel or "").strip()
        if not rel:
            return ""
        if os.path.isabs(rel):
            return rel
        return os.path.join(self._root, rel.replace("/", os.sep)) if self._root \
            else rel

    # -- rebuild ---------------------------------------------------------

    def _rebuild(self) -> None:      # noqa: D401 - overrides the IT builder
        old = self.takeWidget()
        if old is not None:
            old.deleteLater()

        t = _t()
        content = QWidget()
        content.setStyleSheet(f"background:{t.bg_window};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(0)

        entries = self._narrative_order(self._entries)
        if not entries:
            empty = QLabel("No timeline entries for this record yet.")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(
                f"color:{t.text_muted}; font-size:11px;"
                f"background:transparent; border:none; padding:32px 0;")
            layout.addWidget(empty)
            layout.addStretch(1)
            self.setWidget(content)
            return

        last = len(entries) - 1
        for index, entry in enumerate(entries):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            kind = self._entry_kind(entry)
            dot = _GST_KIND_DOT.get(kind, "text_muted")
            row.addWidget(_Gutter(getattr(t, dot), first=(index == 0),
                                  last=(index == last)))
            row.addWidget(self._make_card(entry), 1)
            layout.addLayout(row)

        layout.addStretch(1)
        self.setWidget(content)


__all__ = ["GstCaseTimeline"]
