"""Offline checks for the CESTAT fetcher's parsing helpers (F-59 SP2).

Every fixture below is synthetic: invented parties, invented numbers, invented
dates. No network and no browser are touched.
"""

import asyncio
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.cestat_case_status import (
    BENCH_OPTIONS,
    CASE_TYPE_OPTIONS,
    SEARCH_OPTIONS,
    _classify,
    _match_option,
    _norm_case_no,
    _parse_detail_html,
    _parse_search_rows,
    fetch_cestat_case_status,
    parse_dmy,
    parse_proceedings,
)

DETAIL_HTML = """
<html><body><section class="container">
  <div id="testdiv" style="visibility: visible"></div>
  <table width="100%" border="0" cellpadding="0" cellspacing="2" align="center">
    <tr><th colspan=5 align="center"><b><font size="-1">CASE STATUS</font></b></th></tr>
    <tr><td width="30%"><font size="-1"><b>Diary no/Year</font></td>
        <td width="70%"><font size="-1">12345/2021</font></td></tr>
    <tr><td width="30%"><font size="-1"><b>Case Type/Case No/Year</font></td>
        <td width="70%"><font size="-1">SERVICE TAX/0004321/2021&nbsp;</font></td></tr>
    <tr><td width="30%"><font size="-1"><b>Date of Filing</font>.</td>
        <td width="70%"><font size="-1">03/02/2022</font></td></tr>
    <tr><td width="30%"><font size="-1"><b>Case Status.</font></td>
        <td width="70%"><font size="-1">Pending</font></td></tr>
    <tr><td width="30%"><font size="-1"><b>Impugn Type</font></td>
        <td width="70%"><font size="-1">OIA</font></td></tr>
    <tr><td width="30%"><font size="-1"><b>Impugn Number</font>.</td>
        <td width="70%"><font size="-1">SAMPLE-APP-01-2021-22</font></td></tr>
    <tr><td width="30%"><font size="-1"><b>Impugn Date</font></td>
        <td width="70%"><font size="-1">15/06/2022</font></td></tr>
  </table>
  <table width="100%" border="0" cellpadding="0" cellspacing="2" align="center">
    <tr><th colspan="5" align="center"><font size="-1"><b>CASE CURRENT STAGE</b></font></th></tr>
    <tr><td width="25%" style="color:red"><font size="-1"><b>Next Hearing Date</font></td>
        <td width="75%" style="color:red"><font size="-1"></font> </td></tr>
    <tr><td width="25%" style="color:red"><font size="-1"><b>Bench type</font></td>
        <td width="75%" style="color:red"><font size="-1">DIVISION BENCH</font> </td></tr>
    <tr><td width="25%" style="color:red"><font size="-1"><b>Bench</font></td>
        <td width="75%" style="color:red"><font size="-1">&nbsp;</font> </td></tr>
  </table>
  <table width="100%" border="1" cellpadding="2" cellspacing="1" class="tbl" align="center">
    <tr><td colspan="2" align="center"><font size="-1"><b>PETITIONER AND PETITIONER ADVOCATES</b></font></td></tr>
    <tr><td width="25%" valign="top"><font size="2"><b>Petitioner Name</b></font></td>
        <td align="left" width="75%" valign="top"><font size="2">
            Sample Pvt Ltd</font></td></tr>
    <tr><td width="25%" valign="top"><font size="2"><b>Petitioner Address</b></font></td>
        <td align="left" width="75%" valign="top">
            Plot 1, Sample Street,<br>Sample City&nbsp;201301</td></tr>
    <tr><td width="25%"><font size="2"><b>Petitioner Advocate</font></td>
        <td align="left" width="75%"><font size="2">
            Sample Advocate</font></td></tr>
  </table>
  <table width="100%" border="1" cellpadding="2" cellspacing="1" class="tbl" align="center">
    <tr><td colspan="2" align="center"><font size="-1"><b>RESPONDENTS AND RESPONDENTS ADVOCATES</b></font></td></tr>
    <tr><td width="25%" valign="top"><font size="2"><b>Respondent Name</font></td>
        <td align="left" width="75%" valign="top"><font size="2">
            Sample Commissioner</font></td></tr>
    <tr><td width="25%" valign="top"><font size="2"><b>Respondent Address</font></td>
        <td align="left" width="75%" valign="top">
            Sample Road,<br>Sample Town</td></tr>
    <tr><td width="25%"><font size="2"><b>Respondent Advocate</font></td>
        <td align="left" width="75%"><font size="2"></font></td></tr>
  </table>
  <table width="100%" border="0" cellpadding="1" cellspacing="2" class="" align="center">
    <tr><th colspan="5" align="center"><font size="-1"><b>CASE PROCEEDING DETAILS</b></font></th></tr>
    <tr><td><font size="-1"><b>Bench Name/No.</b></font></td>
        <td><font size="-1"><b>Hearing Date</font></td>
        <td><font size="-1"><b>Action on that day</font></td>
        <td><font size="-1"><b>Next Hearing date</font></td>
        <td><font size="-1"><b>Purpose</font></td></tr>
    <tr><td><font size="-1">Sample Bench SM1</font></td>
        <td><font size="-1">15/06/2022</font></td>
        <td><font size="-1">Adj</font></td>
        <td><font size="-1">10/01/2023</font></td>
        <td><font size="-1"></font></td></tr>
    <tr>
    <tr><td><font size="-1">Sample Bench SM1</font></td>
        <td><font size="-1">10/01/2023</font></td>
        <td><font size="-1">Listed</font></td>
        <td><font size="-1">25/01/2023</font></td>
        <td><font size="-1">For arguments</font></td></tr>
    <tr>
  </table>
  <table width="100%" border="0" cellpadding="1" cellspacing="2" class="" align="center">
    <tr><th colspan="7" align="center"><font size="2"><b>APPLICATION DETAILS</b></font></th></tr>
    <tr><td><font size="2"><b>Application Diary No</font></td>
        <td><font size="2"><b>Application No</font></td></tr>
  </table>
</section></body></html>
"""

