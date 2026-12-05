"""B-134 — Income Tax notice -> order lifecycle (synthetic data only).

The portal closes a proceeding when an order is served.  The case must stay
open for the appeal decision while the order keeps its own appeal/limitation
label; only a manual close (or the absence of any order) closes it.
"""

import json
import os
import sys
from datetime import date

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.litigation.adapters import collect_all
from core.litigation.model import MODULE_IT
from core.litigation.store import LitigationStore
from ui.eproceedings_model import (
    _closed_by_order_count,
    build_cases,
    kpis,
)
from vault import VaultManager


PAN = "AABCP1234F"
ORDER_REL = "order-01/Sample_Order_us_147_01042026.pdf"


def _notice(issued_on="01-Mar-2026", description="Notice u/s 143(2)",
            section="143(2)"):
    return {
        "index": 1,
        "ref_id": "100000000001",
        "description": description,
        "section": section,
        "issued_on": issued_on,
        "response_due": "15-Mar-2026",
        "responded": False,
        "is_order": False,
        "files": [],
        "response_files": [],
    }


def _make_tree(tmp_path, *, proc_name="Assessment Proceeding u/s 147",
               order_title="Order u/s 147", notices=None,
               status="Closed", closed=True):
    folder = "01-" + proc_name.replace("/", "_").replace(" ", "_")
    base = (tmp_path / f"{PAN}-Sample Client" / "AY_2025_26"
            / "e-Proceedings" / folder)
    (base / "order-01").mkdir(parents=True)
    (base / ORDER_REL).write_bytes(b"")
    meta = {
        "proceeding": {"name": proc_name, "ay": "2025-26", "status": status},
        "closed": closed,
        "downloaded_at": "2026-11-24 10:00:00",
        "notices": [_notice()] if notices is None else notices,
        "orders": [{
            "title": order_title,
            "filename": os.path.basename(ORDER_REL),
            "files": [ORDER_REL],
        }],
        "hearings": [],
    }
    (base / "_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return tmp_path


def _doc(case, kind):
    return next(doc for doc in case.docs if doc.kind == kind)


def test_order_case_stays_open_and_order_shows_appeal_window(tmp_path):
    root = _make_tree(tmp_path)
    cases = build_cases(str(root), [], today=date(2026, 4, 15))

    assert len(cases) == 1
    case = cases[0]
    assert case.case_open is True
    assert _doc(case, "notice").status == "Closed"
    assert _doc(case, "order").status == "Appeal window"


def test_order_case_stays_open_after_appeal_window(tmp_path):
    root = _make_tree(tmp_path)
    cases = build_cases(str(root), [], today=date(2027, 6, 1))

    case = cases[0]
    assert case.case_open is True
    assert _doc(case, "notice").status == "Closed"
    assert _doc(case, "order").status == "Limitation expired"


def test_manual_close_still_closes_case_and_order(tmp_path):
    root = _make_tree(tmp_path)
    first = build_cases(str(root), [], today=date(2026, 4, 15))[0]

    cases = build_cases(str(root), [],
                        case_state={first.id: {"closed": True}},
                        today=date(2026, 4, 15))
    case = cases[0]
    assert case.case_open is False
    assert case.docs
    assert {doc.status for doc in case.docs} == {"Closed"}
    assert _doc(case, "order").status == "Closed"


def test_appeal_order_case_stays_open_with_its_label(tmp_path):
    root = _make_tree(
        tmp_path,
        proc_name="First Appeal Proceedings u/s 253",
        order_title="Appellate Order u/s 253",
        notices=[_notice(description="Notice of hearing u/s 253",
                         section="253")],
    )
    cases = build_cases(str(root), [], today=date(2026, 4, 15))

    case = cases[0]
    assert case.case_open is True
    assert _doc(case, "notice").status == "Closed"
    # An appeal-order carries the second-appeal window label in this model.
    assert _doc(case, "appeal-order").status == "2nd appeal window"


def test_adapter_keeps_order_case_open_with_order_status(tmp_path):
    root = _make_tree(tmp_path)
    vault = VaultManager(vault_path=os.path.join(str(tmp_path), "v.json"))
    store = LitigationStore(vault)
    assessees = [{"pan": PAN, "name": "Sample Client"}]

    cases, _ = collect_all(str(root), assessees, store,
                           today=date(2026, 4, 15))
    case = next(item for item in cases if item.module == MODULE_IT)
    assert case.closed is False
    assert case.status == "Appeal window"

    cases, _ = collect_all(str(root), assessees, store,
                           today=date(2027, 6, 1))
    case = next(item for item in cases if item.module == MODULE_IT)
    assert case.closed is False
    assert case.status == "Limitation expired"


def test_closed_by_order_kpi_counts_open_order_case(tmp_path):
    root = _make_tree(tmp_path)
    cases = build_cases(str(root), [], today=date(2026, 4, 15))

    case = cases[0]
    assert case.case_open is True
    assert kpis(cases, today=date(2026, 4, 15))["closed_by_order"] == 1
    assert _closed_by_order_count(case) == 1


def test_ui_closed_by_order_filter_matches_kpi(tmp_path):
    pytest.importorskip("PyQt6")
    from ui.eproceedings import EProceedingsWorkspace

    root = _make_tree(tmp_path)
    cases = build_cases(str(root), [], today=date(2026, 4, 15))
    case = cases[0]

    assert kpis(cases, today=date(2026, 4, 15))["closed_by_order"] == 1
    # The KPI card's filter must show the same open order case it counted.
    assert EProceedingsWorkspace._has_closed_by_order(case) is True
