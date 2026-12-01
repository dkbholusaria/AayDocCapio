"""GST ▸ Proceedings workspace (B-40 WS-2).

Case-centric view over the notice/order records written by
:mod:`automation.gst.notices`: clickable KPI cards, a filterable table, and a
per-case detail area with Overview / Case Timeline / Appeals & Orders /
Limitations tabs. All data and every date comes from
:mod:`ui.gst_proceedings_model`; this module is presentation only.

Manual Close/Reopen is persisted in the vault setting ``gst_case_state`` — the
same shape the Income Tax workspace uses for ``eproc_case_state`` — so a manual
decision survives every rescan:

    {"<client_key>:<index>": {"closed": bool, "updated": "DD-Mon-YYYY"}}

The table's checkboxes select whole proceeding chains for the bulk Close /
Reopen / Mark replied actions; :mod:`ui.gst_bulk_actions` owns that pure
selection logic. "Mark replied" writes the litigation store's per-document
override (``gst:<case id>``), the same key the hub already reads.
"""

from __future__ import annotations

import csv
import os
from datetime import date

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui._theme import _t
from ui.eproc_ui_kit import (
    _clear_layout,
    _countdown,
    _limitation_tint,
    _muted,
    _panel,
    _pill,
    _scroll_panel,
    _status_tint,
    limitation_note,
)
from ui.gst_bulk_actions import (
    ACTION_CLOSE,
    ACTION_LABELS,
    ACTION_REOPEN,
    ACTION_REPLIED,
    action_enabled,
    action_targets,
    expand_selection,
    selection_label,
    summary_text,
)
from ui.gst_case_timeline import GstCaseTimeline
from ui.table_sort import HeaderSorter, rank_key, text_key
from ui.gst_proceedings_model import (
    LIMITATION_NOTE,
    GstCase,
    _parse_date,
    amount_value,
    build_cases,
    filter_cases,
    group_for_case,
    kpis,
    timeline_entries,
)
from ui.helpers import _btn, _lbl
from ui.widgets import ClickableCard

_GST_CASE_STATE_KEY = "gst_case_state"
_LITIGATION_SETTINGS_KEY = "litigation"

TAB_KEYS = ("overview", "timeline", "appeals", "limitations")
TAB_LABELS = ("Overview", "Case Timeline", "Appeals & Orders", "Limitations")

# Thirteen cards in two rows of seven and six. The token is a :class:`ThemeColors`
# attribute, never a literal colour.
KPI_SPECS = (
    ("cases", "Cases", "Every downloaded GST record", "accent"),
    ("open_cases", "Open Cases", "Still running on the portal", "success"),
    ("fresh_notices", "Fresh Notices",
     "Notices with more than 15 days or no due date", "accent_mca"),
    ("due7", "Due within 7 days", "Reply due this week", "error"),
    ("due15", "Due within 15 days", "Reply due this fortnight", "warning"),
    ("overdue", "Overdue", "Reply date has passed", "error"),
    ("under_appeal", "Under Appeal",
     "Open records with an appeal order in the chain", "accent_mca"),
    ("closed_by_order", "Closed by Order", "An order closed the record", "success"),
    ("remanded", "Remanded", "Set aside, back for a fresh decision", "warning"),
    ("replied", "Replied", "A reply or response is on record", "success"),
    ("overdue_limitations", "Overdue Limits",
     "A limitation date has passed", "error"),
    ("demand", "Demand (Rs.)", "Total demand across orders", "accent_it"),
    ("files", "Attachments", "Downloaded notice, reply and order files",
     "text_muted"),
)

_KPI_TABS = {
    "fresh_notices": "timeline",
    "due7": "timeline",
    "due15": "timeline",
    "overdue": "timeline",
    "under_appeal": "appeals",
    "remanded": "timeline",
    "overdue_limitations": "limitations",
}

_STATUS_FILTERS = ("All", "Open", "Overdue", "Urgent overdue", "Replied",
                   "Remanded", "Under appeal", "Closed")

_COLUMNS = ("Issued", "Client / GSTIN", "Type", "Description",
            "Reference / Case ID", "Due", "Amount", "Status", "Chain")

# The first table column holds the bulk-selection checkbox. ``_COLUMNS`` stays
# the nine data columns, so the CSV export, the tooltips and the status colour
# (data column 7) keep their existing meaning.
_CHECK_COLUMN = 0
_TABLE_COLUMNS = ("",) + _COLUMNS

# F-47: one typed key per data column, at its table index (the checkbox column
# has no key, so it cannot be sorted). The table renders source cases in this
# order so a checkbox and the detail pane never drift from their row.
_GST_STATUS_RANK = ("Open", "Urgent overdue", "Overdue", "Replied",
                    "Remanded", "Under appeal", "Closed")
_GST_SORT_KEYS = {
    1: lambda c: _parse_date(c.display_issued),
    2: lambda c: text_key(f"{c.client_name or c.client_key} {c.gstin}"),
    3: lambda c: text_key(c.notice_type or "Notice"),
    4: lambda c: text_key(c.description),
    5: lambda c: text_key(c.case_id or c.ref_id or c.app_def_id),
    6: lambda c: _parse_date(c.display_due),
    7: lambda c: amount_value(c) or None,
    8: lambda c: rank_key(_GST_STATUS_RANK)(c.status),
    9: lambda c: len(c.chains),
}

_ATTACHMENT_GROUPS = (
    ("notice", "Notices"),
    ("reply", "Replies"),
    ("order", "Orders"),
)

_DOC_MIX = (
    ("notice", "Notices"),
    ("reply", "Replies"),
    ("order", "Orders"),
    ("rectification", "Rectification"),
    ("remand", "Remands"),
)

_KIND_DOT = {
    "notice": "accent",
    "reply": "success",
    "order": "accent_mca",
    "rectification": "warning",
    "remand": "warning",
}


def _inr(value) -> str:
    """Indian digit grouping: 1234567.5 -> "12,34,567"."""
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    negative = number < 0
    whole = str(int(abs(round(number))))
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if negative else "") + whole


def _dash(text: str) -> str:
    text = (text or "").strip()
    return text or "\u2014"


def cases_to_csv(cases) -> list[list[str]]:
    """The table exactly as shown, as rows (header first) — pure, no dialog."""
    rows = [list(_COLUMNS)]
    for case in cases or []:
        client = case.client_name or case.client_key
        if case.gstin:
            client = f"{client} · {case.gstin}"
        rows.append([
            _dash(case.display_issued),
            client,
            case.notice_type or "Notice",
            case.description or "\u2014",
            case.case_id or case.ref_id or case.app_def_id or "\u2014",
            _dash(case.display_due),
            f"\u20b9{case.amount}" if amount_value(case) else "\u2014",
            case.status,
            f"{len(case.chains)} in chain" if len(case.chains) > 1 else "",
        ])
    return rows


