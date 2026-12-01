"""ui/table_sort.py — data-level column sorting for QTableWidget pages.

Qt's own ``setSortingEnabled(True)`` moves the cell items but leaves any
``setCellWidget`` widget (a checkbox, a button, an inline editor) where it
was.  That detaches a tick box from its client as soon as the rows move.

Every table in this app therefore sorts the *source records* and rebuilds the
rows, using the pieces in this module:

* :class:`HeaderSorter` owns the header interaction, the arrow indicator and
  the remembered column/order.
* :func:`sort_rows` is the pure sort, with blank values always last.
* ``text_key`` / ``date_key`` / ``number_key`` / ``rank_key`` are the typed
  keys pages compose into a ``{column: key_function}`` map.

The page calls ``sorter.sort(filtered_rows)`` inside its normal render
function, so a filter or reload automatically keeps the chosen sort.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Iterable, Mapping, Sequence

from PyQt6.QtCore import QObject, Qt, pyqtSignal

SortKey = Callable[[object], object]

_BLANK_TEXT = {"", "—", "–", "-", "n/a", "na", "none", "null"}


def _is_blank(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in _BLANK_TEXT
    return False


def text_key(value: object) -> str:
    """Case-insensitive text key; blanks return ``""`` and sort last."""
    if value is None:
        return ""
    return str(value).strip().casefold()


def number_key(value: object) -> float | None:
    """Numeric key tolerant of ``₹``, thousands commas and ``NA`` sentinels."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text.casefold() in _BLANK_TEXT:
        return None
    cleaned = "".join(ch for ch in text if ch.isdigit() or ch in ".-")
    if not cleaned or cleaned in {"-", ".", "-."}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def date_key(parser: Callable[[str], object]):
    """Build a date key from a parser that returns a ``date`` or ``None``.

    Accepts ``date`` / ``datetime`` values directly so callers can pass an
    already-parsed attribute instead of re-parsing display text.
    """
    def key(value: object):
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.casefold() in _BLANK_TEXT:
            return None
        try:
            parsed = parser(text)
        except (TypeError, ValueError):
            return None
        if isinstance(parsed, datetime):
            return parsed.date()
        return parsed
    return key


def rank_key(order: Sequence[str], *, ignore_case: bool = True) -> Callable[[object], int | None]:
    """Map labels such as Urgency to their position in ``order``.

    Unknown non-blank labels sort after every known one; blanks stay blank so
    :func:`sort_rows` keeps them last in both directions.
    """
    lookup = {}
    for index, label in enumerate(order):
        lookup[(label.casefold() if ignore_case else label)] = index

    def key(value: object):
        if _is_blank(value):
            return None
        text = str(value).strip()
        found = lookup.get(text.casefold() if ignore_case else text)
        if found is None:
            return len(order)
        return found
    return key


@dataclass
class SortState:
    column: int = -1
    order: Qt.SortOrder = Qt.SortOrder.AscendingOrder

    @property
    def descending(self) -> bool:
        return self.order == Qt.SortOrder.DescendingOrder

    @property
    def active(self) -> bool:
        return self.column >= 0


def sort_rows(
    rows: Iterable[object],
    keys: Mapping[int, SortKey],
    column: int,
    order: Qt.SortOrder = Qt.SortOrder.AscendingOrder,
) -> list:
    """Return ``rows`` sorted by the key for ``column``.

    * A column with no key is left untouched (checkbox / actions / progress).
    * Blank values always come last, in ascending and descending order.
    * Sorting is stable, so equal values keep the page's existing tie order.
    """
    ordered = list(rows)
    key_func = keys.get(column)
    if key_func is None:
        return ordered

    filled: list[tuple[object, object]] = []
    blanks: list[object] = []
    for row in ordered:
        try:
            value = key_func(row)
        except (KeyError, TypeError, ValueError, AttributeError):
            value = None
        if _is_blank(value):
            blanks.append(row)
        else:
            filled.append((value, row))

    descending = order == Qt.SortOrder.DescendingOrder
    try:
        filled.sort(key=lambda pair: pair[0], reverse=descending)
    except TypeError:
        # Mixed value types in one column: fall back to display text rather
        # than failing the whole render.
        filled.sort(key=lambda pair: text_key(pair[0]), reverse=descending)
    return [row for _value, row in filled] + blanks


