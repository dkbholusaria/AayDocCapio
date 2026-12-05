# Changelog

All notable changes to AayDocCapio are documented here.

## [Unreleased]

### New Features

#### CESTAT case status in the Litigation hub (F-59, #59)
- **CESTAT cases now sit beside ITAT and GSTAT in the Litigation hub** — save a case once and the hub keeps its parties, bench, stage and next hearing date
- **Two ways to find a case** — by Diary No, or by Case No with its case type (Customs, Excise, Service Tax, Anti-dumping or Central Sale Tax)
- **All nine CESTAT benches** — Delhi, Chandigarh, Mumbai, Ahmedabad, Bangalore, Allahabad, Kolkata, Chennai and Hyderabad
- **The portal's captcha is handled for you** — a search needs no captcha input on the portal's normal path; when the portal does refuse a search, the app reads the image itself, refuses codes it is unsure of, refreshes the image and tries again a few times before saying plainly that it could not read it
- **Next hearing date reaches the Dashboard and Calendar** — it appears as a case date and as a calendar event like any other tribunal date
- **"Not listed yet" when there is no date** — newly filed matters with no hearing yet still show their parties, bench and status, and only get a calendar entry once a hearing is listed
- **Close or reopen a case yourself** — your choice is kept through later refreshes and restarts, so a case you closed does not quietly reopen
- **Scheduled refresh you can switch off** — a CESTAT next hearing dates toggle in Auto-Fetch settings turns the background refresh on or off, alongside the ITAT and GSTAT ones
- **A note on the portal's quirks** in `Documentation/cestat-case-status.md`

#### e-Proceedings: "Of Other PAN/TAN" role and response history (F-54, #54)
- **Both portal roles are synced in one run** — the client's own proceedings and the proceedings of every client the login represents ("Of Other PAN/TAN")
- **Other-PAN notices are filed under their real client** — saved in `e-Proceedings/of-other-pan/<PAN>-<client>/`, with the PAN and name recorded in the proceeding metadata, and shown as that client's cases in the e-Proceedings workspace (matched to the vault when the client is there)
- **Every page of the list is read**, not just the first ten proceedings
- **Response history per notice** — response due date, whether a reply was filed and when, plus each reply's remarks, Full/Partial type, who filed it, its attachments and acknowledgement
- **DIN recorded** — the portal's ITBA document reference number is kept and shown in the document viewer
- **Incremental** — a repeat run downloads nothing and reports "Up to date"; a previously downloaded replied notice is re-read once, without re-downloading files, to fill in its submission date

#### Backup and restore (F-19, #19)
- **A new Backup & Restore section in Settings** — shows the last backup, its result, the next scheduled run, where backups are kept and how much of the maximum size is used
- **One-click full backup** to a folder of your choice; later backups are incremental and only carry what changed
- **Scheduled backups** — daily, weekly, every N days or every N hours, with a run time, active weekdays, a full-backup interval, and a missed run caught up on the next launch
- **A maximum backup size and retention** — keep the last few backup sets and drop old ones; the newest backup and everything needed to restore it are never deleted
- **Purge old backups** shows exactly what will be deleted and asks first
- **Restore wizard** — pick a backup folder or file, see each snapshot's date, clients and documents, validate it, then restore everything, settings and clients only, or documents only
- **Safe by design** — failures, cancels and a full disk never replace the last good backup, a lock prevents two backups at once, and restore goes through a staging copy with an automatic pre-restore safety backup
- **Optional password protection** — off by default; the password is never saved
- **Backup guide** in `Documentation/BACKUP_RESTORE.md` and the format in `Documentation/data_dictionary.md`

#### Sortable column headers, Litigation dashboard first (F-47, #47)
- **Click any column header to sort** — click again to reverse it, and the arrow shows the active column and direction
- **The Litigation dashboard sorts first** — by Module, Client, Type, Issued, Reply due, Status, Urgency or Case, with the side pane following the selected case
- **Sorting never separates a row from its widgets** — tick boxes, buttons and inline editors stay with their client because the records are sorted and the rows rebuilt, and the chosen sort survives filtering and search
- **Also covered** — GSTAT and ITAT cases, litigation matters fees, GST proceedings, challan viewer, log history, the main clients table, Home downloads, the client picker and Download TDS challans; the remaining dialog tables are being completed
- **Live progress tables stay unsorted** — batch, challan-generation and return-status progress rows are job slots filled by position, so reordering would detach a status update from its job

#### GST e-Proceedings and Litigation catch up with Income Tax (B-40, #40)
- **GST cases now behave like Income Tax cases** — related notices, orders and appeals are grouped into one proceeding, with an open/closed lifecycle you control
- **Close or reopen a GST case** — your choice is remembered across refreshes and app restarts; a closed case shows a CASE CLOSED badge, a reopened one says so
- **Four tabs on every GST case** — Overview, Case Timeline, Appeals & Orders and Limitations
- **Timeline of the case** — every notice, reply, order and appeal in the order they happened, each one openable
- **Limitation and appeal clocks** — reply due, demand-order limitation, first appeal, Tribunal appeal, each with the rule it comes from and a "computed guidance, not legal advice" note
- **Thirteen KPI cards, all clickable** — every card filters the list to exactly what it counts, including fresh notices, due within 7 and 15 days, under appeal, closed by order, remanded, overdue limitations and total demand
- **Rich case detail** — attachment mix, linked cases in the same proceeding, hearing and adjournment dates and the next deadline at a glance
- **Copy Case ID, open the folder, and export the table to Excel-friendly CSV**
- **The Litigation hub now shows Issued and Reply-due dates** for every case, a per-case timeline and a log of what was done on it (closed, reopened, replied, linked, hearings)
- **GST cases open from the hub** — double-click jumps straight to the GST Proceedings screen with that case selected
- **Income Tax and GST counts side by side** in the hub, plus how many cases are under appeal and how many matters each client has

#### Deleting a client now cleans everything up (B-40, #40)
- **No more leftovers after deleting a client** — their litigation matters and fees, case and document notes, hearing dates, GST and Income Tax proceeding records, download and run history are all removed
- **The client's document folder is moved, not destroyed** — it goes to a `_Deleted Clients` folder inside your documents folder, so nothing is lost by accident; a permanent erase is a separate, twice-confirmed option
- **One confirmation window for every delete path** — the row menu, the bulk delete and Client Master all show exactly what will be removed before anything happens
- **Open screens refresh themselves** after a delete

