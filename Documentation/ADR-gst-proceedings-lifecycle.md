# ADR — GST proceedings lifecycle, litigation history, cascade delete (B-40)

- **Date:** 2026-11-30
- **Issue:** [#40](https://github.com/test2a/AayDocCapio/issues/40)
- **Status:** accepted, implemented

## Context

GST e-Proceedings and the Litigation hub lagged behind Income Tax e-Proceedings:
no case lifecycle, no timeline, no limitation clocks, a flat notice table, wrong
issued/due dates, a Case ID that was sometimes a copy of the Reference, and no
cleanup when a client was deleted.

## Decisions

### 1. Manual close beats derived close

A GST case is *derived* closed when it carries a closing status word or a
portal closure. **B-134 amendment:** an order/appeal-order/remand is not a
chain-wide closure — it closes the notices/replies that came before it, while
the order itself stays open for the appeal decision. A manual entry in the
vault key `gst_case_state` is the
final word: reopening a case that has an order keeps it open. This mirrors
`eproc_case_state` for Income Tax (`ui/eproceedings.py`), so the two workspaces
behave the same way and a user who reopens a case by hand is not overruled by
the next refresh.

`gst_case_state` is a **separate key** from `eproc_case_state`: GST ids
(`<client key>:<index>`) and IT ids (PAN-shaped case ids) would collide, and the
IT adapter would misread GST entries as IT cases.

### 2. One model, two consumers

`ui/gst_proceedings_model.py` is the single source of case data. Both the GST
workspace and the GST litigation adapter read the same `GstCase`: `case_open`,
chains, timeline entries, limitation rows and KPI keys. The adapter does not
re-derive status or limitation maths, so a case cannot disagree with itself
between the workspace and the hub.

### 3. Scheme 2 for `_meta.json` and the litigation store

- GST `_meta.json` schema 2 keeps `ref_id`, `case_id` and `app_def_id` strictly
  apart. Schema-1 files (written by the buggy fallback that copied the reference
  into the case id) are read by the model, which suppresses the fake id instead
  of rewriting the file. The next download run rewrites the entry, and
  `notice_key` is untouched, so nothing is re-downloaded on upgrade.
- The litigation store moves to schema 2 to hold a per-case **action history**
  (`{ts, action, label}`, capped at 200 per case). Migration is a default in
  `_normalise`; schema-1 vaults load untouched and only change shape on the next
  write.

### 4. Limitation dates are computed guidance, not a legal opinion

GST limitation clocks (reply due, s.73(1)/74(1), s.73(10)/74(10), s.107(1),
s.112(1)) are computed from the dates the portal supplies. Every screen that
shows them prints "Computed guidance, not legal advice.", and each row carries
the `basis` text describing how the date was reached. When the input date cannot
be parsed, the row is shown as information only rather than guessing a deadline.

### 5. Dates normalise in the model, never in the parser

The parser (`automation/gst/notices.py`) archives portal text verbatim: it is the
record of what the portal said, and `notice_key` uses it for incremental
detection. Display normalisation (`DD-Mon-YYYY`) happens in the model, exposed as
`display_issued` / `display_due`, so widgets never parse dates. Unparseable
placeholders such as `As Applicable*` display blank while remaining available as
raw text for tooltips and exports.

### 6. Deleting a client quarantines, it does not destroy

Deleting a client now removes their litigation matters and fees, case/document/
hearing notes, GST and Income Tax proceeding flags, download and run history,
log entries and auto-fetch queue references. Their **folder is moved** to
`<root>/_Deleted Clients/<KEY>-<Name>-<YYYYMMDD-HHMMSS>/`; erasing it is an
explicit, twice-confirmed opt-in in the shared confirmation window. Matching is
boundary-based (`PAN-`, `gst:KEY:`) so a sibling client whose key merely starts
with the same characters is never touched, symlinks are refused, and a failed
move is reported while the folder stays where it is.

One orchestration function (`core.client_delete.delete_clients`) serves all three
delete paths (row menu, bulk selection, Client Master) and saves the vault once
per batch.

### 7. B-134 — order stays open, related notices close

When an order is received, every notice/reply in the same chain that is dated
on or before the order closes. The order itself keeps status `Open`, even when
the portal reports the case closed, because an appeal may still be filed. This
applies to GST and Income Tax.

GST chains use the real `case_id`, or for registration-cancellation (`CNREG`)
rows the shared ARN in the attachment filenames, because those rows often have
no shared case id and different references. A generic form code alone is never
used as a chain key. Manual close/reopen remains the final word.

## Consequences

- Two writers to `gst_case_state` (the GST workspace and the litigation store),
  last write wins — the rule Income Tax already lives with.
- Old `_meta.json` files keep showing no Case ID until the next GST download run
  refreshes them; nothing else about them changes.
- Limitation rows can be absent for old records with no parseable dates; the
  Limitations tab then says so rather than inventing dates.
- Quarantined folders accumulate until the user removes them; the delete
  confirmation shows the destination path each time.

## Amendment — F-133 (2026-12-01)

Issue [#133](https://github.com/dkbholusaria/AayDocCapio/issues/133). Three
gaps found after the live-portal check, with the decisions taken:

### A1. The case-folder date wins over the portal's placeholder

Decision 5 still holds: the parser archives the portal's text verbatim, so a
case-task row keeps `due_date: "As Applicable*"`. What was missing is that the
case folder for that row carries real dates (`sdtls.dtscn.replyDuedt`,
`pymtDuedt`, `sdtls.dtorder.duedt`). Those are now persisted alongside the row
(`reply_due_date`, `payment_due_date`, `hearing_date`, `order_date`, tax
period) and used as the fallback for the due date, so a real date is never
replaced by a blank and a notice no longer stays "Open" for ever.

### A2. An appeal is a separate portal case — link it, do not hope it shares an id

Live check: an appeal has its own `caseId` *and* its own ARN; the only link to
the order it challenges is `appItem.itemJson.orddtl.ordnum`, which equals the
appealed order's reference. Grouping by case id alone left the appeal in a
separate proceeding for ever. Chains are now built with an alias step:
appeal chain key → the chain key of the order whose `ref_id` matches the
appealed order number. A filed appeal closes that order (B-134 keeps it open
only while no appeal exists) and keeps the whole history in one chain.

### A3. Section 107 is strictly three months

The earlier implementation counted three months plus the one-month
condonation. Per the reporting decision for F-133, the condonation month is
**not** counted: 3 months from the order's date, no appeal by then → the order
is `Urgent overdue` (still open). This is deliberately stricter than the
statute allows and must be revisited if a condonation-aware view is wanted.

Consequently the s.107 clock is attached to **demand orders** (the appealable
order), and s.112 to the **appeal order** — the previous code gated both on the
appeal order, so a plain DRC-07 order never got its first-appeal clock.

### A4. New status words

`Urgent overdue` is added to the case status vocabulary and the status filter:
an open demand order whose s.107 window has closed with no appeal. An open
appeal and a scheduled hearing are never marked overdue.

## Amendment — F-133 bulk actions (2026-12-01)

Issue [#133](https://github.com/dkbholusaria/AayDocCapio/issues/133). One row at
a time left a proceeding half-done.

### A5. Selection is chain-level, not row-level

A checkbox stands for a whole proceeding chain, and ticking one row ticks its
siblings: acting on a notice and leaving its order behind is the bug being
fixed, and a chain whose rows disagreed about being open would read as two
cases in the table, the KPIs and the litigation hub.

### A6. One batch write and one refresh per action

The single-case path writes and refreshes on every call; a bulk action computes
targets first, then persists the batch once and refreshes once.

### A7. Eligibility has a single source

`ui/gst_bulk_actions.py` decides which rows an action may change. Both the
button state and the executed targets read it, so a disabled button cannot be
out of step with what would run, and the rules test without Qt or a vault.

### A8. "Mark replied" applies to open, unreplied notices only

Orders are excluded (there is no reply to file), as are rows already replied or
closed. Close reaches open rows only; reopen, closed rows only.
