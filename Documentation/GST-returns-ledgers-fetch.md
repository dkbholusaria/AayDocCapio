# GST returns and ledgers: how the portal serves the data

Date: 2026-12-01
Status: investigation only — not implemented in this repo

## Short answer

AayDocCapio currently has **no code that fetches GSTR-1, GSTR-2A, GSTR-2B,
GSTR-3B or any ledger**. The GST automation in this repo stops at login,
captcha reading, and notices / e-Proceedings downloads.

PR #48 (`fix/133_gst_due_dates_and_appeal_link`) is about notice-folder due
dates and the appeal-to-order chain. Its branch contains the same three GST
modules as `main` and no returns or ledger code.

What exists today:

| Area | File | What it does |
|---|---|---|
| Login + captcha | `automation/gst/login.py`, `automation/gst/captcha.py` | Signs in to `services.gst.gov.in`, reads the login captcha |
| Notices / proceedings | `automation/gst/notices.py` | Reads the notices and case-task lists, downloads notice/case documents |
| Batch entry point | `automation/batch_handlers.py` (`handle_gst_proceedings`) | Calls the notices downloader for a client |
| UI | `app.py` (~3580–3920) | GST tab with Actions / Download Documents / Proceedings; only "Download Notices" runs |

The notices downloader is still the right pattern to copy:

- `_post_json()` (around line 1700) calls portal JSON APIs from inside the
  page with `fetch(..., credentials: 'include')`, because a plain HTTP request
  is WAF-rejected.
- `_fetch_document()` (around line 1446) uses `page.context.request.get()` for
  authenticated file downloads.
- Output currently goes to `<client>/GST-Proceedings/`, not a returns folder.

## Portal hosts and session discipline

The GST returns world is split across three hosts:

| Host | Used for |
|---|---|
| `return.gst.gov.in` | Returns dashboard, GSTR-1, GSTR-2A, GSTR-3B, credit ledger |
| `gstr2b.gst.gov.in` | GSTR-2B APIs and summary |
| `payment.gst.gov.in` | Electronic cash ledger |
| `services.gst.gov.in` | Login and the main dashboard (where the session starts) |

After login the app must open
`https://return.gst.gov.in/returns/auth/dashboard` (and, for 2B, a
`gstr2b.gst.gov.in` page; for the cash ledger, a
`payment.gst.gov.in/payment/auth/ledger/cashledger` page). In-page `fetch`
must run from the matching host so the browser sends that host's cookies and
the WAF sees a real portal request. The existing B-42 finding applies: do not
replace this with raw `requests`/`httpx`.

## Period and filing-status conventions

- `rtn_prd` is `MMYYYY` — October 2024 is `102024`.
- A financial year label is `YYYY-YY` — 2024-25.
- Annual return periods end in `03YYYY` — FY 2024-25 is `032025`.
- `GET /returns/auth/api/dropdown` returns the financial years and periods the
  account can use.
- `GET /returns/auth/api/rolestatus?rtn_prd=<MMYYYY>` returns the returns for
  that period. In the response, `data.user[].returns[]` has `return_ty`
  (`GSTR1`, `GSTR3B`, ...) and `status` (`FIL` filed, `NF` not filed, `FRZ`
  frozen). Use this to skip unfiled GSTR-1/GSTR-3B instead of guessing.
- GSTR-2A and GSTR-2B are read-only statements; they are not "filed" by the
  taxpayer.

## The four fetch flows

### 1. GSTR-1 and GSTR-2A — generated offline files

The portal does not stream these. It generates a zip on request, then exposes
a download URL. This is the same "Generate JSON/Excel file to download" button
the portal shows on the return's download page.

Check or request generation:

```
GET https://return.gst.gov.in/returns/auth/api/offline/download/generate
      ?rtn_typ=GSTR1
      &rtn_prd=102024
      &flag=0
```

- `flag=0` checks the current state.
- `flag=1` asks the portal to generate the file.
- Add `file_type=EX` for the portal's Excel output where the return supports
  it (GSTR-2A does; GSTR-1's download page only offers JSON for the full
  return).
- `rtn_typ` is `GSTR1` or `GSTR2A`; `rtn_prd` is the `MMYYYY` period.

Response shape observed in portal client code:

```json
{
  "status": 1,
  "data": {
    "status": 0,
    "url": ["https://files.gst.gov.in/..."],
    "date": "01/12/2026",
    "time": "10:15:30",
    "msg": ""
  }
}
```

