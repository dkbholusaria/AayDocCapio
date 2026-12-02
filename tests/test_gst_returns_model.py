"""Pure model and registry tests for the GST returns/ledgers feature (F-51)."""

from __future__ import annotations

from datetime import date

import pytest

from core.gst_returns.model import (
    STATUS_NOT_FILED,
    FiscalYear,
    Period,
    file_id,
    iter_periods,
    ledger_windows,
    money,
    report_uid,
    txn_uid,
)
from core.gst_returns.registry import get_report, ledgers, returns


def test_fiscal_year_parse_and_annual_period():
    fy = FiscalYear.parse("2024-25")
    assert fy.start == date(2024, 4, 1)
    assert fy.end == date(2025, 3, 31)
    assert fy.annual_period == "032025"
    assert FiscalYear.of(date(2025, 3, 31)).key == "2024-25"
    assert FiscalYear.of(date(2025, 4, 1)).key == "2025-26"


@pytest.mark.parametrize("value", ["2024-26", "24-25", "", "2024/25", None])
def test_fiscal_year_rejects_invalid(value):
    with pytest.raises(ValueError):
        FiscalYear.parse(value)


def test_month_period_spans_correctly():
    period = Period.parse("102024")
    assert period.kind == "month"
    assert period.start == date(2024, 10, 1)
    assert period.end == date(2024, 10, 31)
    assert period.fy_key == "2024-25"
    assert period.label == "Oct-2024"


def test_march_belongs_to_previous_financial_year():
    period = Period.parse("032025")
    assert period.start == date(2025, 3, 1)
    assert period.end == date(2025, 3, 31)
    assert period.fy_key == "2024-25"


def test_quarter_and_annual_periods_are_distinct():
    quarter = Period.parse("062024", kind="quarter")
    assert quarter.start == date(2024, 4, 1)
    assert quarter.end == date(2024, 6, 30)
    assert quarter.label == "Q1 2024-25"

    annual = Period.parse("032025", kind="year")
    assert annual.start == date(2024, 4, 1)
    assert annual.end == date(2025, 3, 31)
    assert annual.is_annual
    assert annual.label == "FY 2024-25"


@pytest.mark.parametrize("key,kind", [
    ("052024", "quarter"),
    ("042025", "year"),
    ("132024", "month"),
    ("102024", "week"),
    ("1024", "month"),
])
def test_period_rejects_invalid(key, kind):
    with pytest.raises(ValueError):
        Period.parse(key, kind=kind)


def test_iter_periods_month_order_and_dedupe():
    periods = iter_periods(["2024-25", "2024-25"], kind="month")
    assert len(periods) == 12
    assert [p.key for p in periods[:2]] == ["042024", "052024"]
    assert periods[-1].key == "032025"
    assert all(p.kind == "month" for p in periods)


def test_iter_periods_quarter_and_year():
    quarters = iter_periods(["2024-25"], kind="quarter")
    assert [p.key for p in quarters] == ["062024", "092024", "122024", "032025"]
    years = iter_periods(["2023-24", "2024-25"], kind="year")
    assert [p.key for p in years] == ["032024", "032025"]


def test_ledger_windows_split_at_financial_year():
    windows = ledger_windows(date(2024, 1, 1), date(2024, 12, 31),
                             today=date(2026, 1, 1))
    assert windows == [(date(2024, 1, 1), date(2024, 3, 31)),
                       (date(2024, 4, 1), date(2024, 12, 31))]


def test_ledger_windows_clamp_and_reject_future():
    windows = ledger_windows(date(2016, 1, 1), date(2026, 1, 1),
                             today=date(2025, 6, 30))
    assert windows[0][0] == date(2017, 7, 1)
    assert windows[-1][1] == date(2025, 6, 30)
    assert ledger_windows(date(2025, 7, 1), date(2025, 6, 1)) == []


def test_money_normalises_portal_amounts():
    assert money("1,23,456.789") == "123456.79"
    assert money(None) == "0.00"
    assert money("") == "0.00"
    assert money("not-a-number") == "0.00"


def test_ids_are_stable_and_scope_sensitive():
    a = report_uid("CLIENT1", "00AAAAA0000A0Z0", "GSTR1", "102024")
    b = report_uid("CLIENT1", "00AAAAA0000A0Z0", "GSTR1", "102024")
    c = report_uid("CLIENT1", "00AAAAA0000A0Z0", "GSTR1", "112024")
    d = report_uid("CLIENT2", "00AAAAA0000A0Z0", "GSTR1", "102024")
    assert a == b
    assert a != c and a != d
    assert file_id(a, "main", "json") == f"{a}:main:json"
    assert txn_uid("00AAAAA0000A0Z0", "CASH", "2024-10-01", "REF1", 1) != \
        txn_uid("00AAAAA0000A0Z0", "CASH", "2024-10-01", "REF1", 2)


def test_registry_contains_all_returns_and_ledgers():
    assert {item.code for item in returns()} == {"GSTR1", "GSTR2A", "GSTR2B", "GSTR3B"}
    assert {item.code for item in ledgers()} == {
        "CASH", "CREDIT", "LIABILITY_I", "LIABILITY_II",
        "REVERSAL", "RCM", "NEGATIVE_LIABILITY",
    }
    assert get_report("gstr3b").requires_filing
    assert not get_report("GSTR2B").requires_filing
    assert get_report("GSTR2B").host == "gstr2b.gst.gov.in"
    with pytest.raises(KeyError):
        get_report("GSTR9")
