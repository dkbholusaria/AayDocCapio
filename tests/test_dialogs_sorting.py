"""F-47 — every table in ui/dialogs.py sorts its source records.

These tests drive the real dialogs/tabs offscreen with synthetic data only
(Sample Client, AABCP1234F, ABCD12345E, client@example.com).  They check the
contract the issue asks for: typed-ish ordering (numbers numerically, blanks
last), a selected record that stays selected/detail-bound after a sort, and
that tick-box cell widgets never drift away from the client they belong to.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QCheckBox  # noqa: E402

from ui.table_sort import sort_rows  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASC = Qt.SortOrder.AscendingOrder


# ── GenerateChallansDialog ───────────────────────────────────────────────────

class _ChallanVault:
    """Just enough vault surface for GenerateChallansDialog."""

    def __init__(self, clients=None):
        self._clients = clients if clients is not None else [
            {"name": "Sample Client", "pan": "AABCP1234F",
             "_sources": ["Income Tax"]},
        ]

    def get_all_assessees(self):
        return self._clients

    def credential_sources(self, c):
        return c.get("_sources", [])

    def get_setting(self, *_a, **_k):
        return ""


def _challan_row(pan, tax, mode="Pay at Bank Counter", bank="Cheque"):
    return {"pan": pan, "payment_mode": mode, "bank": bank,
            "drawee_bank": "Sample Bank", "tax": tax}


def _build_generate_challans(qapp):
    from ui.dialogs import GenerateChallansDialog

    dlg = GenerateChallansDialog(None, _ChallanVault(), [])
    dlg._row_data = [
        _challan_row("AABCP1234F", 12500),
        _challan_row("ABCD12345E", 999),
        _challan_row("", 0),
    ]
    dlg._refresh_table()
    return dlg


def test_generate_challans_total_sorts_numerically(qapp):
    dlg = _build_generate_challans(qapp)
    col = dlg._COL_TOTAL

    dlg._sorter.toggle(col)                       # ascending
    pans = [dlg._table.item(r, dlg._COL_PAN).text() for r in range(3)]
    # 999 before 12,500 (text order would put "12500" first), zero last.
    assert pans == ["ABCD12345E", "AABCP1234F", ""]

    dlg._sorter.toggle(col)                       # descending
    pans = [dlg._table.item(r, dlg._COL_PAN).text() for r in range(3)]
    assert pans == ["AABCP1234F", "ABCD12345E", ""]


def test_generate_challans_name_sorts_by_client_and_keeps_selection(qapp):
    dlg = _build_generate_challans(qapp)
    dlg._row_data = [
        _challan_row("AABCP1234F", 100),
        _challan_row("ABCD12345E", 200),
    ]
    dlg._refresh_table()
    dlg._table.selectRow(0)                       # AABCP1234F, "Sample Client"

    dlg._sorter.toggle(dlg._COL_NAME)
    # ABCD12345E is not an Income Tax client, so it has no name (blank) and
    # sorts last; the named row stays on top.
    assert dlg._table.item(0, dlg._COL_PAN).text() == "AABCP1234F"
    selected = {idx.row() for idx in dlg._table.selectedIndexes()}
    assert selected == {0}
    assert dlg._row_data[0]["pan"] == "AABCP1234F"


def test_generate_challans_edit_row_indexes_sorted_data(qapp):
    dlg = _build_generate_challans(qapp)
    dlg._sorter.toggle(dlg._COL_TOTAL)            # 999, 12500, 0 (zero last)
    seen = {}

    import ui.dialogs as dialogs

    class _Stub:
        DialogCode = dialogs.QDialog.DialogCode

        def __init__(self, parent, vault, row=None):
            seen["pan"] = (row or {}).get("pan")
            self.result_data = None

        def exec(self):
            return 1                               # Rejected — no overwrite

    original = dialogs.ChallanRowDetailDialog
    dialogs.ChallanRowDetailDialog = _Stub
    try:
        dlg._edit_row(0, 0)                        # rendered row 0 = ABCD12345E
    finally:
        dialogs.ChallanRowDetailDialog = original
    assert seen["pan"] == "ABCD12345E"


# ── TdsChallanRowDetailDialog._sec_table ─────────────────────────────────────

def _tds_sections():
    return [
        {"section_code": "1006", "tax": 900, "surcharge": 0, "cess": 9},
        {"section_code": "1002", "tax": 50000, "surcharge": 10, "cess": 18},
        {"section_code": "1004", "tax": 1200, "surcharge": 0, "cess": 0},
    ]


def _build_tds_detail(qapp):
    from ui.dialogs import TdsChallanRowDetailDialog

    return TdsChallanRowDetailDialog(
        None, [{"pan": "ABCD12345E", "name": "Sample Client"}],
        {"tan": "ABCD12345E", "sections": _tds_sections()})


def test_tds_section_tax_sorts_numerically(qapp):
    dlg = _build_tds_detail(qapp)
    dlg._sec_sorter.toggle(2)                      # Tax ascending
    codes = [dlg._sec_table.item(r, 0).text() for r in range(3)]
    assert codes == ["1006", "1004", "1002"]       # 900, 1200, 50000


def test_tds_section_remove_uses_original_index_not_display_row(qapp):
    dlg = _build_tds_detail(qapp)
    dlg._sec_sorter.toggle(2)                      # Tax ascending
    # Display row 0 is now section 1006 (original index 0), row 2 is 1002 (index 1)
    dlg._sec_table.selectRow(2)
    dlg._remove_section()
    codes = [s["section_code"] for s in dlg.row["sections"]]
    assert codes == ["1006", "1004"]


def test_tds_section_selection_survives_sort(qapp):
    dlg = _build_tds_detail(qapp)
    dlg._sec_table.selectRow(1)                    # original section 1002
    assert dlg._selected_section_index() == 1

    dlg._sec_sorter.toggle(2)                      # Tax ascending
    assert dlg._selected_section_index() == 1
    assert dlg._sec_table.currentRow() == 2        # 1002 is last by tax
    assert dlg._sec_table.item(2, 0).text() == "1002"


def test_tds_section_edit_targets_the_clicked_section(qapp):
    dlg = _build_tds_detail(qapp)
    dlg._sec_sorter.toggle(2)
    dlg._sec_table.selectRow(1)                    # display row 1 = section 1004
    seen = {}

    import ui.dialogs as dialogs

    class _Stub:
        DialogCode = dialogs.QDialog.DialogCode

        def __init__(self, parent, section=None):
            seen["code"] = (section or {}).get("section_code")
            self.section = section

        def exec(self):
            return 0

    original = dialogs.TdsSectionEditDialog
    dialogs.TdsSectionEditDialog = _Stub
    try:
        dlg._edit_section()
    finally:
        dialogs.TdsSectionEditDialog = original
    assert seen["code"] == "1004"


def test_tds_section_codes_retain_original_index_after_sort(qapp):
    dlg = _build_tds_detail(qapp)
    dlg._sec_sorter.toggle(0)                      # Code
    items = [dlg._sec_table.item(r, 0) for r in range(3)]
    codes = [i.text() for i in items]
    assert codes == ["1002", "1004", "1006"]
    assert [i.data(Qt.ItemDataRole.UserRole) for i in items] == [1, 2, 0]


# ── GenerateTdsChallansDialog ────────────────────────────────────────────────

def _tds_row(tan, name, tax):
    return {"tan": tan, "name": name, "payment_mode": "Pay at Bank Counter",
            "bank": "Cheque", "drawee_bank": "Sample Bank",
            "sections": [{"section_code": "1002", "tax": tax,
                          "surcharge": 0, "cess": 0}]}


class _TanVault(_ChallanVault):
    def __init__(self):
        super().__init__([
            {"name": "Sample Client", "pan": "ABCD12345E", "_sources": ["TDS"]},
        ])


def _build_generate_tds(qapp):
    from ui.dialogs import GenerateTdsChallansDialog

    dlg = GenerateTdsChallansDialog(None, _TanVault(), [])
    dlg._row_data = [
        _tds_row("ABCD12345E", "Sample Client C", 12500),
        _tds_row("ABCD12345E", "sample client", 999),
        _tds_row("ABCD12345E", "Sample Client B", 0),
    ]
    dlg._refresh()
    return dlg


def test_generate_tds_total_sorts_numerically(qapp):
    dlg = _build_generate_tds(qapp)
    dlg._sorter.toggle(3)                          # Total ascending
    names = [dlg._table.item(r, 1).text() for r in range(3)]
    assert names == ["Sample Client B", "sample client", "Sample Client C"]


def test_generate_tds_edit_row_follows_sorted_order(qapp):
    dlg = _build_generate_tds(qapp)
    dlg._sorter.toggle(3)                          # B, sample client, C
    dlg._table.selectRow(1)                        # sample client
    seen = {}

    import ui.dialogs as dialogs

    class _Stub:
        DialogCode = dialogs.QDialog.DialogCode

        def __init__(self, parent, tan_clients, row=None):
            seen["name"] = (row or {}).get("name")
            self.row = row

        def exec(self):
            return 0

    original = dialogs.TdsChallanRowDetailDialog
    dialogs.TdsChallanRowDetailDialog = _Stub
    try:
        dlg._edit_row()
    finally:
        dialogs.TdsChallanRowDetailDialog = original
    assert seen["name"] == "sample client"


# ── ReturnStatusDialog ───────────────────────────────────────────────────────

class _StatusVault(_ChallanVault):
    def __init__(self, clients=None, status=None):
        super().__init__(clients if clients is not None else [
            {"name": "Sample Client B", "pan": "AABCP1234F", "_sources": ["Income Tax"]},
            {"name": "sample client", "pan": "ABCD12345E", "_sources": ["Income Tax"]},
        ])
        self._status = status or {}

    def get_all_groups(self):
        return []

    def get_return_status(self, ay):
        return self._status.get(ay, {})

    def get_return_status_all(self):
        return {}


def _entries():
    return [{"label": "2025-26", "year": {"AY": "2025-26"}}]


@pytest.mark.gui
def test_return_status_dialog_sorts_rows_and_keeps_ticks(qapp):
    from ui.dialogs import ReturnStatusDialog

    dlg = ReturnStatusDialog(None, _StatusVault(), _entries())
    dlg._ay_combo.setCurrentIndex(1)               # 2025-26
    assert dlg._table.rowCount() == 2

    # Tick the client rendered second (pan ABCD12345E)
    chk = dlg._table.cellWidget(1, dlg._COL_CHECK)
    chk.setChecked(True)
    assert dlg._checked_keys == {("ABCD12345E", "2025-26")}

    dlg._sorter.toggle(dlg._COL_NAME)
    names = [dlg._table.item(r, dlg._COL_NAME).text() for r in range(2)]
    assert names == ["sample client", "Sample Client B"]

    # The widget at row 0 is the checked client and stays checked
    row0 = dlg._table.cellWidget(0, dlg._COL_CHECK)
    assert isinstance(row0, QCheckBox) and row0.isChecked()
    assert dlg._table.item(0, dlg._COL_PAN).text() == "ABCD12345E"

    dlg._sorter.toggle(dlg._COL_NAME)              # descending
    names = [dlg._table.item(r, dlg._COL_NAME).text() for r in range(2)]
    assert names == ["Sample Client B", "sample client"]
    assert dlg._checked_keys == {("ABCD12345E", "2025-26")}


@pytest.mark.gui
def test_return_status_dialog_last_checked_sorts_as_a_date(qapp):
    from ui.dialogs import ReturnStatusDialog

    status = {"2025-26": {
        "AABCP1234F": {"ts": "05-Dec-2026 10:30:00"},
        "ABCD12345E": {"ts": "17-Nov-2025 09:00:00"},
    }}
    dlg = ReturnStatusDialog(None, _StatusVault(status=status), _entries())
    dlg._ay_combo.setCurrentIndex(1)
    dlg._sorter.toggle(dlg._COL_LAST_CHECKED)
    pans = [dlg._table.item(r, dlg._COL_PAN).text() for r in range(2)]
    # Chronological, not the text order "05-Dec-2026" < "17-Nov-2025".
    assert pans == ["ABCD12345E", "AABCP1234F"]


@pytest.mark.gui
def test_return_status_dialog_has_no_sort_key_on_checkbox_column(qapp):
    from ui.dialogs import ReturnStatusDialog

    dlg = ReturnStatusDialog(None, _StatusVault(), _entries())
    dlg._sorter.toggle(dlg._COL_CHECK)
    assert dlg._table.horizontalHeader().isSortIndicatorShown() is False


# ── ReturnStatusTab ──────────────────────────────────────────────────────────

class _TabVault(_StatusVault):
    def credential_sources(self, c):
        return ["Income Tax"]

    def get_audit_applicable_for_year(self, ay):
        return {}


@pytest.mark.gui
def test_return_status_tab_sorts_after_filters_and_keeps_ticks(qapp):
    from ui.dialogs import ReturnStatusTab

    tab = ReturnStatusTab(_TabVault(), _entries(), lambda: "",
                          lambda *a, **k: None)
    assert tab._table.rowCount() == 2

    tab._table.cellWidget(1, tab._COL_CHECK).setChecked(True)
    assert tab._checked_keys == {("ABCD12345E", "2025-26")}

    tab._sorter.toggle(tab._COL_NAME)
    names = [tab._table.item(r, tab._COL_NAME).text() for r in range(2)]
    assert names == ["sample client", "Sample Client B"]
    row0 = tab._table.cellWidget(0, tab._COL_CHECK)
    assert row0.isChecked()
    assert tab._table.item(0, tab._COL_PAN).text() == "ABCD12345E"


@pytest.mark.gui
def test_return_status_tab_sort_survives_search_filter(qapp):
    from ui.dialogs import ReturnStatusTab

    tab = ReturnStatusTab(_TabVault(), _entries(), lambda: "",
                          lambda *a, **k: None)
    tab._sorter.toggle(tab._COL_NAME)
    tab._search.setText("sample client b")
    names = [r["name"] for r in tab._row_data]
    assert names == ["Sample Client B"]
    tab._search.clear()
    names = [r["name"] for r in tab._row_data]
    assert names == ["sample client", "Sample Client B"]


# ── MailDocsDialog (bespoke sorter, now on HeaderSorter) ─────────────────────

class _MailVault(_ChallanVault):
    def get_email_templates(self):
        return [{"name": "Default", "subject": "", "body": "", "docs": {}}]

    def get_active_template_name(self):
        return "Default"

    def get_email_settings(self):
        return {}


def _mail_clients():
    return [
        {"pan": "AABCP1234F", "name": "Sample Client C", "email": "client@example.com",
         "cc": "", "attachments": []},
        {"pan": "ABCD12345E", "name": "sample client", "email": "client@example.com",
         "cc": "", "attachments": ["/tmp/f.pdf"]},
        {"pan": "AAAAA0000A", "name": "Sample Client B", "email": "",
         "cc": "", "attachments": []},
    ]


@pytest.mark.gui
def test_mail_docs_sorts_via_shared_sorter_and_flushes_edits(qapp):
    from ui.dialogs import MailDocsDialog

    dlg = MailDocsDialog(None, _MailVault(), "2025-26")
    dlg._clients = _mail_clients()
    dlg._populate_table(checked_pans={"AABCP1234F"})

    # An edit typed into the inline Email widget must survive a sort.
    dlg._email_edits["AAAAA0000A"].setText("client@example.com")
    dlg._sorter.toggle(dlg._COL_NAME)

    names = [dlg._table.item(r, dlg._COL_NAME).text() for r in range(3)]
    assert names == ["sample client", "Sample Client B", "Sample Client C"]
    typed = [c for c in dlg._clients if c["pan"] == "AAAAA0000A"][0]
    assert typed["email"] == "client@example.com"
    assert dlg._checkboxes["AABCP1234F"].isChecked()


# ── never leave widgets to Qt's own sorting ──────────────────────────────────

def test_dialogs_never_enable_qt_sorting():
    source = open(os.path.join(ROOT, "ui", "dialogs.py"), encoding="utf-8").read()
    assert ".setSortingEnabled(True)" not in source


def test_tab_refund_and_flag_keys_order_yes_before_no_and_blanks_last():
    from ui.dialogs import ReturnStatusTab

    rows = [
        {"filed": None}, {"filed": False}, {"filed": True}, {},
    ]
    keys = {0: lambda r: ReturnStatusTab._yes_no_key(r, "filed")}
    ordered = sort_rows(rows, keys, 0, ASC)
    assert [r.get("filed") for r in ordered] == [True, False, None, None]

    refund = [{"refund_status": "pending"}, {"refund_status": "paid"},
              {"refund_status": ""}]
    keys = {0: ReturnStatusTab._refund_key}
    assert [r["refund_status"] for r in sort_rows(refund, keys, 0, ASC)] == [
        "paid", "pending", ""]