#### GST dates and Case IDs are now correct (B-40, #40)
- **The Due Date column is no longer read as the Issued date** — both now come from the right column, and when two date columns appear one is no longer silently dropped
- **Dates written as "17 Nov 2025" are understood** — they show in the same 17-Nov-2025 style as Income Tax, and case status (open / overdue) is correct as a result
- **Placeholders such as "As Applicable*" no longer appear as dates**
- **Reference and Case ID can never both show the same number** — an old Case ID that was really a copy of the Reference is no longer shown, the portal's real case number is kept, and the application ID has its own label

#### GST appeal chain, folder due dates and the strict 3-month appeal window (F-133, #133)
- **Due dates no longer go missing** — when the portal's case list only says "As Applicable*", the real reply/payment due date recorded inside that case's folder is used instead, so those notices now show their date and become overdue at the right time
- **An appeal now belongs to the order it challenges** — the appeal is a separate portal case, so it used to sit in its own group forever; it is now linked back to the order, one proceeding shows the whole chain, and the order closes with the appeal noted
- **First appeal window is strictly 3 months** — as decided for this fix, the extra one-month condonation is not counted; an order whose 3 months pass with no appeal is shown as Urgent overdue (still open, just flagged)
- **The second appeal (Tribunal) clock starts from the appeal order** — 3 months, and it shows as overdue once that window closes
- **An open appeal is never overdue**, and neither is a hearing

#### Bulk close, reopen and mark replied on GST cases (F-133, #133)
- **Tick cases on the GST Proceedings list** — every row has a checkbox, and select-all takes exactly what the current search and filters are showing
- **One tick covers the whole proceeding** — ticking a notice also ticks its order and appeal, so a chain can no longer be half-closed
- **Close, Reopen or Mark replied in one action** — the change is saved once and a single message says how many cases it touched
- **Buttons only light up when they would change something** — Close for open cases, Reopen for closed ones, Mark replied for open notices still waiting on a reply

#### GST portal login with captcha solving (F-21)
- **Automated GST portal login** — a Playwright-based async login that reads the portal's login captcha and signs in, matching the existing ITD automation conventions
- **Confident captcha reading** — four independent readers (a local CNN via `onnxruntime`, ddddocr at two thresholds, and a multi-render ddddocr vote) with conservative submit rules; unsure reads are refreshed rather than guessed
- **Bundled model** — a compact 6-head CNN (≈1.68M params) trained on synthetic data covering the three observed captcha styles plus captchas harvested from accepted live logins; PyTorch is a dev-only dependency, runtime uses `onnxruntime`
- **Robust retries** — up to six refreshes until confident, credential fields are refilled when the portal clears them after a rejected captcha, and the verdict is read from the portal's error text
- Synthetic generator, trainer and ONNX exporter are included for reproducibility, with an ADR and model card

#### GST credentials per client (F-20)
- **Optional GST Username + GST Password on each client** in the Add/Edit Client modal, each with its own show/hide toggle; stored Fernet-encrypted in the vault alongside the ITD password
- **Import/export support** — vault add/update, CSV/Excel import, export and the import template gain optional GST columns; existing files without them import exactly as before
- **Legacy records keep working** — clients with no GST credentials are unchanged

#### Dark mode, accessibility, and customizable keyboard shortcuts (F-17, #101)
- **Dark mode across the whole app** — the saved theme is applied before the UI is built and pages are rebuilt when it changes, so there are no light cards or unreadable text left over; "Follow system theme" is supported too
- **Accessibility improvements** — WCAG AA contrast checks, visible focus styles, accessible widget names, and white check marks in the dark palette
- **Customizable keyboard shortcuts** — a shortcut registry with sensible defaults, menu hints, and a Settings/Help editor that blocks conflicting or unsafe keys and saves your choices to the vault
- **Theme-invariant log colours** — Live Logs now use theme tokens instead of hardcoded hex colours

#### Faster repeat downloads — skip files that are already saved (F-14, #14)
- **Every document type now checks the client folder before contacting the portal** — if a file is already saved (and not empty), that download is skipped. This is the same "diff fetch" behaviour e-Proceedings has had since F-2, extended to Form 26AS, Form 168, Filed Returns (Form/Receipt/JSON/Intimation), Tax Challans and AIS/TIS
- **Re-running a batch for an already-downloaded client is now fast** — no portal clicks, no re-waiting for the same PDF to generate, no repeated PDF unlocking
- **Partial downloads are handled per file** — e.g. if the 26AS PDF is present but the TXT is missing, only the TXT is fetched; the same applies to Form 168's PDF/Excel/TXT and each Filed Return artifact
- **Status text distinguishes "already present" from "downloaded"** — e.g. "✅ 26AS — Already present (PDF + TXT)", "✅ Filed Returns — Up to date (N file(s) already present)"

To force a fresh copy of a document, delete that file from the client folder and download again.

#### Scheduled e-Proceedings auto-fetch (F-13)
- **Optional background sync** — a Settings switch keeps e-Proceedings up to date automatically at a chosen time on chosen days; it is off by default
- **You decide the workload** — set clients per day (1–500), then either continue every day or spread the work across 1–3 days, split by client count or by group; cases can also rotate so the same clients are not always fetched first
- **IP-protection pacing** — adjustable cooldowns between clients and between documents, random extra delay, a per-run time budget, timeout retries, and a longer back-off if the portal signals a rate limit
- **Password-change protection** — if the portal rejects a saved password, that client is marked "Password needs update", you are notified, and auto-fetch skips the client until the password is changed
- **Full control while it runs** — a progress window with Skip current, Skip future, Pause/Resume, Restart and Stop; the remaining queue is saved so a restart or crash resumes where it left off

#### View saved challans (F-12)
- **New "View Challans" window** under E-Pay Tax (also on the Income Tax E-Pay Tax tab and the TDS hub) — see every challan already generated (Unpaid) or downloaded (Paid) in an earlier session, without logging in or fetching anything again
- **Filter by client, Paid / Unpaid, and year**, or search by filename/CRN; the list shows the client, year, type, date and size
- **Double-click a row to open the challan PDF/PNG, or use Open Folder** to jump to the exact folder it is saved in
- Recognises older folder names too, so files saved by previous app versions still appear

