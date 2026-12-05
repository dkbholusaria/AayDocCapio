"""Offline checks for the GSTAT fetcher's parsing helpers (F-44)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.gstat_case_status import (
    CASE_TYPE_OPTIONS,
    LOCATION_OPTIONS,
    SEARCH_TYPE_OPTIONS,
    _match_option,
    _normalise_options,
    _resolve_option,
    _resolve_portal_option,
    _row_from_result,
)


def test_option_resolution_by_label_and_value():
    assert _resolve_option(LOCATION_OPTIONS, "Delhi") == "7"
    assert _resolve_option(LOCATION_OPTIONS, "7") == "7"
    assert _resolve_option(CASE_TYPE_OPTIONS, "Appeal") == "1"
    assert _resolve_option(SEARCH_TYPE_OPTIONS, "filing no") == "1"
    assert _match_option(LOCATION_OPTIONS, "Atlantis") == ""


def test_live_portal_options_win_over_bundled_list():
    live_benches = [("Bengaluru", "bengaluru"), ("Agra", "agra")]
    # A new bench appears on the portal with a value the code has never seen.
    assert _resolve_portal_option(live_benches, "Agra", LOCATION_OPTIONS) == "agra"
    # A case saved under the old value scheme still resolves via its label.
    assert _resolve_portal_option([("Delhi", "delhi")], "7",
                                  LOCATION_OPTIONS) == "delhi"
    # An unknown bench is reported instead of being submitted.
    assert _resolve_portal_option(live_benches, "Atlantis",
                                  LOCATION_OPTIONS) == ""
    # Without a live list the bundled fallback is used unchanged.
    assert _resolve_portal_option([], "Delhi", LOCATION_OPTIONS) == "7"


def test_normalise_options_drops_malformed_rows():
    assert _normalise_options([["A", "1"], ["", ""], "x", ["B"], ["C", "2"]]) \
        == [("A", "1"), ("C", "2")]
    assert _normalise_options(None) == []


def test_fetcher_reads_the_form_before_resolving():
    import inspect

    from automation import gstat_case_status as mod

    src = inspect.getsource(mod.fetch_gstat_case_status)
    assert "_read_form_options" in src
    assert "_resolve_portal_option" in src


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
