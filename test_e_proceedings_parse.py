import sys
import os
import re
import tempfile

# Add the project root to python path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from automation.downloader_e_proceedings import (
    _parse_proceeding_card_text,
    _parse_notices_page_text,
    _parse_responses_page_text,
    _parse_role_card,
    _latest_submission,
    _proc_page_count_text,
    _other_pan_merge,
    OTHER_PAN_FOLDER,
    _sanitize_name,
    _dedupe_path,
    _notice_key,
    _load_existing_meta,
    _meta_entries_by_key,
    _files_present,
    _synced_keys,
    _merge_rel_files,
    _diff_build_meta,
)

F60 = "/tmp/f60_explore"


def _html_to_text(html: str) -> str:
    """Minimal regex-based innerText extraction (matches playwright's
    innerText closely enough for block-level portal markup)."""
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?is)<br\s*/?>|</(p|div|td|th|tr|li|span|a|button|h[1-6]|mat-card[^>]*)>",
                  "\n", html)
    html = re.sub(r"(?is)<[^>]+>", " ", html)
    html = (html.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">")
                .replace("&#x27;", "'").replace("&#39;", "'").replace("&quot;", '"'))
    lines = [ln.strip() for ln in html.splitlines()]
    return "\n".join(ln for ln in lines if ln)


# ---------------------------------------------------------------- card parse

CARD_1 = """Proceeding Name :
Issue Letter
Assessment Year :
Not Available
PAN
[REDACTED_PAN]
Name of Assessee
[REDACTED_NAME]
Proceeding Status
Open"""

CARD_2 = """Proceeding Name :
Assessment Proceeding u/s 147
Assessment Year :
2016-17
PAN
[REDACTED_PAN]
Proceeding Status
Blocked"""


def test_card_parse_basic():
    r = _parse_proceeding_card_text(CARD_1)
    assert r == {"name": "Issue Letter", "ay": "Not Available", "status": "Open"}, r

    r = _parse_proceeding_card_text(CARD_2)
    assert r == {"name": "Assessment Proceeding u/s 147", "ay": "2016-17",
                 "status": "Blocked"}, r


def test_card_parse_missing_proceeding_name():
    assert _parse_proceeding_card_text("PAN\n[REDACTED_PAN]\nProceeding Status\nOpen") is None
    assert _parse_proceeding_card_text("") is None


def test_card_parse_missing_lines():
    # Empty value line after label, and trailing labels with nothing after
    r = _parse_proceeding_card_text("Proceeding Name :\n\nAssessment Year :\nProceeding Status")
    assert r is not None
    assert r["name"] == ""
    assert r["ay"] == ""
    assert r["status"] == ""


# ------------------------------------------------------------- notices parse

NOTICES_PAGE = """Notice/ Communication Reference ID : 100087682387
Notice u/s
ITBA/COM/F/17/2024-25/1070632290(1)
Document reference ID
Description : [ITBA]Issue Letter
Issued On : 26-Nov-2024
Submit Response
Notice/Letter Pdf
Notice/ Communication Reference ID : 100045020270
142(1)
Notice u/s
Description : [ITBA]Notice u/s 142(1)of Income Tax Act 1961.
Issued On : 04-Mar-2022
Response Due Date : 10-Mar-2022"""


def test_notices_parse_multiple():
    ns = _parse_notices_page_text(NOTICES_PAGE)
    assert len(ns) == 2, ns
    n1, n2 = ns
    assert n1["ref_id"] == "100087682387"
    assert n1["description"] == "Issue Letter"
    assert n1["issued_on"] == "26-Nov-2024"
    assert n1["response_due"] == ""
    assert n2["ref_id"] == "100045020270"
    assert n2["description"] == "Notice u/s 142(1)of Income Tax Act 1961."
    assert n2["issued_on"] == "04-Mar-2022"
    assert n2["response_due"] == "10-Mar-2022"