SEARCH_HTML = """
<html><body>
<div id="example_wrapper" class="dt-container dt-bootstrap5 dt-empty-footer">
<table id="example" class="table table-striped dataTable" style="width: 100%;">
  <thead>
    <tr><th data-dt-column="0"><div class="dt-column-header">
            <span class="dt-column-title">Applicant Name</span></div></th>
        <th data-dt-column="1"><div class="dt-column-header">
            <span class="dt-column-title">Respondent Name</span></div></th>
        <th data-dt-column="2"><div class="dt-column-header">
            <span class="dt-column-title">Diary No</span></div></th>
        <th data-dt-column="3"><div class="dt-column-header">
            <span class="dt-column-title">Case No</span></div></th>
        <th data-dt-column="4"><div class="dt-column-header">
            <span class="dt-column-title">Action</span></div></th></tr>
  </thead>
  <tbody>
    <tr><td>Sample Pvt Ltd</td><td>Sample Commissioner</td><td>123452021</td>
        <td>SERVICE TAX/0004321/2021</td>
        <td><a href="/casedetailreport/0000000000000000/samplebench" target="_blank">
            <i class="fa fa-eye"></i></a></td></tr>
  </tbody>
</table>
</div>
</body></html>
"""


def test_detail_page_parses_every_field():
    row = _parse_detail_html(DETAIL_HTML)
    assert row["name"] == "Sample Pvt Ltd"
    assert row["petitioner"] == "Sample Pvt Ltd"
    assert row["respondent"] == "Sample Commissioner"
    assert row["petitioner_advocate"] == "Sample Advocate"
    assert row["respondent_advocate"] == ""
    assert row["diary_no"] == "12345"
    assert row["case_no"] == "SERVICE TAX/0004321/2021"
    assert row["case_year"] == "2021"
    assert row["case_type_label"] == "SERVICE TAX"
    assert row["case_status"] == "Pending"
    assert row["bench_type"] == "DIVISION BENCH"
    # The stage block's Bench is blank; the latest sitting's bench stands in.
    assert row["bench"] == "Sample Bench SM1"
    assert row["court"] == ""
    assert row["filed_on"] == "2022-02-03"
    assert row["impugned_type"] == "OIA"
    assert row["impugned_no"] == "SAMPLE-APP-01-2021-22"
    assert row["impugned_date"] == "2022-06-15"
    assert row["next_hearing"] == ""
    assert row["details_url"] == ""
    assert set(row) == {
        "name", "respondent", "petitioner", "petitioner_advocate",
        "respondent_advocate", "diary_no", "case_no", "case_year",
        "case_type_label", "case_status", "bench_type", "bench", "court", "filed_on",
        "impugned_type", "impugned_no", "impugned_date", "next_hearing",
        "proceedings", "details_url",
    }