#### e-Proceedings Documents (F-60)
- **Download every e-Proceedings document for a client in one pass** — all notices, letters and orders the department issued (via each notice's "Notice/Letter Pdf"), plus the client's own submitted responses: their attachments ("View Response") and acknowledgements. PDFs are not password-protected; any owner-encrypted client-uploaded attachments are unlocked automatically
- **Everything is organized per proceeding** — files land in `e-Proceedings/<NN>-<Proceeding Name>/notice-…/response-…/` folders inside the client's year folder, keeping portal filenames
- **A new "e-Proceedings Documents" checkbox** in the Download picker and the inline Download Documents tab, alongside the other document types; e-Proceedings is not year-scoped (the portal itself often shows "Assessment Year: Not Available"), so the result is recorded against every selected year
- **A new "View e-Proceedings" window** (Tools menu, or right-click a client in the grid) — browse proceedings with file counts and sizes, see each file tagged as Notice or Response, and open any file or the whole proceeding folder with a double-click
- **Clear per-client outcomes** — "✅ Downloaded (n file(s))", "⬜ No e-Proceedings found" when the portal shows no records, and partial-failure warnings instead of silent gaps
- **Incremental sync (F-2)** — repeat downloads no longer re-fetch everything. Each sync compares the portal's notices with what's already saved (by reference ID and issue date) and downloads **only new or changed documents**; a run with nothing new finishes with "✅ e-Proceedings — Up to date (N unchanged)" and creates no duplicates

### Bug Fixes

#### A damaged data file no longer stops the app from opening (#62)
- **A vault entry that is not a client object is skipped**, so one bad `null` or string in `tax_vault.json` no longer aborts startup
- **A missing `label` in `assessment_years.json` is rebuilt from its year**, and entries that cannot be repaired are skipped instead of crashing the Settings bar or Manage Years dialog
- **An unreadable vault is preserved** as `tax_vault.json.corrupt-YYYYMMDD-HHMMSS` instead of later being overwritten with an empty one
- **The vault is written atomically**, so an interrupted save cannot leave a half-written file

#### A missing Python package no longer crashes startup (#55)
- **A plain message replaces the raw traceback** when PyQt6 or Playwright is not installed, with the exact command to fix it (`python -m pip install -r requirements.txt`)
- **A hub that fails to build can no longer take the whole window down** — Litigation, Income Tax and GST error notes are now ignored until the Activity Log panel exists, instead of crashing the startup sequence
- **Calendar sync problems only disable the calendar line** in Settings instead of aborting the Settings page; the reason goes to the Activity Log
- **Windows gets the same message in a dialog**, and Linux/macOS get it on the terminal, so a missing package is never silent

#### 26AS conversion and User Manual work on Python 3.10/3.11 (#56)
- **Two source files no longer use a backslash inside an f-string expression** — that syntax only became legal in Python 3.12, so Python 3.10/3.11 raised `SyntaxError: f-string expression part cannot include a backslash`
- **Tools → Convert 26AS TXT → Excel + HTML now runs** on those versions instead of silently doing nothing
- **Help → User Manual now opens** on those versions instead of failing at the import

#### "Add ITAT Case" opens the form again
- **Fixed the button doing nothing** — pressing **Add ITAT Case** on the Litigation hub's ITAT tab failed before the form could appear, because the Save/Cancel row used a part of the window toolkit that the screen's file never loaded; it is now loaded
- **Saving works end to end** — the form opens with Bench, Appeal Type, Appeal Number and Year, Save adds the case to the list straight away, and Cancel closes without adding anything
- **A guard test now catches this whole class of bug** — `tests/test_itat_add_case.py` fails the build if any screen uses a toolkit widget it has not loaded, and also opens the Add dialog and saves through it, so a silent button cannot slip back in

#### Activity Log shows the time again (#58)
- **The log parser now accepts the full date-time stamp** written to `app.log`, so each line again shows its time and the message keeps its own colour
- **Older time-only log lines still parse** for anyone with an existing log file

#### e-Proceedings keeps going when one order popup stays open (#135)
- **Fixed a sync stopping with "could not open" and downloading nothing** after a closed proceeding's **Download Closure Order** popup failed to show its Download button: that popup's backdrop stayed over the list and blocked the next proceeding's button, so the run gave up on the whole client
- **The order popup is now given time to render** instead of being checked once — slow portal loads no longer count as "the popup never opened"
- **A popup that cannot be closed is removed safely** before moving on, and the next proceeding is opened with a retry and a direct fallback click
- **A proceeding that still cannot be opened keeps the documents already downloaded for it**, and an empty order popup no longer records an order that points at an empty folder

#### Adding a GST-only or TDS-only client no longer overwrites the previous one (#52)
- **Every new GST-only or TDS-only client now gets its own entry** — clients with no PAN were being matched to each other, so a second such client replaced the first, taking its login, password, group and email with it
- **A GST or TDS login that is already in use is now refused with a clear message** naming the client that owns it, instead of silently taking the login over; editing a client keeps its own login
- **A PAN / TAN that already belongs to a client is never silently re-pointed** — saving the same PAN / TAN with a *different* GST or TDS login is refused and points to Edit Client, while re-saving the same client (same PAN / TAN and same login) still just updates it
- **Saving a client with a login box left empty keeps the login already stored** instead of wiping it
- **Bulk import follows the same rule** — two different GST-only or TDS-only rows in one file are now both added (previously the second was reported as an "update" and replaced the first), and a row whose login already exists is listed as an error for that row only

#### Real client details removed from the codebase, docs and examples (#25)
- **All examples, placeholders, sample mockups, tests and docs now use clearly fake data** — no real client name, username, company name, TAN, PAN, GSTIN, email or password appears anywhere in the repository or its history going forward
- **Approved placeholders are standardised** — names `Sample Client` / `Sample Pvt Ltd` / `Test User`, PAN `AABCP1234F`, TAN `ABCD12345E`, GST username `GSTLOGIN01`, email `client@example.com`, and only obvious test passwords such as `testpass`
- **A guard test now blocks regressions** — `test_no_real_identifiers.py` fails the build if a known real identifier or a non-placeholder PAN/TAN value is committed
- **Contributor rule added** — `AGENT.md` now forbids using a real client's details as an example in code, docs, tests, CHANGELOG, commit messages or PR text
- Leaked details previously posted in an upstream pull-request discussion were also redacted

#### Starting an ITR Processing Status check no longer crashes the app (F-67)
- **Fixed the app closing as soon as a Return Status check was started** — the progress dialog referenced Pause/Restart/Skip-Future handlers that only exist on the challan-generation dialog; in PyQt6 the resulting `AttributeError` inside the signal slot aborted the process. The unused buttons are removed, so status checks run normally

#### Auto-fetch password warning shown in client grid (#13)
- **Clients whose saved portal password was rejected now show a warning directly in the main client grid**, instead of only in the scheduled auto-fetch status — so you can spot a password that needs updating without opening the auto-fetch window

#### Download Documents tab can now pick the year and run (B-1)
- **Fixed downloads started from Income Tax ▸ Download Documents always being blocked** with "Please select at least one Assessment / Tax Year" — that tab had no year selector of its own, and the only one in the app lives on the Home screen, which isn't visible from the Income Tax hub
- **The tab now has its own Assessment / Tax Year selector**, with the same multi-year picking and ⚙ Manage Years shortcut as Home; the two stay in step both ways, so a year chosen in either place applies everywhere
- **The year selector is greyed out while a batch is running**, like the Home one already was

## [2.4.6] — 2026-09-22

### New Features

#### Form 168 downloads get their own folder
- Form 168 (Form 26AS's replacement for TY 2026-27 onward) now saves into its own "168" folder instead of sharing the "26AS" folder with real Form 26AS downloads — old installs migrate automatically
- Mail Docs to Clients now shows a "Documents" column listing exactly which document types will be attached for each client, instead of just a bare file count
- The Live Logs panel at the bottom of the main window can now be collapsed to reclaim screen space, with the choice remembered next time you open the app

### Improvements
- Tax Challans are now organized into separate "Paid" and "Payable" folders, with old installs' folders migrated automatically — including very old installs that still had a flat "Challans" folder from before this
- Generated (not-yet-paid) challan filenames now carry the same Assessment/Tax Year prefix as every other document, and a readable payment-type name instead of an internal code
- The Generate Tax Challans screen now shows exactly where files will be saved before you click Generate
- "Challan (Paid)" and "Challan (Payable)" are now separate checkboxes in Email Settings, since they serve different purposes
- Mail Docs to Clients' file count now reflects the currently selected email template, instead of always showing every document regardless of which ones that template would actually attach
- The Email and Files columns in Mail Docs to Clients can now be resized like every other column

### Bug Fixes
- Fixed Form 26AS conversion coming back with a blank header (including missing addresses) when the ITD portal's export format changed
- Fixed AIS incorrectly showing "still generating — try again" when it had, in fact, already downloaded successfully earlier in the same run
- Fixed Tax Challans sometimes not being found when downloading, due to a year-format mismatch between the app and the portal
- Fixed a crash when generating a challan for a bank reached via the "Other Bank" option
- Fixed Form 168 PDF, Excel, and TXT downloads sometimes saving under the wrong file — a PDF that was actually Excel content, or an Excel file that was actually the raw text data — so the files wouldn't open
- Fixed the "Section" column coming back blank in converted Form 168 reports

---

## [2.4.1] — 2026-09-07

### New Features

#### ITR Processing Status Tracker (F-67)
- **Log in and check where each client's return actually stands** — Pending e-Verification, Successfully e-Verified, Under Processing, Processed, Processed with Refund/Demand Due, etc. — shown exactly as the ITD portal's own status timeline shows it, plus the portal's own date for that status
- **A new "Return Status" window** — filter by client name/PAN and by Assessment Year, select clients, and "Update Selected" to re-check them live from the portal; "All Years" is a browse-only view across everything ever checked
- **Status is automatically kept fresh by ordinary Downloads runs too** — a Filed Returns download batch already opens the exact page needed for this, so it now records the current status as a side effect, no separate check required
- **New "Return Status" menu** with "Check Processing Status…"

#### Client Groups (F-11)
- **Group clients together** — e.g. by family or firm ("Bholusaria Family", "Goyal Family") — one group per client
- **Manage Groups window** — a two-panel view: pick a group to see and edit exactly who's in it (add/remove with a click), plus rename/delete a group and create new ones ahead of assigning anyone
- **Filter by Group** in the main client grid and the Return Status window, alongside a new visible Group column in the grid
- **Client Master import template** gained a dedicated Groups sheet with a dropdown-validated Group column, so bulk-importing clients into their groups works the same way as everything else in the template

### Improvements
- **A branded splash screen** now shows while the app starts up, with a pulsing glow and fade transitions
- Manage Groups' group list supports Up/Down arrow-key navigation

### Bug Fixes
- Fixed the ITR status timeline being read newest-item-last instead of newest-item-first, which could report a client's return as still "Pending for e-Verification" when it had actually already been fully processed
- Fixed the splash screen sometimes vanishing almost instantly on a fast startup

---

## [2.3.7] — 2026-09-03

### Improvements

#### Tax Challan Import Template (F-64)
- **Branded, plain-English Instructions sheet** — every column explained in a proper banner + table layout, matching the branding on every other generated report
- **Bank / Sub-Mode and Drawn on Bank grey out and block entries that don't apply** — pick a Payment Mode that doesn't need one and the cell greys out; typing a value in anyway is rejected instead of silently accepted
- **Challans sheet is now a real Excel table** — banded rows, filter arrows, a frozen header row, and pre-sized for 50 rows so you can start typing a real batch straight away instead of resizing the table first
- **CSV export/template now includes the instructions too**, as a plain-text file alongside the CSV
- **Generate Tax Challans table shows Payment Mode and Bank / Sub-Mode as separate columns**, instead of one combined column that wrapped and truncated longer mode names
- **New "Download Import Template" entry under the E-Pay Tax menu** — get the blank template directly, without opening the full Generate Tax Challans dialog first

### Bug Fixes
- **Company/Corporate PAN clients** — the "Corporation Tax" tile (shown instead of "Income Tax" for these PANs) is now recognized correctly
- **RTGS/NEFT rows no longer hang** waiting for a bank selection — RTGS/NEFT never has one on the portal
- **e-Pay Tax navigation no longer locks onto a stale page heading** on a second or third navigation within the same run, which could time out the whole client
- **Import no longer defaults a blank Bank / Sub-Mode to "Cheque"** for modes where Cheque isn't actually valid (e.g. Net Banking) — it's now left blank and the row is flagged instead
- **A Bank / Sub-Mode or Drawn on Bank value that doesn't match the row's Payment Mode is now flagged** instead of silently accepted — including a stale value left over after changing Payment Mode on an already-filled row
- **The manual Add/Edit Row dialog can no longer save a row with an invalid or missing Bank / Sub-Mode or Drawn on Bank** — it now blocks with a clear message, matching the checks already applied on import

---

## [2.3.0] — 2026-09-02

### New Features

#### Bulk Tax Challan Generation (F-64)
- **Generate real tax challans for many clients in one run** — AayDocCapio's first *active* feature: fills and submits the ITD e-Pay Tax "New Payment" wizard for Advance Tax or Self-Assessment Tax across a batch of clients, stopping at "Pay Later" (never "Pay Now") so a real CRN is generated without touching net banking, OTP, or any bank redirect
- **Tax Type is decided automatically** — pick a Financial Year once for the whole run; the app works out whether that year takes Advance Tax (100) or Self-Assessment Tax (300) from the app's own year list, never a field you fill in yourself
- **All 5 real payment modes supported** — Net Banking, Debit Card, Pay at Bank Counter (Cash/Cheque/Demand Draft), RTGS/NEFT, and Payment Gateway, each with its own confirmed bank list; downloads the real Challan Form or Mandate Form PDF where the portal offers one, and a confirmation-page screenshot otherwise
- **Bulk entry via manual rows or Excel/CSV import** — add clients one at a time or import a spreadsheet, with an importable template and export for saving a work-in-progress batch
- **End-of-run Excel summary** — one row per client with CRN, amounts, valid-till date, payment mode, and status, so a batch can be reviewed at a glance afterward
- **New "🧾 E-Pay Tax" toolbar button and menu** — a dedicated entry point alongside the existing Downloads button

### Improvements
- **Artifact filenames and folders now carry an AY/TY prefix** (e.g. `AY2025_26`) instead of a bare Financial Year, so challans for different years in the same output folder never collide or get misread
- **Download/Run toolbar button renamed to a consistent "Downloads" label** across all its states (idle, running, idle-after-run)

---

## [2.1.0] — 2026-08-26

### New Features

#### Multi-Year Download (F-14)
- **Select several Assessment/Tax Years at once** — the AY/TY dropdown is now a multi-select checklist; check any combination of years and every selected client downloads all of them in one run, no need to repeat the batch per year
- **Efficient per-document-type execution** — for each client, the app downloads one document type across every selected year before moving to the next (e.g. all years' Filed Returns, then all years' 26AS), so it logs in and navigates to each portal once per client instead of once per year
- **Progress dialog shows every client/year combination** — one row per client per year, with a dedicated Year column, so you can see exactly which year of which client is downloading or has failed
- **Run History supports multiple years per client** — the "View Log" dialog now has a year selector when a client has history for more than one year, instead of only ever showing one year's history

### Improvements
- **Download Documents dialog starts with nothing pre-checked** — previously 26AS/Form 168 was checked by default; you now choose explicitly every time
- **Duplicate ITR folders auto-merge** — Filed Returns subfolders from the old naming (`Original-31032017`) automatically migrate into the new naming (`Original-31032017-<acknowledgement number>`) the next time that filing is downloaded, instead of creating a second folder

### Bug Fixes
- **"Income Tax Returns" navigation could time out even on a fresh login** — a step in opening the e-File menu had no retry, so an occasional slow page render could fail the whole download even for a client running first and alone; it now retries the same way the rest of the navigation already did

---

## [2.0.0] — 2026-08-10

### New Features

#### Filed Returns & Intimation Orders Download (F-56)
- **Filed Returns download** — full end-to-end download of filed ITR Form, Receipt (or ITR-V if not yet e-verified), JSON, and any Intimation Order(s) for a client's Assessment Year, straight from the e-Filing portal's "View Filed Returns" screen
- **Filing Scope option** — choose **All filings for the year** (downloads every Original/Revised/Rectification/Updated filing found, each in its own subfolder) or **Latest filing only** (downloads whichever was filed most recently by date, regardless of type)
- **Per-filing subfolders** — files organized as `Filing Type-Filing Date-Acknowledgement Number` under `ITR Returns/` and `Intimation Orders/`, so an Original and a later Revised filing for the same year never collide

#### Unified Download Picker (F-56)
- **Multi-select batch runs** — the old per-document menu items are replaced by a single **Download** button opening a checkbox picker: 26AS/Form 168, AIS + TIS, Download Previously Requested AIS, and ITR Return + Intimation Orders can now all be selected together and run in one batch, one client at a time
- **Per-document-type grid status** — the "Last Download Status" column now shows one glyph summarizing the worst outcome across every document type run for a client/year, with a hover tooltip breaking down the individual status per document type
- **Mail template support for ITR documents** — named email templates can now independently include ITR Form, ITR Receipt, ITR-V, and Intimation Order attachments alongside the existing 26AS/AIS/TIS options

### Improvements
- **AIS activity-history check no longer blocks** — "Download Previously Requested AIS" now checks once and reports "still generating, try again later" instead of polling for up to 10 minutes
- **Automatic failure diagnostics** — portal navigation failures now save a screenshot and page snapshot automatically for faster troubleshooting, without needing to reproduce the issue live

### Bug Fixes
- **Retry queue now covers every selected document type** — a transient failure during a multi-document batch previously could retry only 26AS/AIS and silently skip a failed Filed Returns download; retries now cover whatever was selected
- **26AS/Form 168 retry used the wrong form** — the retry pass for a failed download always re-tried Form 26AS even for Tax Year 2026-27 clients who needed Form 168; it now picks the correct form the same way the main run does

---

## [1.9.2] — 2026-08-01

### Bug Fixes
- **Form 168 downloaded as old Form 26AS on some installs** — which form to fetch was read from a `form_type` field written into `assessment_years.json`; an install upgrading from a pre-1.9.0 version kept its original copy of that file forever, so it silently downloaded Form 26AS for TY 2026-27 instead of the new Form 168, saving it into a correctly-named `TY_2026_27` folder. The form is now derived from the year type (AY vs TY) in code, so it can no longer disagree with an older installed file.
- **New tax years never reached upgraded installs** — the assessment/tax year list file was only ever seeded once on first run and never touched again, so new years or entries added in later releases didn't show up after an upgrade. It's now merged into the user's existing file on every launch, adding anything new while keeping their enabled/disabled choices and any custom years they added.

---

## [1.9.0] — 2026-07-07

### New Features

#### Form 168 Support (F-xx)
- **Form 168 download** — full end-to-end download of Form 168 (Annual Tax Statement under IT Act 2025) from TRACES 2.0 for TY 2026-27 onwards: PDF + ITD native Excel + TXT in one batch run
- **TY folder naming** — TY 2026-27 documents saved in `TY_2026_27` folder (not `AY_2026_27`)
- **Form 168 TXT → Excel/HTML conversion** — `as26_converter.py` extended to correctly parse Form 168 TXT format including new Part X(a), X(b), and XI; handles different header line offsets and part-header patterns
- **Form-aware output labels** — HTML and Excel output correctly shows "Form 168", "TY", and "Tax Year" labels (instead of Form 26AS / AY / Assessment Year) when converting Form 168 files
- **ITD native Excel preserved** — TRACES 2.0 native Excel saved with `-itd.xlsx` suffix alongside the fully-featured converted Excel

---

## [1.8.1] — 2026-06-22

### New Features

#### System Tray (F-35)
- **Hide to Tray** — app hides entirely to Windows system tray when a batch download starts (configurable); no taskbar entry while running in background
- **Tray menu** — right-click tray icon for Restore, Send to Tray, Stop Batch, Quit
- **WinRT toast notifications** — Windows native balloon with app icon on hide and on batch completion
- **Send to Tray button** — progress dialog has a ⬇ Tray button to hide manually mid-batch
- **Auto-restore** — app restores from tray when user clicks tray icon or after batch completes

#### Named Email Templates (F-17 enhancements)
- **Per-template document selection** — each template independently controls which documents (26AS PDF, 26AS Excel, AIS PDF, AIS Excel, TIS PDF) are attached
- **Selective export/import** — choose SMTP settings, individual templates, or both when exporting; SMTP password exported encrypted (portable Fernet)
- **Dynamic Save button** — Cancel button switches to Save & Close only when changes are detected

### Improvements
- **App logo refreshed** — new 1024×1024 RGBA PNG and ICO with full DPI size set (16, 20, 24, 32, 48, 64, 96, 128, 256px)
- **Header logo enlarged** — 106×106px in main header; logo also added to Manage Assessment Years dialog
- **Help Manual updated** — new sections for Run History (11.1), System Tray (10.4), Email Templates (9.4), Export/Import Settings (9.5); logo in hero and sticky nav
- **Tooltips themed** — QToolTip follows light/dark theme (cream tint in light, dark navy in dark)
- **Button order** — Email Settings footer: Cancel left, Save Templates + Save & Close right
- **Screenshots bundled** — Help Manual screenshots now included in compiled .exe/.msi build
- **Main grid status double-click** — double-click Last Download Status column to see full text popup

### Bug Fixes
- **Stopped batch preserves status** — stopping a batch no longer overwrites the last saved download status in the vault
- **Send to Tray menu** — hidden when app is already in tray; shown only when app is visible and batch is running
- **QAction checkable** — fixed `checkable=True` constructor kwarg error in theme menu actions

---

## [1.7.6] — 2026-06-20

### New Features

#### Run History (F-13)
- **View Log** — right-click any client to see the last 20 download statuses per Assessment Year, with timestamps and colour-coded results (green/red/amber)
- **Email events in log** — successful email sends recorded in run history showing which document types were mailed

#### Named Email Templates (F-17)
- **Multiple templates** — create named email templates each with its own subject, body and document type selection (26AS PDF, 26AS Excel, AIS PDF, AIS Excel, TIS)
- **Template picker in Mail Docs** — choose which template to use when sending; doc filtering applied automatically at send time
- **Set as Default** — mark any template as default; Mail Docs pre-selects it on open
- **Copy from existing** — new templates can be created by copying an existing one
- **Legacy migration** — existing subject/body auto-migrated to "Legacy Template" on first run

### Improvements
- **Email Settings redesign** — Templates tab now comes first; SMTP tab opens automatically for first-time users
- **Inline doc-not-found status** — clients with no matching documents for the selected template show "Docs not found" inline instead of a blocking dialog
- **Selected count in status bar** — Mail Docs status bar shows how many clients are currently selected
- **Menu border visibility** — menus now have a distinct border in both light and dark themes
- **Form alignment in Mail Docs** — Template / Folder / Filter rows now pixel-aligned using QFormLayout

---

## [1.7.2] — 2026-06-19

### New Features

#### Auto Update
- **In-app update checks** — Added the auto-update workflow so AayDocCapio can surface newer releases from inside the application.

#### Help Manual
- **Integrated help manual** — Added a detailed in-app help manual with structured navigation for bulk downloads, client management, settings, SMTP/email setup, and update guidance.

### Improvements

#### AIS JSON → Excel Workbook
- **More reliable AIS extraction** — Fixed skipped `l1` transaction rows when `l2` summary data is empty, including SFT purchase rows, and added TCS-specific aliases for amount, tax collected, deposited amount, and receipt/debit dates.
- **General Info sheet refresh** — AIS workbooks now capture Part A assessee fields (PAN, Aadhaar, name, DOB, mobile, email, address) with a 26AS-style header and notes section.
- **Summary sheet navigation** — Summary rows are grouped by Info Code with meaningful subtotal labels such as `Subtotal: Dividend (TDS-194)`, internal links to destination sheets, and no unnecessary grand total.
- **Capital Market (All) polish** — The consolidated capital market sheet now freezes only the first four header rows and adds Excel outline grouping below each SFT-code subtotal.
- **Workbook metadata** — AIS Excel files now include Windows/Office document properties for title, subject, author, keywords, and generated comments.

### Bug Fixes
- **26AS Excel generation fixes** — Fixed minor 26AS Excel generation issues, including summary/detail accuracy and audit-trail polish.
- **SFT-18(Pur) amounts** — `Total Purchase Amount` and `Total Sales Value` now populate correctly in the SFT-18(Pur) sheet.
- **TDS/TCS dates** — 194K and TCS rows now populate date fields from `Date of Receipt/ Debit` when `Date of Payment/Credit` is absent.
- **Summary hyperlink styling** — Summary cells remain internally linked but no longer appear blue and underlined.

---

## [1.6.4] — 2026-06-19

### New Features

#### Help Manual Overhaul & Granular Navigation
- **Expanded Sidebar Navigation** — Redesigned the left sidebar navigator with 37 interactive sections and sub-sections, using nested visual indentation and robust JavaScript Scrollspy tracking.
- **Managing Clients Rebranding** — Rebranded "Client Vault" to "Managing Clients" and grouped the Excel bulk import/export guidelines directly under it.
- **Bulk 26AS & AIS Download Guides** — Added step-by-step guides for initiating bulk downloads, specifically detailing the required toolbar options and dropdown menu items.
- **SMTP Email & Mailing Setup** — Included complete SMTP email configuration instructions (covering provider presets, Google App Passwords, and test connections) alongside document-mailing templates.
- **Settings Sub-sections** — Organized all client and application preferences under dedicated sections for Download Folder, Assessment Years, and Visual Themes.
- **Inbuilt Auto-Update Guidelines** — Added documentation detailing the application's built-in update check on startup and manual update checks via the Help menu.
- **Clean Sticky Navbar** — Replaced links in the top navbar with a simplified sticky header containing the AayDocCapio branding and a "Contact us" link pointing to `deepak.bholusaria.com`.

#### Download History Columns
- **Last Download Time Column** — Added a dedicated column in the main client table to display the timestamp of the last successful download.
- **Persistent Metadata** — Vault file (`tax_vault.json`) now records and populates timestamp details per client per Assessment Year.

### Bug Fixes / Improvements
- **Non-existent PAN detection (B-08)** — Detects "PAN does not exist" or "PAN is not registered" errors immediately after entering the PAN on the ITD portal, failing fast with a clean message instead of timing out on the SAM page.

---

## [1.6.3] — 2026-06-18

### New Features

#### AIS JSON → Excel Conversion
- **Convert AIS JSON → Excel** — pick a single AIS JSON file via Tools → Convert AIS JSON → Excel…; the file is decrypted and converted to a fully-formatted Excel workbook in one pass
- **Per-category sheets** — one sheet per AIS/TIS section (TDS/TCS, Salary, Dividend, Interest, SFT transactions, Demand & Refund, Proceedings, etc.) with flat-table layout, Indian numeric formatting, and per-deductor subtotals
- **Capital Market (All) — consolidated sheet** — aggregates all SFT-17 and SFT-18 capital market sales across every individual category sheet into a single view; live linked formulas auto-compute STCG, LTCG (without indexation), and LTCG (with indexation) including Section 55(2)(ac) grandfathering adjustments for assets acquired before 31-Jan-2018
- **Audit Trail sheet** — per-SFT-code reconciliation of sales consideration and capital gain summaries with formula links back to individual sheets
- **ReadMe — Capital Gains sheet** — plain-English column guide with tax section references (112A, 112, 55(2)(ac)) and indexation-abolition disclaimer (23-Jul-2024)
- **Brand row + decrypted companion** — every workbook includes an assessee name/PAN/FY header row and saves a `_decrypted.json` alongside for audit

---

## [1.5.6] — 2026-06-16

### New Features

#### Email Delivery
- **Mail Docs to Clients dialog** — scan a download folder, match client PANs, select recipients, and send tax documents in bulk. Accessible via the new **Email Docs** button on the main toolbar or Tools → Mail Docs to Clients
- **Batch email with live status** — per-row progress: ⏳ Sending → ✅ Sent / ❌ Failed with friendly SMTP error messages
- **Inline email editing** — type or correct a client's email address directly in the table; saved to vault before sending
- **Numbered document list** — `{documents}` placeholder in email body renders as a numbered HTML list identifying each attached file by type (Form 26AS PDF, Form 26AS Excel, AIS, TIS)
- **"Powered by AayDocCapio"** footer appended automatically to every outgoing email with a clickable link to the download page
- **Session log dividers** — email log now shows `── SESSION STARTED ──` / `── SESSION ENDED ──` separators between app sessions
- **Client name in email log** — every send attempt logs the client name and PAN for easy audit

#### Email Provider Presets
One-click SMTP configuration for all major providers — selecting a tile auto-fills host, port, encryption, and shows provider-specific setup help with clickable links:

| Provider | SMTP Host | Port |
|---|---|---|
| Gmail | smtp.gmail.com | 587 |
| Outlook.com / Hotmail | smtp-mail.outlook.com | 587 |
| Microsoft 365 / Office 365 | smtp.office365.com | 587 |
| Exchange (on-premise) | configurable | 587 |
| Yahoo Mail | smtp.mail.yahoo.com | 587 |
| iCloud Mail | smtp.mail.me.com | 587 |
| Custom / Other | any | any |

#### Rich Text Email Composer
- Font family picker, font size, Bold / Italic / Underline toolbar
- Placeholder chips: `{client_name}`, `{pan}`, `{ay}`, `{firm_name}`, `{documents}`
- CC and BCC fields; BCC added to SMTP envelope but not email headers
- Send Test Email button to verify settings before bulk send

### UI Improvements
- **Download button** — "Run" renamed to "Download" for clarity
- **Email Docs button** — quick-launch on main toolbar (no menu navigation)
- **Exit button** — one-click close on main toolbar with clean session-end logging
- **Mail Docs table** — sortable on all columns, filter bar with one-click clear (×), Select All/None respects active filter, resizable columns
- **Fluency multicolor icons** — all buttons, menus, and context menus across the entire app now have icons
- **Premium help notes** — blue left-bordered info panels with clickable links in Email Settings
- **Dropdown arrow** — visible in dark theme via CSS triangle fallback

### Bug Fixes
- **Batch send silent crash** — `format_map()` crashed on HTML bodies containing CSS `{}` braces; switched to explicit per-placeholder `.replace()` 
- **Mail Docs sorting** — sorting now correctly moves checkboxes, email fields, CC fields, and send status together with the row (previously only text items moved)
- **Checkbox backgrounds** — white flash in Mail Docs table fixed; checkbox container background now matches alternating row color
- **Font combo editable** — `QFontComboBox` no longer accepts typed input (dropdown-only)
- **Qt font warnings** — `qt.text.font.db: OpenType support missing` console spam suppressed via `qInstallMessageHandler`

---

## [1.4.4] — 2026-06-15

### Improvements
- **26AS conversion now runs immediately** after each client's TXT download instead of waiting for the full batch to complete — Excel/HTML files are ready while the next client logs in
- **Dashboard settling improved** — sentinel timeout increased from 20s to 40s; slow accounts that miss the sentinel now get an extra 8s buffer before the nav menu is used, preventing e-File hover timeouts
- **e-File menu hover retry** — full wait+hover cycle retried up to 4 times with a 5s pause and page nudge between attempts if the Angular nav menu isn't interactive yet
- **Portal warm-up before first client** — opens the ITD login page once before the batch loop so the Angular bundle, CDN assets and cookies are preloaded; eliminates the slower first-client load that caused hover timeouts after long idle periods
- **Batch progress dialog shows both AY/TY and FY** — header now reads e.g. `AY 2026-27 (FY 2025-26)` for all modes instead of showing only the AY
- **TIS "no data" detected in ~1.5 s** — previously burned the full 60 s `expect_download` timeout before reading the portal's "no data" banner; now checks inside the download wait and exits immediately

### Bug Fixes
- **Account locked fast-fail** — inline "e-filing account has been locked" error on the PAN screen is now detected immediately, failing fast with a clear message instead of waiting 60s for SAM page
- **Active session dialog handled (B-04)** — "already logged in / active session" portal dialog during login is now detected and auto-dismissed (Continue/Proceed/Yes/OK), allowing login to proceed normally
- **Conversion status not updated in batch dialog** — status column now shows `⏳ Converting to Excel…` during conversion and `✅ 26AS + Excel + HTML` on completion (was stuck at `✅ 26AS Downloaded`)
- **"Open Folder" fails on junctions/SUBST drives** — `_log_open` was silently failing because the main `logging.FileHandler` held an exclusive write lock on `app.log` on Windows, swallowing all diagnostics; diagnostics now written to a separate `open_folder.log`; `_is_reparse_point` upgraded to `ctypes.windll.kernel32.GetFileAttributesW` for reliability under Nuitka/Python 3.14
- **Stale browser object crashes next batch** — if Chrome was closed between batches, `is_connected()` returned True on the stale object but `new_context()` threw `'NoneType' has no attribute 'send'`; browser manager now catches context-creation failures, forces a full restart, and retries transparently
- **`net::ERR_EMPTY_RESPONSE` fails entire batch** — transient portal network error on the initial `page.goto` to the ITD login URL was not retried and aborted the client immediately; now retried up to 3 times with a 5 s backoff before giving up

---

## [1.4.3] — 2026-06-14

### Improvements
- **Windows installer** — Windows installer packages are now built and distributed as part of each release


## [1.4.0] — 2026-06-11

### New Features
- **Status filter dropdown** — filter client grid by All / Downloaded / Partially Completed / Failed / Queued / Not run yet
- **26AS TXT → Excel + HTML converter** — auto-runs after each 26AS batch; also available via Tools menu. Handles 200K+ row files via xlsxwriter streaming writer
- **Form 26AS Excel workbook** — Assessee Details sheet, one sheet per Part (I–IX), Summary sheet with hyperlinks to each deductor row
- **Locked-file fallback** — if Excel is open when converter tries to save, file is written to a timestamped alternate name and a warning shown in the completion dialog
- **26AS TXT download** — after PDF, switches TRACES to Text format and downloads the ZIP-protected TXT file
- **Tools menu** — manual "Convert 26AS TXT to Excel…" file picker
- **Batch progress dialog** — per-client status, Save Path column, Open Folder / Download Report buttons
- **Assessment Year management** — add/remove/reorder AYs via ⚙ Manage Years dialog
- **AIS status bar** — shows queued count and wait-time reminder after AIS request batch

### Improvements
- **Auto-convert scoped to batch** — converter now only processes TXT files downloaded in the current batch, not all TXT files in the output folder
- **Auto-convert after batch** — `_auto_convert_26as()` triggered on batch completion
- **Per-client conversion status** in batch progress dialog (⏳ Converting → ✅ 26AS + Excel + HTML)
- **Truncated status tooltip** — hovering over a clipped Last Download Status cell shows the full text
- **Large 26AS detection** — TRACES "on-demand" message (`div#message`) is detected and surfaces a clear actionable error instead of crashing on missing pdfBtn
- **ITD login fix for real Chrome** — replaced `networkidle` wait (never fires in real Chrome due to background connections) with a fixed 3 s sleep after `domcontentloaded`

### Bug Fixes
- **26AS TXT ZIP unlock failure now surfaced** — logs the attempted password, shows `⚠ Partially Completed` status instead of `✅ 26AS Downloaded`, leaves the encrypted file as `.zip` (not `.download`) for manual extraction
- **AIS/TIS PDF unlock failure now surfaced** — `_unlock_and_warn()` emits `[Warning]` with filename and used DOB when no password candidate matched
- **Auto-convert ran on wrong files** — was walking entire `download_root_dir`; now only converts files from the current batch (tracked via `_batch_26as_txts`)
- **26AS Part-VI Amount Paid showing 0.00** — detail rows use key `Amount Paid / Debited(Rs.)` (no "Total" prefix); fixed in both HTML and Excel
- **Summary sheet alternate-row text invisible** — `td.pbadge` CSS needed `!important` to override `tr.alt td` on alternating rows
- **Address fields shifted** (State = PIN, PIN = blank) — header parser was stripping empty fields, shifting subsequent positional values; fixed by preserving empty fields in the zip
- **Notes cell black background** — 8-digit openpyxl-era hex (`#fffff9f0`) is invalid in xlsxwriter; fixed to 6-digit `#fffde7`
- **Subtitle row text clipped** — added `wrap=True` to subtitle format, increased row height to 22 pt
- **Assessment Year dropdown closes immediately** — 300 ms debounce in `StyledComboBox` (B-01, fixed)
- **AIS/TIS downloads silently failing** — `expect_download` was called on `BrowserContext` instead of `Page`; fixed all 7 call sites
- **Hamburger nav collapse** — `_open_hamburger()` scrolls to top and clicks `#hamburgerOpen` before navigating

### Internal
- Migrated 26AS Excel writer from openpyxl to xlsxwriter (streaming, constant memory, ~10× faster)
- `downloader_26as.py` returns `(ok, err_msg, txt_path)` tuple so callers know exactly which TXT was saved
- `_safe_move()` — atomic write via temp file, fallback to timestamped filename on `PermissionError`
- Real Google Chrome (`channel="chrome"`) required for AIS/TIS; bundled Chromium fallback with warning
- Fixed `viewport={"width":1600,"height":900}`, removed `--start-maximized` conflict

---

## [1.1.0] — 2026-06-04

### New Features
- AIS / TIS download support (instant + queued flows)
- PDF password removal via pikepdf (`pdf_unlocker.py`)
- Encrypted vault (`cryptography` Fernet/AES-128)
- Bulk import from Excel/CSV

---

## [1.0.0] — 2026-05-15

- Initial release: 26AS PDF download, single-client and batch modes, PyQt6 GUI