def test_notices_parse_empty():
    assert _parse_notices_page_text("") == []
    assert _parse_notices_page_text("no notices here at all") == []


# ------------------------------------------------------------ sanitize/dedupe

def test_sanitize_name():
    assert _sanitize_name("Notice us 142(1)") == "Notice us 142(1)"
    assert _sanitize_name("Issue Letter_1070632290(1)") == "Issue Letter_1070632290(1)"
    assert _sanitize_name("") == "document"
    assert _sanitize_name("a/b\\c:d*e?f\"g<h>i|j") == "a_b_c_d_e_f_g_h_i_j"
    assert _sanitize_name(None) == "document"
    assert _sanitize_name("  spaced  ") == "spaced"
    assert len(_sanitize_name("x" * 400)) == 150


def test_dedupe_path():
    with tempfile.TemporaryDirectory() as d:
        assert _dedupe_path(d, "Notice.pdf").endswith("Notice.pdf")
        open(os.path.join(d, "Notice.pdf"), "w").close()
        assert _dedupe_path(d, "Notice.pdf").endswith("Notice (1).pdf")
        open(os.path.join(d, "Notice (1).pdf"), "w").close()
        assert _dedupe_path(d, "Notice.pdf").endswith("Notice (2).pdf")
        # different extension does not collide
        assert _dedupe_path(d, "Notice.txt").endswith("Notice.txt")


# ------------------------------------------------------- incremental sync diff

def _notice(ref, issued, desc="Notice"):
    return {"ref_id": ref, "issued_on": issued, "description": desc,
            "response_due": "", "responded": False, "section": "",
            "viewed_by_ao": "", "is_order": False}


def test_notice_key():
    assert _notice_key(_notice("100", "26-Nov-2024")) == "100|26-Nov-2024"
    assert _notice_key(_notice("", "26-Nov-2024")) == ""     # unknown -> never skip
    assert _notice_key({}) == ""


def test_load_existing_meta_missing_or_corrupt():
    with tempfile.TemporaryDirectory() as d:
        assert _load_existing_meta(d) == {}
        with open(os.path.join(d, "_meta.json"), "w") as f:
            f.write("{not json")
        assert _load_existing_meta(d) == {}
        with open(os.path.join(d, "_meta.json"), "w") as f:
            f.write("[1, 2]")
        assert _load_existing_meta(d) == {}


def test_files_present_and_synced_keys():
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "notice-01"))
        open(os.path.join(d, "notice-01", "a.pdf"), "w").close()
        assert _files_present(d, ["notice-01/a.pdf"]) is True
        assert _files_present(d, ["notice-01/missing.pdf"]) is False
        assert _files_present(d, []) is False
        meta = {"notices": [
            dict(_notice("1", "d1"), index=1, files=["notice-01/a.pdf"]),
            dict(_notice("2", "d2"), index=2, files=[]),
        ]}
        assert _synced_keys(d, meta, "files") == {"1|d1"}
        assert _synced_keys(d, meta, "response_files") == set()


def test_meta_entries_by_key():
    meta = {"notices": [dict(_notice("1", "d1"), index=1)]}
    by = _meta_entries_by_key(meta)
    assert set(by) == {"1|d1"}


def test_merge_rel_files_keeps_old_appends_new():
    assert _merge_rel_files([], []) == []
    assert _merge_rel_files(["notice-01/a.pdf"],
                            ["notice-03/a.pdf", "notice-03/b.pdf"]) == \
        ["notice-01/a.pdf", "notice-03/b.pdf"]


