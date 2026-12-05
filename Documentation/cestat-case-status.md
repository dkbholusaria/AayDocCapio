# CESTAT case status: how the tab fetches next-hearing dates

Date: 2026-12-04
Feature: F-59 (issue #59)
Portal: <https://cestat.gov.in/casestatus>

## Short answer

The Litigation hub has a **CESTAT** tab next to ITAT and GSTAT. A case is saved
once with a bench and a search key. **Fetch** then reads the case from
`cestat.gov.in`, keeps the party names, bench, stage and next hearing date, and
the next hearing flows into the Litigation Dashboard and the Calendar like any
other tribunal date.

The fetch is a Playwright call in `automation/cestat_case_status.py`; the tab is
`ui/litigation/cestat_view.py`; the saved records live under `cestat_cases` in
the vault (see `Documentation/data_dictionary.md`).

## What the tab does

- **Add / Edit / Delete** a case: bench, search by, case type (for Case No
  only), number, year, and an optional applicant label.
- **Fetch selected** reads the portal for the highlighted case and updates the
  saved row in place.
- **Table columns**: Applicant Name, Respondent, Case No, Bench, Status, Next
  Hearing, State. Every column header sorts.
- **Close or reopen a case by hand** — the State column and the Close
  Case / Reopen Case button override what the portal says. The choice is kept
  across refreshes and restarts, so a disposed case does not come back as open.
- **Scheduled refresh** — Settings → Auto-Fetch has a **CESTAT next hearing
  dates** checkbox. When it is on, saved CESTAT cases are refreshed with the
  same run as ITAT and GSTAT; when it is off, only the manual Fetch runs.

## The two search routes

CESTAT's search form uses a different key for each route, and the page always
opens on the Diary No variant. A Case No search therefore needs one extra
submit before the number is entered.

| Route | What you type | What the portal needs |
|---|---|---|
| **Diary No** | the diary number and its year, e.g. `12345` / `2021` | bench, search by = Diary No, diary number, year |
| **Case No** | the case type, the case number and its year, e.g. Service Tax `00432` / `2021` | bench, search by = Case No, case type, case number, year |

The case types offered on the Case No form are Customs, Excise, Service Tax,
Anti-dumping and Central Sale Tax. The number is entered without padding; the
detail page prints it zero-padded (for example a five-digit case number `00432`
is shown as `0000432`), and the fetcher normalises it so the saved record
matches what the portal shows.

## Benches

CESTAT benches are a fixed, short list, so the tab bundles them instead of
reading a dropdown from the portal on every start:

Delhi, Chandigarh, Mumbai, Ahmedabad, Bangalore, Allahabad, Kolkata, Chennai,
Hyderabad.

## The captcha

The search form carries a four-character captcha (mixed case and digits),
served by the portal as a small image with no voice or audio alternative.

- On a normal search the portal's own page script hides that field and fills it
  in, and the search is accepted. The fetcher therefore does not read an image
  on the first attempt: it clicks the portal's own Search button and takes the
  answer.
- Only when a search is refused does the fetcher download the image in the same
  browser session, read it with the OCR reads already used for GST and GSTAT,
  and submit a code only when the reads agree.
- A refused search is retried with a fresh image, up to a small bounded number
  of attempts (`max_attempts`, six by default, paced by `pace_ms`).
- Attempts are bounded on purpose: a portal that keeps refusing ends with a
  clear failure message ("captcha could not be read") instead of a long
  unexplained pause. Fetching again later is safe.

The form also hides a CSRF token that changes after every re-render, so the
fetcher reads a fresh token after each submit rather than reusing the first
one. The search is sent by clicking the form's own Search button, because the
server chooses the Diary No or Case No search from which button was pressed.

## What the detail page maps to

A matching search row links to the case's detail page. The fetcher follows
that link rather than building a URL, because the path contains an opaque
segment. The detail page itself has no captcha. Its fields map to the saved
case like this:

| Portal field | Saved as | Shown as |
|---|---|---|
| Petitioner name / address / advocate | `name`, `petitioner_advocate` | Applicant Name |
| Respondent name / address / advocate | `respondent`, `respondent_advocate` | Respondent |
| Bench type, Bench | `bench_type`, `court` (bench room) | Bench |
| Case Status | `case_status` | Status (and decides open/closed when not overridden) |
| Impugn Type / Number / Date | `impugned_type`, `impugned_no`, `impugned_date` | in the case record |
| Date of Filing | `filed_on` | in the case record |
| Case Type / Case No / Year, Diary No / Year | `case_type`, `case_no`, `case_year`, `diary_no` | Case No |
| Next Hearing Date | `next_hearing` | Next Hearing |
| Case Proceeding Details | `proceedings` (bench, hearing date, action, next hearing, purpose), sorted by hearing date | hearing history |

The bench type and bench are read from the stage block, where one of the two
is sometimes blank; the bench chosen in the dialog is kept as a fallback so the
row always shows a bench.

## When the next hearing is not listed yet

Freshly filed CESTAT matters are often pending without a listing, and the
portal leaves Next Hearing Date blank on the detail page.

- The Next Hearing column shows **Not listed yet** instead of an empty cell.
- No calendar event is created for that case, because there is no date to put
  on it. Once a hearing is listed and the case is fetched again, the date is
  saved and the calendar entry appears.
- The rest of the record (parties, bench, status, history) is still saved, so a
  "Not listed yet" row is complete apart from the date.

## Open and close

- The portal's own status closes a case when it reads as disposed or closed.
- **Close Case** marks a case closed regardless of what the portal says, and
  **Reopen Case** does the reverse. The override is stored locally and wins
  over the portal status on every later fetch, so a case you closed does not
  silently reopen when the portal still says pending.

## Known limits

- **No party-name search.** CESTAT also offers a search by party name (and by
  O-I-A / O-I-O number). Those routes return a list that needs paging, which
  the next-hearing use case does not need, so the tab shows them as disabled
  hints rather than pretending they work.
- **No causelist or order-PDF download.** The tab reads case status only; it
  does not scrape daily causelists or save order copies.
- **Captcha reliability.** The code is read by OCR on a portal with no separate
  check endpoint. Reads that the OCR is unsure about are refreshed, and a run
  can still end in `captcha_failed`; fetching again later usually succeeds.
- **Opaque detail URLs.** The detail link is followed, never constructed, so a
  portal change in URL shape does not break the fetch.
- **Fixed bench list.** Benches are bundled because the list is short and
  stable. If the portal adds one, the fetcher module's list is the one place to
  update.

## Examples

All values below are invented.

| Bench | Search by | Number | Year | Case No shown |
|---|---|---|---|---|
| Mumbai | Diary No | `12345` | `2021` | (diary `123452021`) |
| Ahmedabad | Case No | `00432` | `2021` (Service Tax) | `SERVICE TAX/00432/2021` |

A saved row for the second example:

- Applicant Name: `Sample Pvt Ltd`
- Respondent: `Sample Client`
- Bench: Ahmedabad
- Status: `PENDING - ADJOURNED`
- Next Hearing: `12-Jan-2023` (or `Not listed yet`)

No real case data appears in this document.