def sort_table_in_place(table, column: int, order: Qt.SortOrder | None = None) -> None:
    """Sort a table's text cells by column, for tables with no fixed widgets.

    Only for tables whose rows hold no ``setCellWidget`` content, no
    checkboxes and no inline editors — Qt moves those widgets separately and
    the row contents would drift.  Pages with such cells sort their source
    records and rebuild the rows instead.

    The order is decided here (case-insensitive text, blanks last) and the
    cells are moved as a whole, so sorting never depends on Qt's locale
    collation.
    """
    ascending = order != Qt.SortOrder.DescendingOrder
    snapshot = []
    for row in range(table.rowCount()):
        snapshot.append([table.takeItem(row, col)
                         for col in range(table.columnCount())])

    def _text(items):
        item = items[column] if 0 <= column < len(items) else None
        return item.text() if item is not None else ""

    filled = [(text_key(_text(items)), index)
              for index, items in enumerate(snapshot) if not _is_blank(_text(items))]
    blanks = [index for index, items in enumerate(snapshot)
              if _is_blank(_text(items))]
    filled.sort(key=lambda pair: pair[0], reverse=not ascending)
    wanted = [index for _text_value, index in filled] + blanks

    table.setRowCount(0)
    table.setRowCount(len(wanted))
    for target, source in enumerate(wanted):
        for col, item in enumerate(snapshot[source]):
            if item is not None:
                table.setItem(target, col, item)


class HeaderSorter(QObject):
    """Wire a table's headers to a remembered data-level sort.

    ``keys`` maps column index to a key function.  Columns missing from the
    map keep their ordinary click behaviour (and no sort arrow).
    """

    changed = pyqtSignal(int, object)

    def __init__(
        self,
        table,
        keys: Mapping[int, SortKey],
        *,
        default_column: int = -1,
        default_order: Qt.SortOrder = Qt.SortOrder.AscendingOrder,
        on_change: Callable[[int, Qt.SortOrder], None] | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent if parent is not None else table)
        self._table = table
        self._keys = dict(keys)
        self.state = SortState(default_column, default_order)
        self._on_change = on_change
        self._header = table.horizontalHeader()
        self._header.setSectionsClickable(True)
        self._sync_indicator()
        self._header.sectionClicked.connect(self._on_section_clicked)

    def _sync_indicator(self) -> None:
        active = self.state.column in self._keys
        self._header.setSortIndicatorShown(active)
        if active:
            self._header.setSortIndicator(self.state.column, self.state.order)

    def _on_section_clicked(self, column: int) -> None:
        if column not in self._keys:
            return
        if column == self.state.column:
            self.state.order = (
                Qt.SortOrder.AscendingOrder
                if self.state.order == Qt.SortOrder.DescendingOrder
                else Qt.SortOrder.DescendingOrder
            )
        else:
            self.state.column = column
            self.state.order = Qt.SortOrder.AscendingOrder
        self._sync_indicator()
        self.changed.emit(self.state.column, self.state.order)
        if self._on_change is not None:
            self._on_change(self.state.column, self.state.order)

    def toggle(self, column: int) -> None:
        """Programmatic equivalent of clicking ``column`` (used by tests)."""
        self._on_section_clicked(column)

    def sort(self, rows: Iterable[object]) -> list:
        """Sort source records with the current state; safe when inactive."""
        if not self.state.active:
            return list(rows)
        return sort_rows(rows, self._keys, self.state.column, self.state.order)


def attach_item_sorting(table, columns: Iterable[int] | None = None) -> HeaderSorter:
    """Make an all-text table sortable, moving its items in place.

    For read-only dialogs whose cells hold no widgets and whose row index
    carries no meaning.  Interactive tables with tick boxes or inline editors
    must use :class:`HeaderSorter` against their source records instead.
    """
    wanted = list(columns) if columns is not None else list(range(table.columnCount()))
    keys = {column: (lambda _row: "") for column in wanted}
    return HeaderSorter(
        table, keys, on_change=lambda column, order: sort_table_in_place(
            table, column, order))
