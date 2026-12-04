"""GST Returns page tests (F-51) — offscreen, synthetic data only."""

from __future__ import annotations

import os

import pytest

from core.gst_returns.model import Provenance, ReturnRecord
from core.gst_returns.query import client_folder, preview_tables
from core.gst_returns.store import attach_file, upsert_return
from ui.gst_returns import GstReportViewer, GstReturnsPage

pytestmark = pytest.mark.gui


class _Vault:
    def __init__(self, root: str):
        self._root = root

    def get_setting(self, key, default=None):
        if key == "download_root_dir":
            return self._root
        return default


CLIENT = {
    "id": "c1",
    "name": "Sample Client",
    "pan": "AABCP1234F",
    "gst_username": "GSTLOGIN01",
    "gst_password": "testpass",
    "gstin": "00AAAAA0000A0Z0",
}


def _page(qapp, tmp_path):
    return GstReturnsPage(_Vault(str(tmp_path)), lambda: [CLIENT], lambda _m: None)


def test_client_folder_matches_app_naming(tmp_path):
    folder = client_folder(str(tmp_path), CLIENT)
    assert folder.endswith("AABCP1234F-Sample Client")


def test_page_lists_every_report_for_the_selected_client(qapp, tmp_path):
    page = _page(qapp, tmp_path)
    try:
        assert page._client_combo.count() == 1
        assert page._table.rowCount() == 11
        titles = [page._table.item(row, 0).text()
                  for row in range(page._table.rowCount())]
        assert "GSTR-1" in titles and "GSTR-3B" in titles
        assert "Electronic Cash Ledger" in titles
    finally:
        page.deleteLater()


def test_page_lists_years_newest_first(qapp, tmp_path):
    page = _page(qapp, tmp_path)
    try:
        years = [page._fy_combo.itemText(i) for i in range(page._fy_combo.count())]
        assert years[0] > years[1]
        assert "2017-18" in years
        periods = [page._period_combo.itemText(i)
                   for i in range(page._period_combo.count())]
        assert periods[0].startswith("Full year")
        assert "Apr" in periods[1]
    finally:
        page.deleteLater()