def test_diff_build_meta_downloads_only_new_and_preserves_old():
    old = {
        "proceeding": {"name": "P", "ay": "2020-21", "status": "Open"},
        "downloaded_at": "old",
        "notices": [
            dict(_notice("1", "d1", "Old seen"), index=1,
                 files=["notice-01/old.pdf"], response_files=["response-01/r.pdf"]),
            dict(_notice("9", "d9", "Hidden now"), index=9,
                 files=["notice-09/hidden.pdf"]),
        ],
    }
    current = [_notice("1", "d1", "Old seen"), _notice("2", "d2", "Brand new")]
    meta = _diff_build_meta(
        {"name": "P", "ay": "2020-21", "status": "Open"},
        current,
        notice_files={1: ["/tmp/new-notice.pdf"]},   # only notice #2 downloaded
        response_files={},
        old_meta=old,
        downloaded_at="now",
    )
    by_key = {_notice_key(e): e for e in meta["notices"]}
    # reused notice keeps its old file paths
    assert by_key["1|d1"]["files"] == ["notice-01/old.pdf"]
    assert by_key["1|d1"]["response_files"] == ["response-01/r.pdf"]
    # new notice carries the fresh download, numbered by its position
    assert by_key["2|d2"]["files"] == ["notice-02/new-notice.pdf"]
    # portal-hidden notice is preserved (renumbered past current portal list)
    assert "9|d9" in by_key
    assert by_key["9|d9"]["index"] == 3
    # metadata refreshed from portal
    assert by_key["1|d1"]["description"] == "Old seen"
    assert meta["downloaded_at"] == "now"


def test_diff_build_meta_merges_new_response_attachment():
    old = {"notices": [dict(_notice("1", "d1"), index=1,
                            files=["notice-01/a.pdf"],
                            response_files=["response-01/r1.pdf"])]}
    meta = _diff_build_meta({}, [_notice("1", "d1")], {},
                            {0: ["/tmp/r2.pdf"]}, old, "now")
    assert meta["notices"][0]["response_files"] == [
        "response-01/r1.pdf", "response-01/r2.pdf"]




# --------------------------------------------------- Of Other PAN/TAN role

OTHER_CARD = """Proceeding Name :
Assessment Proceeding u/s 143(3)
Assessment Year : 2025-26
PAN
AABCP1234F
Name of Assessee
SAMPLE TOOLS PRIVATE LIMITED
1
30-Nov-2026
Open
Proceeding Limitation Date : 31-Mar-2027
Financial Year : 2024-25
Applicable Act : Income Tax Act 1961
View Notices/Orders (1)"""

TDS_CARD = """Proceeding Name :
Issue Letter
Assessment Year :
Not Available
TAN
ABCD12345E
Name of Assessee
Sample Pvt Ltd
Financial Year : 2022-23"""


def test_role_card_reads_pan_and_assessee():
    info = _parse_role_card(OTHER_CARD)
    assert info["pan"] == "AABCP1234F"
    assert info["id_type"] == "PAN"
    assert info["tan"] == ""
    assert info["assessee_name"] == "SAMPLE TOOLS PRIVATE LIMITED"
    assert info["financial_year"] == "2024-25"
    assert info["limitation_date"] == "31-Mar-2027"
    assert info["act"] == "Income Tax Act 1961"


def test_role_card_reads_tan_and_missing_pan():
    info = _parse_role_card(TDS_CARD)
    assert info["pan"] == ""
    assert info["tan"] == "ABCD12345E"
    assert info["id_type"] == "TAN"
    assert info["financial_year"] == "2022-23"
    empty = _parse_role_card("Proceeding Name :\nIssue Letter")
    assert empty["pan"] == "" and empty["id_type"] == ""


def test_paginator_page_count():
    assert _proc_page_count_text("Items per Page:\n10\n1 of 3 pages") == 3
    assert _proc_page_count_text("1 of 0 pages") == 1
    assert _proc_page_count_text("") == 1


RESPONSE_PAGE = """View Response to Notice ID 100000000001
Proceeding Name
Issue Notice u/s 133
Assessee Name
SAMPLE TOOLS PRIVATE LIMITED
Notice Section
133(6)
Responses
Add New Response
Response/Remarks
We are unable to upload the ITR-V as demanded
Response Submitted On
01-Dec-2026
Response Type
Full
Response Filed By
Self
Attachments
ledger
sample-a.pdf(260 KB)
Acknowledgement
Response/Remarks
please find the attached reply
Response Submitted On
03-Dec-2026
Response Type
Partial
Response Filed By
Representative
Attachments
reply
sample-b.pdf(63 KB)
Acknowledgement"""


