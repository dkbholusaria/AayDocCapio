# GST reconciliation reports

Date: 2026-12-05
Feature: F-137 (issue #137)

The Reconciliation tab compares the GST returns already downloaded for a client
and builds a report you can read in the app or export to Excel. It works
entirely from the JSON saved in the client folder. Nothing is uploaded and the
portal is only contacted when you ask it to fill a missing month.

## Opening it

GST ▸ **Reconciliation**.

![Return reconciliation](screenshots/gst-reconciliation-3b-1-2b.png)

1. Pick a client and a financial year.
2. Pick a report:
   - **Return reconciliation — 3B vs 1 vs 2B**
   - **GSTR-2A vs GSTR-2B — where the difference is**
   - **GSTR-3B vs GSTR-2B — ITC claimed vs available**
3. The report builds straight away from whatever is already saved.

## The coverage strip

Every month of the year is shown with its state:

| State | Meaning |
|---|---|
| Downloaded (green) | The month is saved and complete |
| No data (grey) | The portal has no return for that month, or it is not filed |
| Missing (red) | The month was never downloaded |
| Incomplete / Failed (amber) | A saved file is missing or the last download failed |

"No data" and "not filed" are **not** treated as missing. Otherwise the app would
keep trying to download a return the portal will never provide.

If a month is missing, the report still opens, shows the months it can compute,
and lists the gaps. Press **Download N missing and build** to fetch only those
reports for only those months, then the report rebuilds itself.

## Report 1 — GSTR-3B vs GSTR-1 vs GSTR-2B

One row per month: outward taxable value and tax declared in GSTR-1, the same in
GSTR-3B, the difference, then ITC available in GSTR-2B against ITC claimed in
GSTR-3B. A month is marked OK, Minor or Check. A total row closes the year.

The **Tax heads** tab splits every figure into IGST, CGST, SGST and Cess.

## Report 2 — GSTR-2A vs GSTR-2B

Documents are matched on supplier GSTIN + document type + document number.
Where that fails, the app tries supplier + date + value, which catches the same
invoice keyed differently.

Every bucket has a plain meaning:

| Bucket | Meaning |
|---|---|
| Matched | In both statements, amounts agree within ₹1 |
| Amount differs | In both, taxable value or tax differs |
| Moved month | In 2A in one month and in a later month's 2B — a late filing, not an error |
| Number differs | Same supplier, date and value, different number |
| Only in 2A | In no month's 2B for the year — credit cannot be taken until the supplier files |
| Only in 2B | In 2B but not 2A |

**Important:** every month's 2B is searched before a document is called "only in
2A". This is what makes the answer useful: most apparent gaps are invoices that
arrived in a later statement.

The tabs are Summary, Difference detail, By supplier (who to chase) and By month.

![GSTR-2A vs GSTR-2B](screenshots/gst-reconciliation-2a-2b.png)

## Report 3 — GSTR-3B vs GSTR-2B

ITC available in 2B against ITC claimed in 3B, by month and by tax head, with
the excess or short claim and a year-to-date running total. An excess claim is
marked red (interest exposure); a short claim is marked amber (credit still
available).

## Exporting to Excel

**Export to Excel** writes one workbook to
`<client>/GST-Reports/<FY>/` with these sheets:

1. **Cover** — client, GSTIN, year, months included, months missing, headline
   figures and findings.
2. **Summary** — the main table plus the coverage strip.
3. **Detail** — tax heads, difference detail, supplier summary, as applicable.
4. **ReadMe** — what every column means, the GST references used, and the
   disclaimer.

Money is stored as real numbers, so it can be summed and pivoted further.

## Adding a future report

Add one builder module and one entry in `core/gst_reports/registry.py`. The page
builds its template list, coverage strip and export from the registry, so no UI
change is needed. The builder receives a `ReportContext` and returns a
`ReportResult` (KPIs, sections, findings, coverage, ReadMe rows).

## Limits worth knowing

- GSTR-3B has no invoice-level data, so it is compared at month × tax-head grain.
- GSTR-1 and GSTR-3B may be filed quarterly by some clients. A stored quarterly
  record covers its three months; the annual return is never used to hide a
  missing month.
- Imports and ISD credits can be compared only as totals, not document by
  document.
- Figures are compared with a ₹1 tolerance because the portal rounds per
  document.
- The report is a reconciliation aid. It is not a filing and not professional
  advice.