def test_proceedings_are_sorted_and_blank_cells_tolerated():
    row = _parse_detail_html(DETAIL_HTML)
    dates = [p["hearing_date"] for p in row["proceedings"]]
    assert dates == ["2022-06-15", "2023-01-10"]
    first, second = row["proceedings"]
    assert first["bench"] == "Sample Bench SM1"
    assert first["action"] == "Adj"
    assert first["next_date"] == "2023-01-10"
    assert first["purpose"] == ""
    assert second["action"] == "Listed"
    assert second["next_date"] == "2023-01-25"
    assert second["purpose"] == "For arguments"
    assert set(second) == {"bench", "hearing_date", "action", "next_date", "purpose"}


def test_parse_proceedings_is_unordered_input_tolerant():
    rows = parse_proceedings("""
        <table><tr><td><b>Bench Name/No.</b></td><td><b>Hearing Date</b></td>
        <td><b>Action on that day</b></td><td><b>Next Hearing date</b></td>
        <td><b>Purpose</b></td></tr>
        <tr><td>B2</td><td>03/01/2022</td><td>Listed</td></tr>
        <tr><td>B1</td><td>20/12/2021</td><td>Adj</td><td>03/01/2022</td><td>Short</td></tr>
        </table>""")
    assert [p["hearing_date"] for p in rows] == ["2021-12-20", "2022-01-03"]
    assert rows[1]["action"] == "Listed"
    assert rows[1]["purpose"] == ""
    assert parse_proceedings(None) == []


def test_zero_padded_case_number_is_normalised():
    case = _norm_case_no("SERVICE TAX/0004321/2021")
    assert case == {"type": "SERVICE TAX", "no": "4321", "year": "2021",
                    "case_no": "SERVICE TAX/0004321/2021"}
    (row,) = _parse_search_rows(SEARCH_HTML)
    normalised = _norm_case_no(row["case_no"])
    assert (normalised["type"], normalised["no"], normalised["year"]) == \
        ("SERVICE TAX", "4321", "2021")
    # The same zero-padding rule with a different number width.
    assert _norm_case_no("SERVICE TAX/0000077/2021")["no"] == "77"
    assert _norm_case_no("")["no"] == ""
    assert _norm_case_no("NOT/A/NUMBER")["no"] == ""


def test_parse_dmy():
    assert parse_dmy("03/02/2022") == "2022-02-03"
    assert parse_dmy("3-2-22") == "2022-02-03"
    assert parse_dmy("2022-02-03") == "2022-02-03"
    assert parse_dmy("&nbsp;") == ""
    assert parse_dmy("") == ""
    assert parse_dmy("Pending") == ""