def test_selecting_a_stored_report_enables_view(qapp, tmp_path):
    client_dir = client_folder(str(tmp_path), CLIENT)
    period = "102026"
    fy = "2026-27"
    folder = os.path.join(client_dir, "GST-Returns", fy, "GSTR3B")
    os.makedirs(folder, exist_ok=True)
    json_path = os.path.join(folder, "GSTR3B_00AAAAA0000A0Z0_102026.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        handle.write('{"data": {"osup_det": {"txval": "1000", "iamt": "180"}}}')

    record = ReturnRecord(
        report_uid="gstret:test", client_key="AABCP1234F-Sample Client",
        gstin=CLIENT["gstin"], fy_key=fy, period_key=period,
        report_code="GSTR3B", status="ok", provenance=Provenance())
    attach_file(client_dir, record.files, json_path, format="json")
    upsert_return(client_dir, record)

    page = _page(qapp, tmp_path)
    try:
        index = page._fy_combo.findText(fy)
        page._fy_combo.setCurrentIndex(index)
        period_index = page._period_combo.findData(period)
        page._period_combo.setCurrentIndex(period_index)

        row = next(row for row in range(page._table.rowCount())
                   if page._table.item(row, 0).text() == "GSTR-3B")
        assert page._table.item(row, 3).text() == "Downloaded"
        page._table.setCurrentCell(row, 0)
        assert page._selected_code() == "GSTR3B"
        assert page._row_record("GSTR3B") is not None
        assert page._view_btn.isEnabled()
    finally:
        page.deleteLater()


def test_viewer_builds_tables_from_the_stored_json(qapp, tmp_path):
    client_dir = client_folder(str(tmp_path), CLIENT)
    folder = os.path.join(client_dir, "GST-Returns", "2026-27", "GSTR1")
    os.makedirs(folder, exist_ok=True)
    json_path = os.path.join(folder, "GSTR1_00AAAAA0000A0Z0_102026.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        handle.write('{"b2b": [{"ctin": "11BBBBB1111B1Z1", "inv": ['
                     '{"inum": "INV-1", "idt": "01-10-2026", "val": "118",'
                     ' "itms": [{"num": 1, "itm_det": {"txval": "100", "iamt": "18"}}]}]}]}')
    record = ReturnRecord(
        report_uid="gstret:g1", client_key="AABCP1234F-Sample Client",
        gstin=CLIENT["gstin"], fy_key="2026-27", period_key="102026",
        report_code="GSTR1", status="ok", provenance=Provenance())
    attach_file(client_dir, record.files, json_path, format="json")
    upsert_return(client_dir, record)

    tables = preview_tables(client_dir, record)
    assert any(table.name == "B2B" for table in tables)
    dialog = GstReportViewer(client_dir, record)
    try:
        assert dialog.windowTitle().startswith("GSTR-1")
    finally:
        dialog.deleteLater()


def test_period_helpers_clamp_to_today_and_fy_start():
    from datetime import date
    from ui.gst_returns import _fy_start, _period_end

    assert _fy_start("2026-27") == date(2026, 4, 1)
    assert _period_end("102026") == date(2026, 10, 31)
    # A month that has not finished returns today, never a future date.
    future = f"{date.today().month:02d}{date.today().year}"
    assert _period_end(future) <= date.today()


def test_ledger_rows_are_listed_for_the_selected_month(qapp, tmp_path):
    client_dir = client_folder(str(tmp_path), CLIENT)
    folder = os.path.join(client_dir, "GST-Returns", "2026-27", "CASH")
    os.makedirs(folder, exist_ok=True)
    json_path = os.path.join(folder, "CASH_00AAAAA0000A0Z0_20261001-20261031.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        handle.write('{"data": {"tr": [{"dt": "05/10/2026", "desc": "Payment",'
                     ' "ref_no": "R1", "tr_typ": "Cr", "igstTaxAmt": "10"}]}}')
    record = ReturnRecord(
        report_uid="gstret:cash", client_key="AABCP1234F-Sample Client",
        gstin=CLIENT["gstin"], fy_key="2026-27",
        period_key="20261001-20261031", report_code="CASH", status="ok",
        provenance=Provenance())
    attach_file(client_dir, record.files, json_path, format="json")
    upsert_return(client_dir, record)

    page = _page(qapp, tmp_path)
    try:
        page._fy_combo.setCurrentIndex(page._fy_combo.findText("2026-27"))
        page._period_combo.setCurrentIndex(page._period_combo.findData("102026"))
        row = next(row for row in range(page._table.rowCount())
                   if page._table.item(row, 0).text() == "Electronic Cash Ledger")
        assert page._table.item(row, 3).text() == "Downloaded"
        page._table.setCurrentCell(row, 0)
        assert page._row_record("CASH") is not None
    finally:
        page.deleteLater()


def test_full_year_fetches_each_ledger_once_over_the_whole_fy():
    """A full-year run must not re-request the same ledger for every month.

    Regression: the loop fetched every ledger once per month, each time from
    the FY start, so one ledger code issued twelve overlapping portal calls
    (four of them byte-identical once the future months clamped to today).
    """
    from datetime import date
    from core.gst_returns.model import iter_periods
    from ui.gst_returns import download_plan

    fy = "2026-27"
    period_keys = [item.key for item in iter_periods([fy], kind="month")]
    plan = download_plan(["CASH", "GSTR2B"], period_keys, full_year=True, fy=fy)

    cash = [task for task in plan if task["code"] == "CASH"]
    assert len(cash) == 1, f"expected one CASH request, got {len(cash)}"
    assert cash[0]["start"] == date(2026, 4, 1)
    assert cash[0]["label"] == f"FY {fy}"

    # Returns still run month by month.
    returns = [task for task in plan if task["code"] == "GSTR2B"]
    assert len(returns) == len(period_keys)


def test_a_single_month_fetches_each_ledger_once():
    from datetime import date
    from ui.gst_returns import download_plan

    plan = download_plan(["CASH"], ["102026"], full_year=False, fy="2026-27")
    assert len(plan) == 1
    assert plan[0]["start"] == date(2026, 10, 1)
    assert plan[0]["until"] == date(2026, 10, 31)


def test_selection_helpers_and_summary(qapp, tmp_path):
    page = _page(qapp, tmp_path)
    try:
        page._set_all_checked(True)
        assert len(page._selected_codes()) == page._table.rowCount()
        assert "selected" in page._summary.text()
        page._set_all_checked(False)
        assert page._selected_codes() == []

        # Filed-only leaves ledgers ticked but unticked unfiled returns.
        page._select_filed_only()
        codes = page._selected_codes()
        assert "CASH" in codes and "GSTR1" not in codes
    finally:
        page.deleteLater()


def test_finished_summary_reports_each_state(qapp, tmp_path, monkeypatch):
    page = _page(qapp, tmp_path)
    try:
        monkeypatch.setattr(page, "_refresh_table", lambda: None)
        page._on_finished([
            {"report": "GSTR-1", "period": "Oct-2026", "status": "ok"},
            {"report": "GSTR-2A", "period": "Oct-2026", "status": "pending"},
            {"report": "GSTR-3B", "period": "Oct-2026", "status": "not_filed"},
        ])
        text = page._status.text()
        assert "1 saved" in text and "1 generating" in text and "1 not filed" in text
    finally:
        page.deleteLater()