class GstProceedingsWorkspace(QWidget):
    """GST Notice & Order case workspace."""

    def __init__(self, vault, assessees_provider, parent=None):
        super().__init__(parent)
        self._vault = vault
        self._assessees_provider = assessees_provider
        self._cases: list[GstCase] = []
        self._case_by_id: dict[str, GstCase] = {}
        self._row_cases: dict[int, GstCase] = {}
        self._selected_id = ""
        # Checked rows: the single source of truth for the table's checkboxes
        # and for every bulk action. A checked row stands for its whole chain.
        self._selected_ids: set[str] = set()
        self._active_tab = "overview"

        self._kpi_filter = None
        self._kpi_cards: dict[str, ClickableCard] = {}
        self._kpi_values: dict[str, QLabel] = {}
        self._kpi_row1 = None
        self._kpi_row2 = None
        self._kpi_pill = None
        self._kpi_pill_label = None
        self._tab_buttons: list[QPushButton] = []
        self._stack = None
        self._timeline = None

        self._toast_label = None
        self._toast_seq = 0

        self._build_shell()
        self._render_detail()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Rescan the download root, keeping the selected case when possible."""
        root = self._vault.get_setting("download_root_dir", "") or ""
        state = self._vault.get_setting(_GST_CASE_STATE_KEY, {}) or {}
        try:
            assessees = self._assessees_provider() or []
        except Exception:
            assessees = []
        self._cases = build_cases(root, assessees, case_state=state,
                                  doc_overrides=self._doc_overrides())
        self._case_by_id = {case.id: case for case in self._cases}
        self._refresh_kpis()
        self._refresh_type_filter()
        self._render_list()

    def _doc_overrides(self) -> dict:
        """Per-case replied overrides written by this workspace or the hub."""
        try:
            from core.litigation.store import LitigationStore
            return LitigationStore(self._vault).doc_overrides()
        except Exception:
            return {}

    def kpi_snapshot(self) -> dict:
        """Model KPI counts for the currently loaded cases."""
        return kpis(self._cases)

    def goto_case(self, case_id: str) -> None:
        """Select a case, clearing filters when it is not currently visible."""
        if case_id not in self._case_by_id:
            return
        visible = {case.id for case in self._filtered()}
        if case_id not in visible:
            self._reset_filters()
            visible = {case.id for case in self._filtered()}
            if case_id not in visible:
                return
        self._selected_id = case_id
        self._select_row_for_case(case_id)

    def selected_case_id(self) -> str:
        return self._selected_id

    # -- Bulk selection (for the toolbar and for tests) -------------------

    def checked_case_ids(self) -> set[str]:
        """Row ids currently covered by the table's checkboxes."""
        return set(self._selected_ids)

    def selected_ids(self) -> set[str]:
        """The bulk selection (alias of :meth:`checked_case_ids`)."""
        return self.checked_case_ids()

    def checked_ids_text(self) -> str:
        """The visible checked row ids, space separated in table order."""
        return " ".join(case.id for case in self._filtered()
                        if case.id in self._selected_ids)

    def checked_rows_text(self) -> str:
        """A "1" / "0" per visible table row — one per checkbox."""
        return " ".join(self._checked_state(row)
                        for row in range(self._table.rowCount()))

    def selection_label_text(self) -> str:
        return self._bulk_label.text() if self._bulk_label is not None else ""

    def _checked_state(self, row: int) -> str:
        item = self._table.item(row, _CHECK_COLUMN)
        return "1" if item is not None and \
            item.checkState() == Qt.CheckState.Checked else "0"

    def badges_text(self) -> str:
        """The badge words shown for the selected case (for tests and tools)."""
        case = self._selected_case()
        if case is None:
            return ""
        return " ".join(text for text, _bg, _fg in self._badges(case))

    def repaint_theme(self, t) -> None:
        """Rebuild every colour-bearing widget after a theme switch."""
        try:
            self._rebuild_kpis()
            self._render_list()
            self._apply_static_theme(t)
            self._render_detail()
            if self._toast_label is not None:
                self._toast_label.setStyleSheet(self._toast_qss(t))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Shell
    # ------------------------------------------------------------------

    def _build_shell(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 8, 16, 8)
        outer.setSpacing(7)

        header = QHBoxLayout()
        header.addWidget(_lbl("GST Notices & Orders", 15, bold=True))
        header.addStretch(1)
        self._refresh_btn = _btn("Refresh", "secondary", height=30)
        self._refresh_btn.clicked.connect(self.refresh)
        header.addWidget(self._refresh_btn)
        self._export_btn = _btn("Export table", "outline", height=30)
        self._export_btn.setToolTip("Save the table as a CSV file")
        self._export_btn.clicked.connect(self._export_table)
        header.addWidget(self._export_btn)
        outer.addLayout(header)

        self._kpi_host = QWidget()
        self._kpi_outer = QVBoxLayout(self._kpi_host)
        self._kpi_outer.setContentsMargins(0, 0, 0, 0)
        self._kpi_outer.setSpacing(7)
        outer.addWidget(self._kpi_host)
        self._rebuild_kpis()

        self._kpi_pill = QFrame()
        pill = QHBoxLayout(self._kpi_pill)
        pill.setContentsMargins(8, 2, 4, 2)
        pill.setSpacing(4)
        self._kpi_pill_label = _lbl("", 10, bold=True, color=_t().accent)
        pill.addWidget(self._kpi_pill_label)
        pill.addStretch(1)
        self._kpi_clear_btn = QPushButton("\u2715")
        self._kpi_clear_btn.setFlat(True)
        self._kpi_clear_btn.setFixedSize(18, 18)
        self._kpi_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._kpi_clear_btn.setToolTip("Clear the KPI filter")
        self._kpi_clear_btn.clicked.connect(self._clear_kpi_filter)
        pill.addWidget(self._kpi_clear_btn)
        self._kpi_pill.setVisible(False)
        outer.addWidget(self._kpi_pill)

        filters = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText(
            "Search client, GSTIN, notice type, reference, description…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._render_list)
        filters.addWidget(self._search, 1)
        self._status_filter = QComboBox()
        self._status_filter.addItems(_STATUS_FILTERS)
        self._status_filter.currentTextChanged.connect(self._render_list)
        filters.addWidget(self._status_filter)
        self._type_filter = QComboBox()
        self._type_filter.addItem("All types", "")
        self._type_filter.currentIndexChanged.connect(self._render_list)
        filters.addWidget(self._type_filter)
        outer.addLayout(filters)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(6)

        self._table = QTableWidget(0, len(_TABLE_COLUMNS))
        self._table.setHorizontalHeaderLabels(list(_TABLE_COLUMNS))
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.itemSelectionChanged.connect(self._on_selection)
        self._table.itemChanged.connect(self._on_item_changed)
        header_view = self._table.horizontalHeader()
        header_view.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        # Data column n lives at table column n + 1 (the checkbox leads).
        for column, width in ((_CHECK_COLUMN, 34), (1, 92), (2, 128), (3, 82),
                              (5, 128), (6, 80), (7, 84), (8, 84), (9, 80)):
            self._table.setColumnWidth(column, width)
        self._sorter = HeaderSorter(
            self._table, _GST_SORT_KEYS, on_change=lambda *_: self._render_list())
        left_lay.addLayout(self._build_bulk_bar())
        left_lay.addWidget(self._table, 1)
        splitter.addWidget(left)

        self._detail = QWidget()
        self._detail_layout = QVBoxLayout(self._detail)
        self._detail_layout.setContentsMargins(12, 4, 4, 4)
        self._detail_layout.setSpacing(8)
        splitter.addWidget(self._detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        outer.addWidget(splitter, 1)

        self._toast_label = QLabel("", self)
        self._toast_label.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._toast_label.setVisible(False)
        self._toast_label.raise_()

        self._apply_static_theme(_t())

    def _apply_static_theme(self, t) -> None:
        self._kpi_pill.setStyleSheet(
            f"QFrame {{ background:{t.accent_light}; border:none;"
            f"border-radius:9px; }}")
        self._kpi_clear_btn.setStyleSheet(
            f"QPushButton {{ background:transparent; border:none;"
            f"color:{t.accent}; font-size:10px; padding:0; }}"
            f"QPushButton:hover {{ color:{t.accent_hover}; }}")
        self._table.setStyleSheet(
            f"QTableWidget {{ background:{t.bg_table};"
            f"alternate-background-color:{t.bg_table_alt};"
            f"gridline-color:{t.grid}; border:1px solid {t.border};"
            f"border-radius:8px; }}"
            f"QHeaderView::section {{ background:{t.bg_header};"
            f"color:{t.text_muted}; font-weight:bold; border:none;"
            f"border-bottom:1px solid {t.border}; padding:5px; }}"
            f"QTableWidget::item:selected {{ background:{t.row_selected_bg};"
            f"color:{t.row_selected_fg}; }}")
        self._search.setStyleSheet(
            f"QLineEdit {{ background:{t.bg_input}; color:{t.text_primary};"
            f"border:1px solid {t.border}; border-radius:6px; padding:4px 9px;"
            f"font-size:12px; }}"
            f"QLineEdit:focus {{ border-color:{t.border_focus}; }}")
        for combo in (self._status_filter, self._type_filter):
            combo.setStyleSheet(
                f"QComboBox {{ background:{t.bg_input}; color:{t.text_primary};"
                f"border:1px solid {t.border}; border-radius:6px; padding:3px 8px;"
                f"font-size:11px; }}")
        if self._toast_label is not None:
            self._toast_label.setStyleSheet(self._toast_qss(t))

    @staticmethod
    def _toast_qss(t) -> str:
        return (
            f"background:{t.bg_panel}; border:1px solid {t.border};"
            f"border-radius:8px; padding:6px 14px; color:{t.text_primary};"
            f"font-size:11px; font-weight:600;")

    def _build_bulk_bar(self) -> QHBoxLayout:
        """Select-all, the live selection label and the three bulk actions."""
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._select_all = QCheckBox("Select all")
        self._select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._select_all.setToolTip(
            "Check every row the current filters show (whole chains)")
        self._select_all.setStyleSheet(
            f"QCheckBox {{ color:{_t().text_primary}; font-size:11px; }}")
        self._select_all.clicked.connect(self._toggle_select_all)
        bar.addWidget(self._select_all)
        self._bulk_label = _muted("No cases selected", 10)
        self._bulk_label.setMinimumWidth(190)
        bar.addWidget(self._bulk_label)
        bar.addStretch(1)
        self._bulk_buttons: dict[str, QPushButton] = {}
        styles = {ACTION_CLOSE: "danger", ACTION_REOPEN: "success",
                  ACTION_REPLIED: "outline"}
        for action in (ACTION_CLOSE, ACTION_REOPEN, ACTION_REPLIED):
            btn = _btn(ACTION_LABELS[action], styles[action], height=28,
                       min_width=96)
            # Keep a disabled action readable: some themes set ``border`` and
            # ``text_muted`` to the same value, which hides ``_btn``'s own
            # disabled label.
            btn.setStyleSheet(btn.styleSheet() + (
                f"QPushButton:disabled {{ background:{_t().bg_table_alt};"
                f"color:{_t().text_muted}; }}"))
            btn.clicked.connect(
                lambda _c=False, a=action: self._apply_bulk(a))
            btn.setEnabled(False)
            bar.addWidget(btn)
            self._bulk_buttons[action] = btn
        return bar

    # ------------------------------------------------------------------
    # KPI cards
    # ------------------------------------------------------------------

    def _rebuild_kpis(self) -> None:
        _clear_layout(self._kpi_outer)
        self._kpi_cards = {}
        self._kpi_values = {}
        t = _t()
        rows = (KPI_SPECS[:7], KPI_SPECS[7:])
        for specs in rows:
            row = QHBoxLayout()
            row.setSpacing(7)
            for key, caption, hint, token in specs:
                accent = getattr(t, token)
                card = ClickableCard()
                card.setObjectName("GstKpi")
                card.setFixedHeight(52)
                card.setToolTip(hint)
                card.setSizePolicy(QSizePolicy.Policy.Expanding,
                                   QSizePolicy.Policy.Fixed)
                card.setStyleSheet(
                    f"QFrame#GstKpi {{ background:{t.bg_panel};"
                    f"border:1px solid {t.border}; border-radius:9px; }}"
                    f"QFrame#GstKpi:hover {{ border-color:{accent}; }}")
                card.clicked.connect(lambda k=key: self._on_kpi(k))
                body = QVBoxLayout(card)
                body.setContentsMargins(10, 4, 10, 4)
                body.setSpacing(0)
                caption_label = _lbl(caption, 9, color=t.text_muted)
                caption_label.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                body.addWidget(caption_label)
                number = _lbl("0", 16, bold=True, color=accent)
                number.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                body.addWidget(number)
                self._kpi_cards[key] = card
                self._kpi_values[key] = number
                row.addWidget(card, 1)
            self._kpi_outer.addLayout(row)
        self._refresh_kpis()

    def _refresh_kpis(self) -> None:
        snapshot = kpis(self._cases)
        for key, label in self._kpi_values.items():
            value = snapshot.get(key, 0)
            if key == "demand":
                label.setText(f"\u20b9{_inr(value)}")
            else:
                label.setText(str(value))

    def _on_kpi(self, key: str) -> None:
        self._kpi_filter = None if self._kpi_filter == key else key
        self._update_kpi_pill()
        self._render_list()
        self._switch_tab(_KPI_TABS.get(key, "overview"))

    def _clear_kpi_filter(self) -> None:
        self._kpi_filter = None
        self._update_kpi_pill()
        self._render_list()

    def _update_kpi_pill(self) -> None:
        capsules = {key: caption for key, caption, _hint, _tkn in KPI_SPECS}
        if self._kpi_filter:
            self._kpi_pill_label.setText(
                f"KPI: {capsules.get(self._kpi_filter, 'Filter')} \u2715")
            self._kpi_pill.setVisible(True)
        else:
            self._kpi_pill.setVisible(False)

    def _reset_filters(self) -> None:
        self._kpi_filter = None
        self._update_kpi_pill()
        self._search.clear()
        for combo in (self._status_filter, self._type_filter):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)

    def kpi_filter(self) -> str:
        return self._kpi_filter or ""

    # ------------------------------------------------------------------
    # Table
    # ------------------------------------------------------------------

    def _refresh_type_filter(self) -> None:
        if not hasattr(self, "_type_filter"):
            return
        current = self._type_filter.currentData() or ""
        kinds = sorted({case.notice_type for case in self._cases
                        if case.notice_type})
        self._type_filter.blockSignals(True)
        self._type_filter.clear()
        self._type_filter.addItem("All types", "")
        for kind in kinds:
            self._type_filter.addItem(kind, kind)
        index = self._type_filter.findData(current)
        self._type_filter.setCurrentIndex(index if index >= 0 else 0)
        self._type_filter.blockSignals(False)

    def _filtered(self) -> list[GstCase]:
        status = (self._status_filter.currentText()
                  if hasattr(self, "_status_filter") else "All")
        search = self._search.text() if hasattr(self, "_search") else ""
        kind = (self._type_filter.currentData()
                if hasattr(self, "_type_filter") else "") or ""
        return filter_cases(self._cases, search,
                            "" if status == "All" else status,
                            kind, self._kpi_filter or "")

    def _render_list(self) -> None:
        cases = self._sorter.sort(self._filtered())
        self._row_cases = {row: case for row, case in enumerate(cases)}
        # A refresh keeps the ticked rows that still exist; a filter change may
        # hide a ticked row but must not silently drop it.
        self._selected_ids &= {case.id for case in self._cases}
        self._table.blockSignals(True)
        self._table.setRowCount(0)
        for row, case in enumerate(cases):
            self._table.insertRow(row)
            box = QTableWidgetItem()
            box.setFlags(Qt.ItemFlag.ItemIsUserCheckable
                         | Qt.ItemFlag.ItemIsEnabled)
            box.setCheckState(
                Qt.CheckState.Checked if case.id in self._selected_ids
                else Qt.CheckState.Unchecked)
            box.setToolTip(
                "Tick to select this case and its whole proceeding chain")
            self._table.setItem(row, _CHECK_COLUMN, box)
            client = case.client_name or case.client_key
            if case.gstin:
                client = f"{client}\n{case.gstin}"
            values = (
                _dash(case.display_issued),
                client,
                case.notice_type or "Notice",
                case.description or "\u2014",
                case.case_id or case.ref_id or case.app_def_id or "\u2014",
                _dash(case.display_due),
                f"\u20b9{case.amount}" if amount_value(case) else "\u2014",
                case.status,
                f"{len(case.chains)} in chain" if len(case.chains) > 1 else "",
            )
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(self._cell_tooltip(case, col, str(value)))
                if col == 7:
                    item.setForeground(self._status_color(case.status))
                self._table.setItem(row, col + 1, item)
        self._table.resizeRowsToContents()
        self._table.blockSignals(False)

        if self._selected_id in {case.id for case in cases}:
            self._select_row_for_case(self._selected_id)
        elif cases:
            self._select_row_for_case(cases[0].id)
        else:
            self._selected_id = ""
            self._render_detail()
        self._update_bulk_bar()

    def _refresh_bulk_selection(self) -> None:
        """Re-sync the visible checkboxes from ``_selected_ids`` (no signals)."""
        self._table.blockSignals(True)
        for row, case in self._row_cases.items():
            item = self._table.item(row, _CHECK_COLUMN)
            if item is None:
                continue
            item.setCheckState(
                Qt.CheckState.Checked if case.id in self._selected_ids
                else Qt.CheckState.Unchecked)
        self._table.blockSignals(False)

    @staticmethod
    def _cell_tooltip(case: GstCase, col: int, value: str) -> str:
        if col == 0 and case.issued_raw and case.issued_raw != case.display_issued:
            return f"{value}\nPortal: {case.issued_raw}"
        if col == 5 and case.due_raw and case.due_raw != case.display_due:
            return f"{value}\nPortal: {case.due_raw}"
        return value.replace("\n", " · ")

    def _status_color(self, status: str) -> QColor:
        _bg, fg = _status_tint(status)
        return QColor(fg)

    def _select_row_for_case(self, case_id: str) -> None:
        for row, case in (getattr(self, "_row_cases", None) or {}).items():
            if case.id == case_id:
                self._table.blockSignals(True)
                self._table.selectRow(row)
                self._table.blockSignals(False)
                self._selected_id = case_id
                self._render_detail()
                return

    def _row_case_id(self, row: int) -> str:
        case = (getattr(self, "_row_cases", None) or {}).get(row)
        return case.id if case is not None else ""

    def _on_selection(self) -> None:
        rows = {index.row() for index in self._table.selectedIndexes()}
        if not rows:
            return
        case_id = self._row_case_id(min(rows))
        if case_id and case_id != self._selected_id:
            self._selected_id = case_id
            self._render_detail()

    # -- Bulk selection ---------------------------------------------------

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """A ticked or unticked checkbox selects/deselects its whole chain."""
        if item is None or item.column() != _CHECK_COLUMN:
            return
        case = self._row_cases.get(item.row())
        if case is None:
            return
        checked = item.checkState() == Qt.CheckState.Checked
        members = expand_selection(self._cases, {case.id}) or {case.id}
        if checked:
            self._selected_ids |= members
        else:
            self._selected_ids -= members
        self._refresh_bulk_selection()
        self._update_bulk_bar()

    def _toggle_select_all(self) -> None:
        """Check every filtered row — or clear them when all are checked."""
        visible = {case.id for case in self._filtered()}
        if visible and visible <= self._selected_ids:
            self._selected_ids -= visible
        else:
            self._selected_ids |= expand_selection(self._cases, visible)
        self._refresh_bulk_selection()
        self._update_bulk_bar()

    def _update_bulk_bar(self) -> None:
        """Recompute the button state and the label from the selection."""
        if getattr(self, "_bulk_label", None) is None:
            return
        selected = self._selected_ids
        has_selection = bool(selected)
        self._bulk_label.setText(selection_label(self._cases, selected))
        self._bulk_label.setVisible(has_selection)
        buttons = getattr(self, "_bulk_buttons", None) or {}
        for action, button in buttons.items():
            button.setEnabled(action_enabled(self._cases, selected, action))
            button.setVisible(bool(selected))
        select_all = getattr(self, "_select_all", None)
        if select_all is not None:
            visible = {case.id for case in self._filtered()}
            select_all.blockSignals(True)
            select_all.setChecked(bool(visible) and visible <= selected)
            select_all.setEnabled(bool(visible))
            select_all.blockSignals(False)

    def _apply_bulk(self, action: str) -> None:
        """Run one bulk action over the chain-expanded, eligible rows."""
        targets = action_targets(self._cases, self._selected_ids, action)
        if not targets:
            return
        done = self._apply_cases_action(action, targets)
        # A finished action must not leave its rows ticked: a ticked row reads
        # as "still to do", and Reopen would immediately be armed for the
        # cases just closed.
        self._selected_ids = set()
        self.refresh()
        self._toast(summary_text(action, done) if done else "Nothing changed")

    def _selected_case(self) -> GstCase | None:
        return self._case_by_id.get(self._selected_id)

    def _scroll_to_case(self, case_id: str) -> None:
        self.goto_case(case_id)

    # ------------------------------------------------------------------
    # Detail
    # ------------------------------------------------------------------

    def _render_detail(self) -> None:
        _clear_layout(self._detail_layout)
        self._tab_buttons = []
        self._stack = None
        self._timeline = None
        case = self._selected_case()
        if case is None:
            empty = _muted(
                "No GST notices downloaded yet.\nUse GST ▸ Download Documents "
                "to fetch notices and orders, or enable GST in the auto-fetch "
                "settings.", 12)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._detail_layout.addStretch(1)
            self._detail_layout.addWidget(empty)
            self._detail_layout.addStretch(1)
            return

        t = _t()
        header = QFrame()
        header.setObjectName("GstDetailHeader")
        header.setStyleSheet(
            f"QFrame#GstDetailHeader {{ background:{t.bg_panel};"
            f"border:1px solid {t.border}; border-radius:10px; }}")
        head = QVBoxLayout(header)
        head.setContentsMargins(14, 11, 12, 11)
        head.setSpacing(5)

        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        title = _lbl(f"{case.title} — {case.client_name}", 15, bold=True)
        title.setWordWrap(True)
        title_row.addWidget(title)
        for badge_text, bg, fg in self._badges(case):
            title_row.addWidget(_pill(badge_text, bg, fg))
        title_row.addStretch(1)
        head.addLayout(title_row)

        meta_bits = self._meta_bits(case)
        if meta_bits:
            meta = _muted("  ·  ".join(meta_bits), 10)
            meta.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            head.addWidget(meta)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addStretch(1)
        # Reviewer decision B: literal Income Tax parity, both inert.
        ai = _btn("AI Draft", "primary", height=30, min_width=76)
        ai.clicked.connect(
            lambda: self._toast("AI drafting is not available in this build"))
        actions.addWidget(ai)
        toggle = _btn("Close Case" if case.case_open else "Reopen Case",
                      "danger" if case.case_open else "success",
                      height=30, min_width=96)
        toggle.clicked.connect(
            lambda _c=False, cid=case.id, closed=case.case_open:
            self._set_case_closed(cid, closed))
        actions.addWidget(toggle)
        copy_btn = _btn("Copy Case ID", "outline", height=30, min_width=96)
        copy_btn.setEnabled(bool(case.case_id))
        copy_btn.setToolTip(case.case_id or "The portal shows no case ID for this record")
        copy_btn.clicked.connect(lambda _c=False, cid=case.case_id:
                                 self._copy_case_id(cid))
        actions.addWidget(copy_btn)
        folder_btn = _btn("Open Folder", "outline", height=30, min_width=96)
        folder_btn.clicked.connect(self._open_case_folder)
        actions.addWidget(folder_btn)
        export = _btn("Export", "outline", height=30, min_width=70)
        export.clicked.connect(
            lambda: self._toast("Export is not available in this build"))
        actions.addWidget(export)
        head.addLayout(actions)
        self._detail_layout.addWidget(header)

        tab_row = QHBoxLayout()
        tab_row.setSpacing(4)
        group = QButtonGroup(self)
        group.setExclusive(True)
        for key, label in zip(TAB_KEYS, TAB_LABELS):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ background:transparent; border:none;"
                f"border-radius:7px; padding:0 12px; font-size:11px;"
                f"font-weight:600; color:{t.text_muted}; }}"
                f"QPushButton:hover {{ background:{t.bg_table_alt};"
                f"color:{t.text_primary}; }}"
                f"QPushButton:checked {{ color:{t.accent};"
                f"background:{t.accent_light}; }}")
            btn.clicked.connect(lambda _c=False, k=key: self._switch_tab(k))
            group.addButton(btn)
            tab_row.addWidget(btn)
            self._tab_buttons.append(btn)
        tab_row.addStretch(1)
        self._detail_layout.addLayout(tab_row)

        if self._active_tab not in TAB_KEYS:
            self._active_tab = "overview"
        stack = QStackedWidget()
        stack.addWidget(self._build_overview(case))
        stack.addWidget(self._build_timeline_tab(case))
        stack.addWidget(self._build_appeals_tab(case))
        stack.addWidget(self._build_limitations_tab(case))
        self._stack = stack
        self._detail_layout.addWidget(stack, 1)
        self._switch_tab(self._active_tab)

    def _badges(self, case: GstCase) -> list[tuple[str, str, str]]:
        t = _t()
        badges: list[tuple[str, str, str]] = []
        if case.case_open:
            badges.append(("CASE OPEN", t.success_bg, t.success))
        else:
            badges.append(("CASE CLOSED", t.bg_table_alt, t.text_muted))
        if case.remanded:
            badges.append(("REMANDED", t.warning_bg, t.warning))
        if case.has_appeal_order and case.case_open:
            badges.append(("UNDER APPEAL", t.accent_light, t.accent))
        # The manual override is shown explicitly (reviewer decision A).
        if case.portal_closed and case.case_open:
            badges.append(("REOPENED BY YOU", t.accent_light, t.accent))
        elif not case.portal_closed and not case.case_open:
            badges.append(("MANUALLY CLOSED", t.bg_table_alt, t.text_muted))
        return badges

    @staticmethod
    def _meta_bits(case: GstCase) -> list[str]:
        bits = []
        for label, value in (
                ("GSTIN", case.gstin),
                ("Trade name", case.trade_name),
                ("Reference", case.reference),
                ("Case ID", case.display_case_id),
                ("Application Def ID", case.app_def_id if case.case_id else ""),
                ("Issued", case.display_issued),
                ("Due", case.display_due),
                ("Period", " to ".join(filter(None, (case.period_from,
                                                     case.period_to)))),
                ("Document ID", case.doc_id),
                ("Order ID", case.order_id),
                ("Reply ID", case.reply_id)):
            if value:
                bits.append(f"{label}: {value}")
        if amount_value(case):
            bits.append(f"Amount: \u20b9{_inr(amount_value(case))}")
        if case.raw_status and case.raw_status != case.status:
            bits.append(f"Portal status: {case.raw_status}")
        return bits

    def _switch_tab(self, key: str) -> None:
        if key not in TAB_KEYS:
            key = "overview"
        self._active_tab = key
        index = TAB_KEYS.index(key)
        if self._stack is not None:
            self._stack.setCurrentIndex(index)
        for position, button in enumerate(self._tab_buttons):
            button.blockSignals(True)
            button.setChecked(position == index)
            button.blockSignals(False)

    # -- Overview -------------------------------------------------------

    def _build_overview(self, case: GstCase) -> QWidget:
        area, layout = _scroll_panel()
        stats = QHBoxLayout()
        stats.setSpacing(6)
        appeals = len([row for row in case.chains
                       if row.has_appeal_order or row.detail_kind == "appeal-order"])
        live = len([row for row in case.limitations
                    if row.status in ("Open", "Due soon", "Overdue")])
        stats.addWidget(self._mini_stat("Docs", case.file_count,
                                        _t().text_primary), 1)
        stats.addWidget(self._mini_stat(
            "Appeals", appeals, _t().accent_mca,
            lambda: self._switch_tab("appeals"),
            "Click to see the appeal orders in the chain"), 1)
        stats.addWidget(self._mini_stat(
            "Live limits", live, _t().warning,
            lambda: self._switch_tab("limitations"),
            "Click to see every limitation date"), 1)
        layout.addLayout(stats)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        cards.addWidget(self._client_card(case), 1)
        cards.addWidget(self._doc_mix_card(case), 1)
        cards.addWidget(self._chain_card(case), 1)
        layout.addLayout(cards)

        hearings = [row for row in timeline_entries(case)
                    if row.kind in ("hearing", "adjournment")]
        if hearings:
            layout.addWidget(self._hearings_card(hearings))

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        bottom.addWidget(self._spotlight_card(case), 2)
        bottom.addWidget(self._demand_card(case), 1)
        layout.addLayout(bottom)
        layout.addStretch(1)
        return area

    def _mini_stat(self, label: str, value, color: str, on_click=None,
                   hint: str = "") -> QFrame:
        t = _t()
        if on_click is not None:
            box = ClickableCard()
            box.clicked.connect(on_click)
        else:
            box = QFrame()
        box.setObjectName("GstMiniStat")
        box.setStyleSheet(
            f"QFrame#GstMiniStat {{ background:{t.bg_table_alt};"
            f"border:none; border-radius:7px; }}"
            f"QFrame#GstMiniStat:hover {{ background:{t.accent_light}; }}")
        if hint:
            box.setToolTip(hint)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 5, 8, 5)
        lay.setSpacing(0)
        number = _lbl(str(value), 14, bold=True, color=color)
        caption = _lbl(label, 9, color=t.text_muted)
        number.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(number)
        lay.addWidget(caption)
        return box

    def _client_card(self, case: GstCase) -> QFrame:
        t = _t()
        frame, body = _panel("GstPanel")
        body.addWidget(_lbl("Client", 11, bold=True))
        body.addWidget(_lbl(case.client_name or case.client_key, 12, bold=True))
        for label, value in (("GSTIN", case.gstin),
                             ("Trade name", case.trade_name),
                             ("Records in chain", str(len(case.chains)))):
            if value:
                body.addWidget(_muted(f"{label}: {value}", 10))
        body.addStretch(1)
        return frame

    @staticmethod
    def _document_mix(case: GstCase) -> dict:
        counts = {kind: 0 for kind, _label in _DOC_MIX}
        for detail in case.details or []:
            bucket = str((detail or {}).get("bucket") or "").lower()
            if bucket in counts:
                counts[bucket] += 1
        if not any(counts.values()):
            counts["notice"] = 1
        return counts

    def _doc_mix_card(self, case: GstCase) -> QFrame:
        t = _t()
        frame, body = _panel("GstPanel")
        body.addWidget(_lbl("Document mix", 11, bold=True))
        for kind, label in _DOC_MIX:
            row = QHBoxLayout()
            row.setSpacing(6)
            dot = QLabel()
            dot.setFixedSize(8, 8)
            dot.setStyleSheet(
                f"background:{getattr(t, _KIND_DOT.get(kind, 'text_muted'))};"
                f"border:none; border-radius:4px;")
            row.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(_lbl(label, 10, color=t.text_primary))
            row.addStretch(1)
            row.addWidget(_lbl(str(self._document_mix(case).get(kind, 0)), 10,
                               bold=True))
            body.addLayout(row)
        body.addStretch(1)
        return frame

    def _chain_card(self, case: GstCase) -> QFrame:
        t = _t()
        frame, body = _panel("GstPanel")
        body.addWidget(_lbl("Linked chain", 11, bold=True))
        group = group_for_case(self._cases, case)
        rows = group["cases"] if group else list(case.chains or [case])
        for other in rows:
            link = QPushButton(
                f"{_dash(other.display_issued)} · {other.notice_type or 'Record'}"
                f" · {other.status}")
            link.setFlat(True)
            link.setCursor(Qt.CursorShape.PointingHandCursor)
            link.setStyleSheet(
                f"QPushButton {{ background:transparent; border:none;"
                f"color:{t.accent}; font-size:10px; padding:0;"
                f"text-align:left; }}"
                f"QPushButton:hover {{ color:{t.accent_hover}; }}")
            link.setToolTip(f"Open {other.title}")
            link.clicked.connect(lambda _c=False, cid=other.id:
                                 self._scroll_to_case(cid))
            body.addWidget(link)
        if len(rows) <= 1:
            body.addWidget(_muted("No earlier or later records in this chain.", 9))
        related = [other for other in self._cases
                   if other.client_key == case.client_key
                   and other.chain_key != case.chain_key]
        if related:
            body.addSpacing(4)
            body.addWidget(_lbl("Related proceedings", 9, bold=True,
                                color=t.text_muted))
            for other in related[:6]:
                link = QPushButton(f"{other.title} · {_dash(other.display_issued)}")
                link.setFlat(True)
                link.setCursor(Qt.CursorShape.PointingHandCursor)
                link.setStyleSheet(
                    f"QPushButton {{ background:transparent; border:none;"
                    f"color:{t.accent}; font-size:9px; padding:0;"
                    f"text-align:left; }}")
                link.clicked.connect(lambda _c=False, cid=other.id:
                                     self._scroll_to_case(cid))
                body.addWidget(link)
        body.addStretch(1)
        return frame

    def _hearings_card(self, rows) -> QFrame:
        t = _t()
        frame, body = _panel("GstPanel")
        body.addWidget(_lbl("Hearings", 11, bold=True))
        for row in rows[:8]:
            line = QHBoxLayout()
            line.setSpacing(6)
            dot = QLabel()
            dot.setFixedSize(6, 6)
            colour = t.warning if row.kind == "hearing" else t.text_muted
            dot.setStyleSheet(
                f"background:{colour}; border:none; border-radius:3px;")
            line.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(_lbl(f"{_dash(row.date_text)} · {row.title}", 10,
                                color=t.text_primary), 1)
            if row.note:
                line.addWidget(_lbl(row.note, 9, color=t.text_muted))
            body.addLayout(line)
        body.addStretch(1)
        return frame

    def _spotlight_card(self, case: GstCase) -> ClickableCard:
        t = _t()
        card = ClickableCard()
        card.setObjectName("GstSpotlight")
        card.setStyleSheet(
            f"QFrame#GstSpotlight {{ background:{t.accent_light};"
            f"border:none; border-radius:10px; }}"
            f"QFrame#GstSpotlight:hover {{ border:1px solid {t.accent}; }}")
        card.clicked.connect(lambda: self._switch_tab("limitations"))
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(3)
        lay.addWidget(_lbl("NEXT LIMITATION", 9, bold=True, color=t.accent))
        rows = [row for row in case.limitations if row.status != "Satisfied"
                and row.due_date]
        rows.sort(key=lambda row: _parse_date(row.due_date) or date.max)
        if not rows:
            lay.addWidget(_lbl("No live limitation dates for this record.", 12,
                               bold=True, color=t.text_primary))
            lay.addWidget(limitation_note("Computed guidance, not legal advice."))
            return card
        nearest = rows[0]
        lay.addWidget(_lbl(f"{nearest.title} ({nearest.provision})", 12,
                           bold=True, color=t.text_primary))
        detail = f"Due {nearest.due_date}"
        parsed = _parse_date(nearest.due_date)
        if parsed is not None:
            days = (parsed - date.today()).days
            if days < 0:
                detail += f" · {abs(days)} days past"
            else:
                detail += f" · {days} days left"
        lay.addWidget(_lbl(detail, 10, color=t.text_primary))
        if nearest.basis:
            lay.addWidget(_muted(nearest.basis, 9))
        lay.addWidget(limitation_note("Computed guidance, not legal advice."))
        return card

    def _demand_card(self, case: GstCase) -> QFrame:
        frame, body = _panel("GstPanel")
        body.addWidget(_lbl("Demand", 11, bold=True))
        total = amount_value(case)
        body.addWidget(_lbl(f"\u20b9{_inr(total)}" if total else "\u2014", 16,
                            bold=True))
        breakdown = {}
        for detail in case.details or []:
            raw = (detail or {}).get("demand_breakdown")
            if isinstance(raw, dict):
                for key, value in raw.items():
                    try:
                        breakdown[key] = float(str(value).replace(",", ""))
                    except (TypeError, ValueError):
                        continue
        if breakdown:
            for key, value in breakdown.items():
                row = QHBoxLayout()
                row.addWidget(_lbl(str(key).upper(), 10))
                row.addStretch(1)
                row.addWidget(_lbl(f"\u20b9{_inr(value)}", 10, bold=True))
                body.addLayout(row)
        elif total:
            body.addWidget(_muted(
                "The portal gave one amount for this record, without a "
                "CGST / SGST / IGST split.", 9))
        else:
            body.addWidget(_muted("Amount not shown by the portal.", 9))
        body.addStretch(1)
        return frame

    # -- Tabs -----------------------------------------------------------

    def _build_timeline_tab(self, case: GstCase) -> QWidget:
        t = _t()
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)
        add_row = QHBoxLayout()
        self._note_edit = QLineEdit()
        self._note_edit.setPlaceholderText(
            "Add a dated note (DD-Mon-YYYY — note text)")
        add_row.addWidget(self._note_edit, 1)
        add_btn = _btn("Add", "outline", height=28, min_width=60)
        add_btn.clicked.connect(lambda _c=False, c=case: self._add_note(c))
        add_row.addWidget(add_btn)
        lay.addLayout(add_row)
        timeline = GstCaseTimeline()
        timeline.set_entries(timeline_entries(case, self._manual_entries(case)),
                             case.root)
        timeline.entryActivated.connect(
            lambda _key, c=case: self._open_first_attachment(c))
        self._timeline = timeline
        lay.addWidget(timeline, 1)
        lay.addWidget(_muted(
            "Portal documents appear in date order; notes you add here are "
            "saved with the case and survive a refresh.", 9))
        return page

    def _build_appeals_tab(self, case: GstCase) -> QWidget:
        t = _t()
        area, layout = _scroll_panel()
        rows = [row for row in case.chains
                if row.is_order or row.detail_kind in ("order", "appeal-order",
                                                       "remand")]
        if not rows:
            empty = _muted(
                "No orders or appeal documents for this record yet.", 11)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addSpacing(24)
            layout.addWidget(empty)
            layout.addWidget(_muted(
                "Appeal orders appear here once the portal shows them in the "
                "case folder.", 9))
            layout.addStretch(1)
            return area
        for row in rows:
            frame, body = _panel("GstPanel")
            line = QHBoxLayout()
            line.setSpacing(8)
            kind_label = ("Appeal order" if row.detail_kind == "appeal-order"
                          else "Remand" if row.detail_kind == "remand"
                          else "Order")
            line.addWidget(_lbl(kind_label, 11, bold=True))
            line.addWidget(_pill(row.status, *_status_tint(row.status)))
            line.addStretch(1)
            line.addWidget(_lbl(_dash(row.display_issued), 10,
                                color=t.text_muted))
            body.addLayout(line)
            if row.description:
                body.addWidget(_muted(row.description, 10))
            facts = [f"{label}: {value}" for label, value in (
                ("Reference", row.reference),
                ("Case ID", row.display_case_id),
                ("Amount", f"\u20b9{row.amount}" if amount_value(row) else ""))
                if value]
            if facts:
                body.addWidget(_muted("  ·  ".join(facts), 9))
            layout.addWidget(frame)
        layout.addWidget(_muted(
            "Appeal dates are linked to the Litigation hub's case history.", 9))
        layout.addWidget(limitation_note())
        layout.addStretch(1)
        return area

    def _build_limitations_tab(self, case: GstCase) -> QWidget:
        t = _t()
        area, layout = _scroll_panel()
        intro, intro_body = _panel("GstPanel")
        intro_body.addWidget(_lbl("Limitation dates", 11, bold=True))
        intro_body.addWidget(_muted(LIMITATION_NOTE, 10))
        layout.addWidget(intro)
        rows = list(case.limitations or [])
        rows.sort(key=lambda row: _parse_date(row.due_date) or date.max)
        if not rows:
            layout.addWidget(_muted(
                "No dates could be computed for this record — the portal did "
                "not give the tax period or an order date.", 10))
            layout.addStretch(1)
            return area
        for row in rows:
            layout.addWidget(self._limitation_row(case, row))
        layout.addWidget(_muted(
            "Computed guidance for planning only. Always check the notice and "
            "the Act — this screen is not legal advice.", 9))
        layout.addStretch(1)
        return area

    def _limitation_row(self, case: GstCase, row) -> QFrame:
        t = _t()
        bg, fg = _limitation_tint(row.status)
        frame = QFrame()
        frame.setObjectName("GstLimitRow")
        frame.setStyleSheet(
            f"QFrame#GstLimitRow {{ background:{t.bg_panel};"
            f"border:1px solid {t.border}; border-radius:8px; }}")
        line = QHBoxLayout(frame)
        line.setContentsMargins(10, 8, 10, 8)
        line.setSpacing(9)
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.addWidget(_lbl(f"{row.title} · {row.provision}", 10, bold=True))
        text_col.addWidget(_lbl(
            f"Due {row.due_date}" if row.due_date else "Date not computed", 9,
            color=t.text_muted))
        if row.basis:
            basis = _muted(row.basis, 9)
            if row.status == "Info":
                basis.setToolTip(
                    "The portal did not give enough detail, so this date is "
                    "not computed.")
            text_col.addWidget(basis)
        line.addLayout(text_col, 1)
        line.addWidget(_pill(row.status, bg, fg))
        return frame

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _persist_closed(self, closed_by_id: dict) -> int:
        """Write many close/reopen decisions: one vault write, one store write.

        Returns the number of cases the *store* actually changed, so a caller
        can never report more than was written.
        """
        if not closed_by_id:
            return 0
        state = self._vault.get_setting(_GST_CASE_STATE_KEY, {}) or {}
        state = dict(state) if isinstance(state, dict) else {}
        stamp = date.today().strftime("%d-%b-%Y")
        for case_id, closed in closed_by_id.items():
            entry = state.get(case_id)
            entry = dict(entry) if isinstance(entry, dict) else {}
            entry["closed"] = bool(closed)
            entry["updated"] = stamp
            case = self._case_by_id.get(case_id)
            if case is not None:
                entry["ref_id"] = case.ref_id or entry.get("ref_id", "")
            state[case_id] = entry
        self._vault.update_setting(_GST_CASE_STATE_KEY, state)
        try:
            from core.litigation.store import LitigationStore
            return int(LitigationStore(self._vault).set_cases_closed(
                {f"gst:{case_id}": bool(closed)
                 for case_id, closed in closed_by_id.items()}) or 0)
        except Exception:
            # The vault entry above is the workspace's own truth; if the hub
            # store is unavailable, still report the rows just written.
            return len(closed_by_id)

    def _persist_replied(self, case_ids) -> int:
        """Mark many notices replied in the store the hub already reads."""
        ids = [case_id for case_id in case_ids or [] if case_id]
        if not ids:
            return 0
        try:
            from core.litigation.store import LitigationStore
            return int(LitigationStore(self._vault).set_docs_replied(
                {f"gst:{case_id}": True for case_id in ids}) or 0)
        except Exception:
            return 0

    def _apply_cases_action(self, action: str, case_ids) -> int:
        """Persist one action over many cases; returns how many changed."""
        ids = [case_id for case_id in case_ids or [] if case_id]
        if not ids:
            return 0
        if action == ACTION_REPLIED:
            return self._persist_replied(ids)
        closed = action == ACTION_CLOSE
        return self._persist_closed({case_id: closed for case_id in ids})

    def _set_case_closed(self, case_id: str, closed: bool) -> None:
        """Persist a manual close/reopen, then mirror it into the hub store."""
        self._apply_cases_action(
            ACTION_CLOSE if closed else ACTION_REOPEN, [case_id])
        self.refresh()
        self._toast("Case closed" if closed else "Case reopened")

    def _copy_case_id(self, case_id: str) -> None:
        if not case_id:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(case_id)
        self._toast("Case ID copied")

    def _open_case_folder(self) -> None:
        case = self._selected_case()
        if case and case.root and os.path.isdir(case.root):
            QDesktopServices.openUrl(QUrl.fromLocalFile(case.root))

    def _open_first_attachment(self, case: GstCase) -> None:
        for doc in case.docs or []:
            for rel in doc.files or []:
                path = os.path.join(case.root, rel)
                if os.path.exists(path):
                    QDesktopServices.openUrl(QUrl.fromLocalFile(path))
                    return

    def _manual_entries(self, case: GstCase) -> list:
        try:
            from core.litigation.store import LitigationStore
            return LitigationStore(self._vault).history(f"gst:{case.id}")
        except Exception:
            return []

    def _add_note(self, case: GstCase) -> None:
        text = (self._note_edit.text() if hasattr(self, "_note_edit") else "")
        text = (text or "").strip()
        if not text:
            return
        date_text, _, note = text.partition("\u2014")
        date_text = date_text.strip()
        parsed = _parse_date(date_text)
        if parsed is None:
            date_text = date.today().strftime("%d-%b-%Y")
            note = text
        try:
            from core.litigation.store import LitigationStore
            LitigationStore(self._vault).add_history(
                f"gst:{case.id}", "note", note.strip(), ts=date_text)
        except Exception:
            pass
        self._note_edit.clear()
        self._render_detail()
        self._switch_tab("timeline")
        self._toast("Note added")

    def _export_table(self) -> None:
        rows = cases_to_csv(self._filtered())
        path, _selected = QFileDialog.getSaveFileName(
            self, "Export GST table", "gst_notices.csv", "CSV files (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                csv.writer(handle).writerows(rows)
            self._toast("Table exported")
        except OSError as exc:
            self._toast(f"Could not save the file: {exc}")

    # ------------------------------------------------------------------
    # Toast
    # ------------------------------------------------------------------

    def _toast(self, text: str, duration: int = 2500) -> None:
        if self._toast_label is None:
            return
        self._toast_seq += 1
        seq = self._toast_seq
        self._toast_label.setText(text)
        self._toast_label.adjustSize()
        self._position_toast()
        self._toast_label.raise_()
        self._toast_label.setVisible(True)
        QTimer.singleShot(duration, lambda: self._hide_toast(seq))

    def _hide_toast(self, seq: int) -> None:
        if seq == self._toast_seq and self._toast_label is not None:
            self._toast_label.setVisible(False)

    def _position_toast(self) -> None:
        if self._toast_label is None or not self._toast_label.isVisible():
            return
        label = self._toast_label
        width = min(label.width(), max(0, self.width() - 40))
        label.move(max(0, (self.width() - width) // 2),
                   max(0, self.height() - label.height() - 18))

    def resizeEvent(self, event):  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self._position_toast()


__all__ = ["GstProceedingsWorkspace", "cases_to_csv", "KPI_SPECS", "TAB_KEYS",
           "_inr"]