def test_responses_page_parsing():
    parsed = _parse_responses_page_text(RESPONSE_PAGE)
    assert len(parsed) == 2
    assert parsed[0]["remarks"] == "We are unable to upload the ITR-V as demanded"
    assert parsed[0]["submitted_on"] == "01-Dec-2026"
    assert parsed[0]["response_type"] == "Full"
    assert parsed[0]["filed_by"] == "Self"
    assert parsed[0]["attachments"] == [
        {"label": "ledger", "filename": "sample-a.pdf", "size": "260 KB"}]
    assert parsed[1]["attachments"][0]["filename"] == "sample-b.pdf"
    assert _latest_submission(parsed) == "03-Dec-2026"
    assert _parse_responses_page_text("View Response\nNo responses") == []
    assert _latest_submission([]) == ""


NOTICES_WITH_RESPONSE = """Notice/ Communication Reference ID : 100000000001
133(6)
Notice u/s
ITBA/AST/S/133(6)/2026-27/1000000001(1)
Document reference ID
Description : [ITBA]Calling for Information u/s 133 of the Income Tax Act, 1961
Issued On : 29-Nov-2026
Response Due Date : 02-Dec-2026
Last Response submitted On : 01-Dec-2026
View Response
Notice/Letter Pdf
Notice/ Communication Reference ID : 100000000002
142(1)
Notice u/s
ITBA/AST/S/142/2026-27/1000000002(1)
Description : [ITBA]Calling for Information
Issued On : 30-Nov-2026
Submit Response
Notice/Letter Pdf"""


def test_notices_parse_response_dates():
    notices = _parse_notices_page_text(NOTICES_WITH_RESPONSE)
    assert len(notices) == 2
    assert notices[0]["responded"] is True
    assert notices[0]["response_submitted_on"] == "01-Dec-2026"
    assert notices[0]["response_due"] == "02-Dec-2026"
    assert notices[0]["din"] == "ITBA/AST/S/133(6)/2026-27/1000000001(1)"
    assert notices[1]["din"] == "ITBA/AST/S/142/2026-27/1000000002(1)"
    assert notices[1]["responded"] is False
    assert notices[1]["response_submitted_on"] == ""


def test_meta_records_client_and_response_detail():
    meta = _diff_build_meta(
        {"name": "Assessment Proceeding u/s 143(3)", "ay": "2025-26",
         "status": "Open", "pan": "AABCP1234F", "id_type": "PAN",
         "assessee_name": "Sample Pvt Ltd", "role": "Of Other PAN/TAN",
         "representative": "AABCP1235G"},
        _parse_notices_page_text(NOTICES_WITH_RESPONSE),
        {}, {}, {}, "2026-12-02 10:00:00",
        responses_by_notice={0: _parse_responses_page_text(RESPONSE_PAGE)})
    client = meta["client"]
    assert client["pan"] == "AABCP1234F"
    assert client["name"] == "Sample Pvt Ltd"
    assert client["representative"] == "AABCP1235G"
    first = meta["notices"][0]
    assert first["response_submitted_on"] == "03-Dec-2026"
    assert len(first["responses"]) == 2
    assert first["responded"] is True
    # A self proceeding (no PAN on the card) records no client block.
    self_meta = _diff_build_meta(
        {"name": "Issue Letter", "ay": "2023-24", "status": "Open",
         "pan": "", "assessee_name": ""}, [], {}, {}, {}, "now")
    assert self_meta["client"] == {}