- Top-level `status != 1` means the request failed.
- `data.status == 1` means the file is still being generated; poll again.
- `data.status == 0` means it is ready and `data.url[]` holds one or more
  download links.
- Error codes `RTN_24` and `RTN_24_2A` are the "generation in progress" cases.
- The portal itself advises up to 20 minutes. Poll every 30–60 seconds with a
  bounded timeout rather than blocking the UI thread.

Each URL is normally a zip. Download it, unzip it, and keep the JSON files
inside. For a large GSTR-2A the portal can expose several files; the
per-file URL form is:

```
GET https://return.gst.gov.in/returns/auth/api/offline/download/url
      ?rtn_typ=GSTR2A
      &rtn_prd=102024
      &file_num=1
```

For GSTR-1 the equivalent summary endpoint is
`/returns/auth/api/gstr1/summary?rtn_prd=<MMYYYY>&flag=0`, but that is for the
summary/PDF route, not the invoice JSON.

**Excel:** GSTR-2A supports a native generated Excel file (`file_type=EX`).
GSTR-1 has no full-return Excel download; the portal's Excel button on the
GSTR-1 page covers e-invoice details only. For a consistent local archive,
build GSTR-1 Excel from the downloaded JSON.

### 2. GSTR-3B — two summary APIs combined

GSTR-3B has no offline-generate flow like GSTR-1/2A. The data is available as
two authenticated reads:

```
GET https://return.gst.gov.in/returns/auth/api/gstr3b/summary?rtn_prd=102024
GET https://return.gst.gov.in/returns/auth/api/gstr3b/taxpayble?rtn_prd=102024
```

Note the portal's spelling: `taxpayble`, not `taxpayable`.

The first returns the filed return tables. The second returns the tax-payment
break-up. Download tools combine them by putting the second response's `data`
under a `taxpayble` key on the first response's `data`, then save that combined
object as the GSTR-3B JSON (often zipped as `R3B_<gstin>_<period>.zip`). The
same combined object is the natural input for a local Excel workbook.

GSTR-3B must be filed (`FIL`) before this returns useful data. The portal also
offers a filed-return PDF, but PDF is outside this investigation.

### 3. GSTR-2B — direct JSON, no generation wait

GSTR-2B lives on its own host:

```
GET https://gstr2b.gst.gov.in/gstr2b/auth/api/gstr2b/getdata?rtnprd=102024
GET https://gstr2b.gst.gov.in/gstr2b/auth/api/gstr2b/getjson?rtnprd=102024
GET https://gstr2b.gst.gov.in/gstr2b/auth/api/gstr2b/getjson?rtnprd=102024&fn=1
```

- `getdata` checks availability and returns the file count (`data.fc`).
- `getjson` returns the statement JSON. If `data.fc` is greater than zero, the
  statement was split: fetch `fn=1` through `fn=<fc>` as well as the base file.
- `status_cd == "0"` means no data / not generated for that period.
- GSTR-2B is a read-only statement, so filing status is not a gate.

The portal's GSTR-2B download page also has "Generate Excel file to download".
For deterministic code, the simpler and already-verified path is to fetch the
JSON and write the workbook locally. The portal-native Excel can be captured
through Playwright's download event if its exact formatting is required.

### 4. Ledgers — JSON APIs, Excel written locally

Cash ledger (payment host, dates in `DD/MM/YYYY`):

```
GET https://payment.gst.gov.in/payment/auth/api/cashdetls
      ?fdate=01/04/2025
      &tdate=31/03/2026
```

Credit ledger (returns host, same date format):

```
GET https://return.gst.gov.in/returns/auth/api/itcdtls
      ?fdate=01/04/2025
      &tdate=31/03/2026
```

Both return JSON with the transaction rows under `data.tr`. The portal's
"Save as Excel" / "Save As Excel" buttons are client-side exports of this same
data; an app can write the workbook itself and avoid the UI.

Credit-reversal statement (UI-confirmed, API not yet confirmed):

1. Open `Services → Ledgers → Electronic Credit Reversal and Re-claimed
   Statement`.
2. Follow the detailed-ledger link (`.../revreclaimstmt` then
   `.../revreclaimdetledger`).
3. Fill the from/to dates (`#sumlg_frdt`, `#sumlg_todt`), click GO
   (`getrestmt()`), then "Save as Excel" (`downloadExcelForRclm()`).

