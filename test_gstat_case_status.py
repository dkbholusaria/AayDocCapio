"""Offline checks for the GSTAT fetcher's parsing helpers (F-44)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.gstat_case_status import (
    CASE_TYPE_OPTIONS,
    LOCATION_OPTIONS,
    SEARCH_TYPE_OPTIONS,
    _resolve_option,
    _row_from_result,
)


def test_option_resolution_by_label_and_value():
    assert _resolve_option(LOCATION_OPTIONS, "Delhi") == "7"
    assert _resolve_option(LOCATION_OPTIONS, "7") == "7"
    assert _resolve_option(CASE_TYPE_OPTIONS, "Appeal") == "1"
    assert _resolve_option(SEARCH_TYPE_OPTIONS, "filing no") == "1"


def test_row_parsing_from_synthetic_result():
    item = {
        "filingNo": "2026000000000000",
        "caseNo": "APL/00/XXX/2000",
        "caseTitle": "Sample Title",
        "partyDetail": {
            "appellant": ["Sample Appellant"],
            "respodents": ["Sample Respondent"],
        },
        "caseDetail": {"status": "Pending"},
        "nextHearingDetails": {
            "hearingDate": "14-Dec-2026",
            "court": "Court I",
            "stageOfCase": "For Hearing",
        },
    }
    row = _row_from_result(item)
    assert row["name"] == "Sample Appellant vs Sample Respondent"
    assert row["next_hearing"] == "14-Dec-2026"
    assert row["court"] == "Court I"
    assert row["status"] == "Pending"
    assert row["filing_no"] == "2026000000000000"