def test_search_rows_parse_of_datatables_fragment():
    rows = _parse_search_rows(SEARCH_HTML)
    assert len(rows) == 1
    row = rows[0]
    assert row["name"] == "Sample Pvt Ltd"
    assert row["respondent"] == "Sample Commissioner"
    assert row["diary_no"] == "123452021"
    assert row["case_no"] == "SERVICE TAX/0004321/2021"
    assert row["details_url"] == "/casedetailreport/0000000000000000/samplebench"


def test_search_rows_empty_grid_is_not_a_row():
    empty = SEARCH_HTML.replace(
        """<tr><td>Sample Pvt Ltd</td><td>Sample Commissioner</td><td>123452021</td>
        <td>SERVICE TAX/0004321/2021</td>
        <td><a href="/casedetailreport/0000000000000000/samplebench" target="_blank">
            <i class="fa fa-eye"></i></a></td></tr>""",
        "<tr><td colspan='5'>No data available in table</td></tr>")
    assert _parse_search_rows(empty) == []
    assert _parse_search_rows("") == []


def test_detail_parse_rejects_a_non_detail_page():
    assert _parse_detail_html("") == {}
    assert _parse_detail_html("<html><body>Server error</body></html>") == {}


def test_classify_response_pages():
    assert _classify(SEARCH_HTML) == "ok"
    assert _classify("<div class='text-danger'>Invalid Captcha</div>") == "error"
    assert _classify("<p>No records found.</p>") == "no_record"
    # The form's own "SEARCH BY O-I-A/O-I-O" label is not an error message.
    assert _classify("<option>O-I-A/O-I-O</option>") == "unknown"


def test_option_tables():
    assert _match_option(BENCH_OPTIONS, "Delhi") == "delhi"
    assert _match_option(BENCH_OPTIONS, "bangalore") == "bangalore"
    assert _match_option(BENCH_OPTIONS, "Atlantis") == ""
    assert _match_option(SEARCH_OPTIONS, "Case No") == "cno"
    assert _match_option(SEARCH_OPTIONS, "Diary No") == "dno"
    assert _match_option(CASE_TYPE_OPTIONS, "Service Tax") == "3"


def _fetch(**kwargs):
    return asyncio.run(fetch_cestat_case_status(**kwargs))


def test_bad_or_blank_input_fails_without_network():
    base = dict(bench="delhi", search_by="dno", number="12345", year="2021")
    cases = [
        dict(base, bench=""),
        dict(base, bench="Atlantis"),
        dict(base, search_by="pno"),
        dict(base, number=""),
        dict(base, number="1234567"),
        dict(base, year="24"),
        dict(base, search_by="cno"),
        dict(base, search_by="cno", case_type="Atlantis"),
    ]
    for kwargs in cases:
        out = _fetch(**kwargs)
        assert out == {"ok": False, "reason": "bad_input", "rows": [],
                       "dialogs": []}, kwargs


def test_fetcher_searches_with_the_portals_own_button_and_reads_a_fresh_captcha():
    from automation import cestat_case_status as mod

    src = inspect.getsource(mod.fetch_cestat_case_status)
    # The search is sent the way the portal expects: its own Search button
    # (the server tells Diary No from Case No by which button was pressed).
    assert "_submit_search" in src
    submit = inspect.getsource(mod._submit_search)
    assert "button2" in submit and "button1" in submit
    assert "#cauform" in submit
    # A refused search is retried with a freshly downloaded captcha image.
    captcha = inspect.getsource(mod._read_captcha_code)
    assert "CAPTCHA_URL" in captcha
    assert "should_submit" in inspect.getsource(mod._read_captcha)
    loop = src[src.index("for attempt in range"):]
    assert loop.index("_read_form") < loop.index("_submit_search")
    assert loop.index("attempt > 1") < loop.index("_read_captcha_code")
    # The token is read from the form again for every submit, after each
    # auto-submitting dropdown has re-rendered it.
    assert "csrf_test_name" in inspect.getsource(mod._read_form)
    assert "_select_and_wait" in src
    # Bad input is refused before a browser starts.
    assert src.index("bad_input") < src.index("async_playwright")