Electronic liability ledger was not verified during this investigation. Treat
it as a separate item before promising it.

## Format matrix

| Data | Portal JSON | Portal Excel | Verified fetch route |
|---|---|---|---|
| GSTR-1 | Yes | No full-return Excel; build from JSON | offline generate → zip → JSON |
| GSTR-2A | Yes | Yes (`file_type=EX`) | offline generate → zip → JSON/Excel |
| GSTR-2B | Yes | Yes on the download page; build from JSON otherwise | `getjson` (+ `fn`) |
| GSTR-3B | Combined summary + `taxpayble` | No direct native file; build from JSON | two summary APIs |
| Cash ledger | Yes | UI export; build from JSON | `cashdetls` |
| Credit ledger | Yes | UI export; build from JSON | `itcdtls` |
| Credit reversal | Not confirmed | UI "Save as Excel" | UI flow only for now |
| Liability ledger | Not confirmed | Not confirmed | Not investigated |

## Fitting this into AayDocCapio

Recommended shape, consistent with the notices downloader:

1. Add `automation/gst/returns.py`.
   - `_get_json(page, url)` — in-page `fetch` with `credentials: 'include'`
     and an `AbortController`, mirroring `_post_json()` in `notices.py`.
   - `_ensure_host(page, host)` — navigate/open a page on the host that owns
     the API (`return`, `gstr2b`, `payment`).
   - `_periods_for_fy(page, fy)` — read the dropdown API.
   - `_filing_status(page, rtn_prd)` — read `rolestatus`.
   - `_generate_offline(page, rtn_typ, rtn_prd, file_type)` — the flag 0/1
     check-and-generate loop, then download and unzip.
   - `_fetch_gstr3b`, `_fetch_gstr2b`, `_fetch_ledgers`.
   - `download_gst_returns(page, download_root, log_callback, options)` —
     orchestrator returning saved paths and a meta record.
2. Reuse `login_gst()` and the existing `BatchProgressDialog` flow in
   `app.py`. Add a returns/ledger selection to the GST tab instead of a
   second download engine.
3. Save under a clear tree, for example:
   `<client>/GST-Returns/<FY>/GSTR-3B/GSTR3B_<period>.json` and `.xlsx`, with
   the same naming approach for 1/2A/2B and `GST-Ledgers/<FY>/...`.
4. Keep a per-client meta/index so a rerun can skip already-downloaded
   periods, the way F-14 does for other flows.
5. Write pure helpers for period maths, response normalisation, filenames and
   Excel generation, and test them without Playwright. Live portal tests stay
   manual and use test credentials only.

## Risks and open questions

- **Generation wait:** GSTR-1/2A can take up to 20 minutes. The batch UI needs
  a non-blocking "generating" state and a later poll, not a frozen dialog.
- **Host switching:** the same browser session must visit `return`, `gstr2b`
  and `payment`. Calling a host the page is not on can fail CORS or WAF even
  when the cookies are shared.
- **Quarterly filers:** GSTR-3B exists only for the quarter-end month; GSTR-1
  may be quarterly. The period picker must respect `rolestatus`.
- **Large accounts:** 2A/2B can return multiple files; handle `file_num`/`fn`.
- **Excel fidelity:** portal-native Excel differs from a locally built
  workbook. Decide whether the app must reproduce the portal layout or only
  needs usable data.
- **Ledger scope:** confirm whether "ledgers" means cash + credit only, or also
  reversal and liability.
- **History depth:** confirm whether the app should fetch one selected FY, the
  current FY, or every available FY.

## Sources checked

- GSTN user manuals: GSTR-1, GSTR-2A, GSTR-2B, GSTR-3B (download/generate
  buttons and the 20-minute generation note).
- GST portal client code exercised by public GST helper extensions
  (XLSDEAL GSTR-N 3.52 and Beyond Tally 1.1.4): the endpoint paths, query
  parameters, `flag`/`file_type` semantics, `getjson`/`fn` handling, and
  ledger date formats above.
- This repository's own GST notices flow (the WAF/in-page-fetch constraint and
  the `page.context.request` download pattern).
- The public GSTR-2B Selenium downloader (Vinit1510/gstr2b-downloader) for the
  UI-only GSTR-2B summary/download sequence; and the public EY GST portal
  automation for the ledger menu paths and field ids.

No live client credentials or real GSTIN/PAN data were used for this
investigation. All examples above use placeholders.