def test_diff_meta_keeps_recorded_response_date_when_cached():
    old = {"notices": [dict(_notice("1", "d1"), index=1,
                            response_files=["response-01/r.pdf"],
                            response_submitted_on="01-Dec-2026",
                            responses=[{"submitted_on": "01-Dec-2026"},
                                       {"submitted_on": "03-Dec-2026"}])]}
    meta = _diff_build_meta({"name": "P", "ay": "2020-21", "status": "Open"},
                            [_notice("1", "d1")], {}, {}, old, "now")
    entry = meta["notices"][0]
    assert entry["response_submitted_on"] == "03-Dec-2026"
    assert len(entry["responses"]) == 2


def test_other_pan_index_lists_clients(tmp_path):
    import json as _json

    assert OTHER_PAN_FOLDER == "of-other-pan"
    other_root = os.path.join(str(tmp_path), "e-Proceedings", OTHER_PAN_FOLDER)
    client_dir = os.path.join(other_root, "AABCP1234F-Sample_Pvt_Ltd")
    os.makedirs(os.path.join(client_dir, "01-Assessment_Proceeding"))
    with open(os.path.join(client_dir, "_client.json"), "w", encoding="utf-8") as f:
        _json.dump({"pan": "AABCP1234F", "id_type": "PAN",
                    "name": "Sample Pvt Ltd"}, f)
    with open(os.path.join(other_root, "_role.json"), "w", encoding="utf-8") as f:
        _json.dump({"clients": [{"pan": "BBBBB0000B", "id_type": "PAN",
                                 "name": "Gone Client", "proceedings": ["01-Old"]}]},
                   f)
    stamp = _other_pan_merge(other_root, ["AABCP1234F-Sample_Pvt_Ltd"],
                             "AABCP1235G", "2026-12-02 10:00:00")
    assert stamp == "2026-12-02 10:00:00"
    with open(os.path.join(other_root, "_role.json"), encoding="utf-8") as f:
        data = _json.load(f)
    pans = [c["pan"] for c in data["clients"]]
    assert "AABCP1234F" in pans
    # a client whose proceedings the portal no longer lists is kept
    assert "BBBBB0000B" in pans
    mine = [c for c in data["clients"] if c["pan"] == "AABCP1234F"][0]
    assert mine["proceedings"] == ["01-Assessment_Proceeding"]
    assert data["representative"] == "AABCP1235G"


def test_model_builds_other_pan_cases_under_client(tmp_path):
    import json as _json

    from ui.eproceedings_model import build_cases

    root = str(tmp_path)
    eproc = os.path.join(root, "AABCP1235G-Representative", "AY_2025_26",
                         "e-Proceedings")
    proc = os.path.join(eproc, OTHER_PAN_FOLDER, "AABCP1234F-Sample_Pvt_Ltd",
                        "01-Assessment_Proceeding_u_s_143_3")
    os.makedirs(proc)
    meta = {
        "proceeding": {"name": "Assessment Proceeding u/s 143(3)",
                       "ay": "2025-26", "status": "Open"},
        "client": {"pan": "AABCP1234F", "id_type": "PAN",
                   "name": "Sample Pvt Ltd", "role": "Of Other PAN/TAN",
                   "representative": "AABCP1235G"},
        "downloaded_at": "2026-12-02 10:00:00",
        "notices": [{
            "index": 1, "ref_id": "100000000001",
            "description": "Calling for Information u/s 133",
            "issued_on": "29-Nov-2026", "response_due": "02-Dec-2026",
            "responded": True, "response_submitted_on": "01-Dec-2026",
            "responses": [{"submitted_on": "01-Dec-2026",
                           "remarks": "reply filed",
                           "response_type": "Full", "filed_by": "Self",
                           "attachments": [{"label": "reply",
                                            "filename": "sample.pdf",
                                            "size": "1 KB"}]}],
            "din": "ITBA/AST/S/133(6)/2026-27/1000000001(1)",
            "section": "133(6)", "viewed_by_ao": "", "is_order": False,
            "files": ["notice-01/sample.pdf"],
            "response_files": ["response-01/sample.pdf"],
        }],
        "orders": [], "hearings": [], "vc_requestable": False,
    }
    with open(os.path.join(proc, "_meta.json"), "w", encoding="utf-8") as f:
        _json.dump(meta, f)
    own = os.path.join(eproc, "01-Issue_Letter")
    os.makedirs(own)
    with open(os.path.join(own, "_meta.json"), "w", encoding="utf-8") as f:
        _json.dump({"proceeding": {"name": "Issue Letter", "ay": "2023-24",
                                   "status": "Open"}, "notices": [],
                    "orders": []}, f)

    cases = build_cases(root, [{"pan": "AABCP1234F", "name": "Sample Pvt Ltd"}])
    pans = {c.pan for c in cases}
    assert "AABCP1234F" in pans and "AABCP1235G" in pans
    other = [c for c in cases if c.pan == "AABCP1234F"][0]
    assert other.name == "Sample Pvt Ltd"
    assert len(cases) == 2  # the of-other-pan folder is not itself a case
    notice = [d for d in other.docs if d.kind != "reply"][0]
    assert notice.responded is True
    assert notice.responded_on == "01-Dec-2026"
    assert notice.responses[0]["remarks"] == "reply filed"
    assert notice.din.endswith("1000000001(1)")
    reply = [d for d in other.docs if d.kind == "reply"][0]
    assert reply.issued == "01-Dec-2026"
    assert reply.responded_on == "01-Dec-2026"


