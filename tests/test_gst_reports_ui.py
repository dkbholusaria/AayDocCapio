"""Reconciliation page tests (F-137) — offscreen, synthetic data only."""

from __future__ import annotations

import os

import pytest

from tests.gst_report_fixtures import (
    FY,
    GSTIN,
    MONTHS,
    seed_complete_year,
    write_record,
    gstr1_payload,
    gstr2b_payload,
    gstr3b_payload,
)
from core.gst_returns.query import client_folder
from ui.gst_reconciliation import GstReconciliationPage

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
    page = GstReconciliationPage(_Vault(str(tmp_path)), lambda: [CLIENT],
                                 lambda _m: None)
    page._fy_combo.setCurrentText(FY)      # fixtures are for 2025-26
    return page


def _seed(tmp_path, *, skip=()):
    client_dir = client_folder(str(tmp_path), CLIENT)
    seed_complete_year(client_dir, skip=skip)
    return client_dir


def test_page_lists_every_report_template(qapp, tmp_path):
    page = _page(qapp, tmp_path)
    try:
        codes = [page._report_combo.itemData(i)
                 for i in range(page._report_combo.count())]
        assert codes == ["THREE_WAY", "P2A_VS_P2B", "P3B_VS_P2B"]
    finally:
        page.deleteLater()


def test_clean_year_builds_and_says_coverage_is_complete(qapp, tmp_path):
    _seed(tmp_path)
    page = _page(qapp, tmp_path)
    try:
        assert page._tabs.count() >= 3
        assert "All months included" in page._coverage_badge.text()
        assert page._gap_btn.isHidden()
        assert page._export_btn.isEnabled()
        names = [page._tabs.tabText(i) for i in range(page._tabs.count())]
        assert "Summary" in names
    finally:
        page.deleteLater()


def test_missing_month_shows_a_gap_and_download_action(qapp, tmp_path):
    _seed(tmp_path, skip=("062025",))
    page = _page(qapp, tmp_path)
    try:
        assert "1 month(s) not included" in page._coverage_badge.text()
        assert "Jun-2025" in page._coverage_badge.text()
        assert page._gap_btn.isVisibleTo(page._coverage_box) or not page._gap_btn.isHidden()
        assert "Download 1 missing" in page._gap_btn.text()
    finally:
        page.deleteLater()


def test_switching_report_template_rebuilds(qapp, tmp_path):
    _seed(tmp_path)
    page = _page(qapp, tmp_path)
    try:
        index = page._report_combo.findData("P2A_VS_P2B")
        page._report_combo.setCurrentIndex(index)
        names = [page._tabs.tabText(i) for i in range(page._tabs.count())]
        assert "Difference detail" in names
        assert page._result.code == "P2A_VS_P2B"
    finally:
        page.deleteLater()


def test_export_writes_workbook_under_client_folder(qapp, tmp_path, monkeypatch):
    client_dir = _seed(tmp_path)
    opened = []
    monkeypatch.setattr(
        "ui.gst_reconciliation.QDesktopServices.openUrl",
        lambda url: opened.append(url.toString()))
    page = _page(qapp, tmp_path)
    try:
        page._export()
        folder = os.path.join(client_dir, "GST-Reports", FY)
        assert os.path.isdir(folder)
        files = [name for name in os.listdir(folder) if name.endswith(".xlsx")]
        assert files
        assert opened
    finally:
        page.deleteLater()


def test_no_client_shows_a_helpful_message(qapp, tmp_path):
    page = GstReconciliationPage(_Vault(str(tmp_path)), lambda: [],
                                  lambda _m: None)
    try:
        assert "No GST-enabled client" in page._subtitle.text()
    finally:
        page.deleteLater()


class _Signal:
    def connect(self, _fn):
        return None


class _FakeWorker:
    started = []

    def __init__(self, client, client_dir, codes, periods, **kwargs):
        self.progress = _Signal()
        self.completed = _Signal()
        self.failed = _Signal()
        _FakeWorker.started.append({
            "codes": list(codes), "periods": list(periods),
            "fy": kwargs.get("fy"), "client_dir": client_dir,
        })

    def isRunning(self):
        return False

    def start(self):
        return None

    def stop(self):
        return None

    def wait(self, *_args):
        return True

    def terminate(self):
        return None


def test_period_picker_offers_full_year_and_each_month(qapp, tmp_path):
    page = _page(qapp, tmp_path)
    try:
        labels = [page._period_combo.itemText(i)
                  for i in range(page._period_combo.count())]
        assert labels[0].startswith("Full year")
        assert len(labels) == 13
        assert "Jun-2025" in labels
    finally:
        page.deleteLater()


def test_single_month_report_has_one_row(qapp, tmp_path):
    _seed(tmp_path)
    page = _page(qapp, tmp_path)
    try:
        page._period_combo.setCurrentText("Jun-2025")
        summary = page._result.sections[0]
        month_rows = [row for row in summary.rows
                      if str(row.get("Month", "")).startswith(("Apr", "May"))]
        assert not month_rows
        assert len(page._result.coverage) == 1
    finally:
        page.deleteLater()


def test_gap_fill_requests_only_the_missing_reports(qapp, tmp_path, monkeypatch):
    client_dir = _seed(tmp_path, skip=("062025",))
    monkeypatch.setattr("ui.gst_reconciliation._DownloadWorker", _FakeWorker)
    _FakeWorker.started = []
    page = _page(qapp, tmp_path)
    try:
        page._download_missing()
        assert len(_FakeWorker.started) == 1
        request = _FakeWorker.started[0]
        assert request["periods"] == ["062025"]
        assert set(request["codes"]) == {"GSTR1", "GSTR3B", "GSTR2B"}
        assert request["fy"] == FY

        # The portal answer arrives, then the page rebuilds itself.
        write_record(client_dir, "GSTR1", "062025", gstr1_payload())
        write_record(client_dir, "GSTR3B", "062025", gstr3b_payload())
        write_record(client_dir, "GSTR2B", "062025", gstr2b_payload())
        page._on_downloaded([{"status": "ok"}])
        assert "All months included" in page._coverage_badge.text()
    finally:
        page.deleteLater()