# --------------------------------------------------- real captured fixtures

def test_real_landing_page_cards():
    """30_bvqpr_landing.html — 9 'For your Action' proceedings."""
    p = os.path.join(F60, "30_bvqpr_landing.html")
    if not os.path.exists(p):
        print("SKIP real fixtures: /tmp/f60_explore missing")
        return
    text = _html_to_text(open(p, encoding="utf-8", errors="replace").read())

    # Split the body text into card-sized chunks on each 'Proceeding Name :'
    # marker and parse each chunk (cards carry their label-value pairs).
    chunks = re.split(r"(?=Proceeding Name\s*:)", text)
    parsed = [c for c in (_parse_proceeding_card_text(ch) for ch in chunks) if c]
    names = [r["name"] for r in parsed]
    print(f"  landing cards parsed: {len(parsed)} -> {names}")
    assert len(parsed) >= 9, f"expected >=9 proceedings, got {len(parsed)}"
    assert names.count("Issue Letter") >= 3
    assert "Assessment Proceeding u/s 147" in names
    assert "Notice u/s 142(1)" in names
    assert all(r["name"] for r in parsed)
    # AY extraction on the same-line variant too: 'Assessment Year : 2016-17'
    ays = [r["ay"] for r in parsed]
    assert "2016-17" in ays and "2017-18" in ays


def test_real_147_notices():
    """40_p6_Assessment_Proceedin_body.txt — 3 notices for the s.147 case."""
    p = os.path.join(F60, "40_p6_Assessment_Proceedin_body.txt")
    if not os.path.exists(p):
        print("SKIP real fixtures: /tmp/f60_explore missing")
        return
    text = open(p, encoding="utf-8", errors="replace").read()
    ns = _parse_notices_page_text(text)
    print(f"  s147 notices parsed: {len(ns)} -> {[n['ref_id'] for n in ns]}")
    assert len(ns) == 3, ns
    assert [n["ref_id"] for n in ns] == ["100045020270", "100040712598", "100034251294"]
    assert ns[0]["response_due"] == "10-Mar-2022"
    assert ns[2]["response_due"] == ""          # s.148 notice has no due date
    assert ns[2]["description"] == "Notice u/s 148of Income Tax Act 1961."
    assert all(n["issued_on"] for n in ns)


# ----------------------------------------------------------- VC / hearings

def _vc_row():
    return {
        "date": {"text": "07-Feb-2024", "links": []},
        "rfsvca": {"text": "Matter requires explanation due to complexity",
                   "links": [{"txt": "Matter requires explanation due to complexity"}]},
        "vcdt": {"text": "10-Feb-2024 12:30 PM", "links": []},
        "sa": {"text": "Completed", "links": []},
        "itdrd": {"text": "09-Feb-2024", "links": []},
        "vcld": {"text": "VC Recording", "links": [{"txt": "VC Recording"}]},
        "itdR": {"text": "VC Schedule Notice\nStatus and VC recording",
                 "links": [{"txt": "VC Schedule Notice"},
                           {"txt": "Status and VC recording"}]},
    }


def test_parse_vc_table_basic():
    from automation.downloader_e_proceedings import _parse_vc_table
    rows = _parse_vc_table([_vc_row()])
    assert len(rows) == 1
    r = rows[0]
    assert r["vc_datetime"] == "10-Feb-2024 12:30 PM"
    assert r["status"] == "Completed"
    assert r["request_date"] == "07-Feb-2024"
    assert r["itd_response_date"] == "09-Feb-2024"
    assert "VC Recording" in r["links"]
    assert "Status and VC recording" in r["links"]
    assert "VC Schedule Notice" in r["links"]


def test_parse_vc_table_empty():
    from automation.downloader_e_proceedings import _parse_vc_table
    assert _parse_vc_table([]) == []
    assert _parse_vc_table([{}]) == []


def test_hearing_key():
    from automation.downloader_e_proceedings import _hearing_key
    assert _hearing_key({"notice_ref": "1", "vc_datetime": "X"}) == "1|X"
    # Open request with no VC date yet falls back to the request date.
    assert _hearing_key({"notice_ref": "1", "request_date": "D0"}) == "1|D0"
    assert _hearing_key({"notice_ref": "", "vc_datetime": "X"}) == ""
    assert _hearing_key({"notice_ref": "1", "vc_datetime": ""}) == "1|"


def test_synced_hearing_helpers():
    from automation.downloader_e_proceedings import (
        _synced_hearing_keys, _synced_hearing_notice_refs)
    meta = {"hearings": [
        {"notice_ref": "1", "vc_datetime": "D1", "recording_url": "u"},
        {"notice_ref": "2", "vc_datetime": "D2", "files": ["vc-01/a.pdf"]},
        {"notice_ref": "3", "request_date": "D0", "status": "Open"},
    ]}
    assert _synced_hearing_keys(meta) == {"1|D1", "2|D2", "3|D0"}
    assert _synced_hearing_notice_refs(meta) == {"1", "2", "3"}


def test_merge_hearings_keeps_cached():
    from automation.downloader_e_proceedings import _merge_hearings
    old = {"hearings": [
        {"notice_ref": "1", "vc_datetime": "D1",
         "recording_url": "http://old", "files": ["vc-01/a.pdf"]},
    ]}
    # Fresh entry lacks recording url + files — cached values are kept.
    merged = _merge_hearings(old, [
        {"notice_ref": "1", "vc_datetime": "D1", "status": "Completed"}])
    assert len(merged) == 1
    assert merged[0]["recording_url"] == "http://old"
    assert merged[0]["files"] == ["vc-01/a.pdf"]
    assert merged[0]["status"] == "Completed"


def test_diff_build_meta_includes_hearings():
    meta = _diff_build_meta(
        {"name": "Assessment Proceeding u/s 147", "ay": "2015-16",
         "status": "Open"},
        [], {}, {}, {}, "2026-11-23 10:00:00",
        orders=[],
        hearings=[{"notice_ref": "1", "vc_datetime": "10-Feb-2024 12:30 PM",
                   "recording_url": "http://x/webcams.webm",
                   "files": ["vc-01/sched.pdf"]}],
        vc_requestable=True)
    assert meta["hearings"][0]["recording_url"] == "http://x/webcams.webm"
    assert meta["vc_requestable"] is True


def test_model_build_hearings():
    from ui.eproceedings_model import _build_hearings, Hearing
    hs = _build_hearings({"hearings": [
        {"notice_ref": "1", "vc_datetime": "10-Feb-2024 12:30 PM",
         "status": "Completed", "recording_url": "http://x",
         "files": ["vc-01/a.pdf"]}]})
    assert len(hs) == 1
    assert isinstance(hs[0], Hearing)
    assert hs[0].recording_url == "http://x"
    assert hs[0].files == ["vc-01/a.pdf"]
    # Legacy meta (no hearings key) -> empty
    assert _build_hearings({}) == []


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"ERROR {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


# ------------------------------------------------ F-55: ownership / grouping

def test_other_pan_case_keeps_owner_and_represented_flags(tmp_path):
    import json as _json

    from ui.eproceedings_model import build_cases

    root = str(tmp_path)
    eproc = os.path.join(root, "AABCP1235G-Representative", "TY_2026_27",
                         "e-Proceedings")
    own = os.path.join(eproc, "01-Issue_Letter")
    os.makedirs(own)
    with open(os.path.join(own, "_meta.json"), "w", encoding="utf-8") as f:
        _json.dump({"proceeding": {"name": "Issue Letter", "ay": "2023-24",
                                   "status": "Open"}, "notices": [],
                    "orders": []}, f)
    other = os.path.join(eproc, "of-other-pan", "AABCP1234F-Sample_Pvt_Ltd",
                         "01-Assessment")
    os.makedirs(other)
    with open(os.path.join(other, "_meta.json"), "w", encoding="utf-8") as f:
        _json.dump({
            "proceeding": {"name": "Assessment u/s 143(3)", "ay": "2025-26",
                           "status": "Open"},
            "client": {"pan": "AABCP1234F", "name": "Sample Pvt Ltd"},
            "notices": [], "orders": [],
        }, f)

    cases = build_cases(root, [
        {"pan": "AABCP1235G", "name": "Representative"},
        {"pan": "AABCP1234F", "name": "Sample Pvt Ltd"},
    ])
    assert len(cases) == 2
    self_case = [c for c in cases if not c.represented][0]
    rep_case = [c for c in cases if c.represented][0]

    # The represented client keeps its own PAN/name ...
    assert rep_case.pan == "AABCP1234F"
    assert rep_case.name == "Sample Pvt Ltd"
    # ... but is grouped under, and owned by, the representative's folder.
    assert rep_case.owner == "Representative"
    assert rep_case.assessee.umbrella == "Representative"
    assert rep_case.id == "AABCP1235G:AABCP1234F:01:TY_2026_27"
    assert self_case.owner == "Representative"
    assert self_case.assessee.umbrella == "Representative"


def test_other_pan_manual_close_state_survives_new_case_id(tmp_path):
    import json as _json

    from ui.eproceedings_model import build_cases

    root = str(tmp_path)
    eproc = os.path.join(root, "AABCP1235G-Representative", "TY_2026_27",
                         "e-Proceedings")
    other = os.path.join(eproc, "of-other-pan", "AABCP1234F-Sample_Pvt_Ltd",
                         "01-Assessment")
    os.makedirs(other)
    with open(os.path.join(other, "_meta.json"), "w", encoding="utf-8") as f:
        _json.dump({"proceeding": {"name": "Assessment", "ay": "2025-26",
                                   "status": "Open"},
                    "client": {"pan": "AABCP1234F", "name": "Sample Pvt Ltd"},
                    "notices": [], "orders": []}, f)
    # Closed under the old id scheme (before F-55).
    state = {"AABCP1234F:01:TY_2026_27": {"closed": True}}
    cases = build_cases(root, [{"pan": "AABCP1234F", "name": "Sample Pvt Ltd"}],
                        state)
    assert len(cases) == 1
    assert cases[0].case_open is False
