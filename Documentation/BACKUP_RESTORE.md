# Backup and restore

AayDocCapio keeps every client record, portal password, email setting and downloaded document in the
live working copy. **Settings → Backup & Restore** makes a second, restorable copy on a drive or folder
you choose. Nothing is uploaded anywhere: backups go only to a local folder, an external drive or a
network share.

The design record for the format, chain and scheduling rules is
[ADR-10](ADR-backup-restore.md); the on-disk layout is described in
[data_dictionary.md](data_dictionary.md#6-backup-repository).

---

## 1. Before you start

- Pick a destination that is **not** the same physical drive the app runs from — a USB drive, an
  external SSD, or a synced network share you control. A backup on a failing drive is not a backup.
- An unencrypted backup repository contains exactly what the app-data folder contains: the vault with
  every portal and SMTP password. Treat the backup drive the way you treat the app itself — keep it
  locked or encrypted at the drive level if it leaves your desk.
- First backup copies everything; later backups copy only what changed, so a large document set is
  expensive once and cheap afterwards.

## 2. Make your first backup

1. Open **Settings → Backup & Restore**.
2. Click **Choose Backup Location…** and select a folder. The app creates
   `AayDocCapio-Backups/` inside it.
3. Review **Backup Settings…** — defaults are: documents included, diagnostic logs excluded,
   maximum size 10 GB, keep 3 backup sets and 90 days.
4. Click **Backup Now**. Progress shows the current file, files and bytes done, and elapsed time.
   **Cancel** stops the run and leaves the previous backups untouched.
5. When it finishes the status card shows the snapshot name and size. Click **Verify Latest Backup**
   to re-check the archive before you rely on it.

The first snapshot is a **full** backup. Every later one is **incremental**: it holds only new or
changed files plus a note of files that were deleted.

## 3. Schedule automatic backups

In **Backup Settings…**:

- **Enable scheduled backups** — backups run only while AayDocCapio is open.
- **Frequency** — manual only, daily, weekly, every N days, or every N hours.
- **Run time** and **active weekdays** — for daily and weekly schedules.
- **Full backup interval** — take a fresh full backup every N incrementals or every N days.
- **Run missed backup on next launch** — if the app was closed at the scheduled time, the backup
  runs when you next open it.

Backups wait while a download batch, challan generation or e-Proceedings sync is running, so a backup
never competes with the files it is copying.

**Encrypted repositories cannot back up unattended.** Because the password is never saved, a
scheduled run shows a prompt; if nobody is there it is recorded as a skip, not a failure, and the
status card says so.

## 4. Maximum size and purging old backups

- **Maximum backup size** caps the whole repository (default 10 GB). Before each run the app checks
  free space on the destination and refuses to start rather than filling the disk.
- **Retention** keeps the last N backup sets and removes sets older than N days.
- **Purge Old Backups…** shows exactly which sets and files would be deleted and how much space that
  frees, and asks for confirmation.

Safety rules that always hold:

- The newest full backup and every incremental needed to reach the newest state are **never** deleted.
- A backup set is removed as a whole (full plus its incrementals) — never half a chain.
- If the size cap requires a fresh full backup, it is written and verified before anything old is
  removed.
- The cap is enforced after a new snapshot is safely committed, so the previous good backup survives
  even if the repository briefly exceeds the limit.

## 5. Restore from a backup

**Restore from Backup…** opens a wizard:

1. Choose a backup folder (repository) or a single `.adcbak` file.
2. Pick a snapshot. Each row shows the date, type (full/incremental), app version, client count,
   document count and size.
3. The app validates the chain and the archive hashes before offering restore.
4. Choose what to restore: **everything**, **clients and settings only**, or **documents only**.
5. Choose where documents go — by default the original download folder recorded in the backup.
6. Review the conflict preview: how much space is needed and which files will be replaced.
7. The app takes an automatic **pre-restore safety backup** of the current state, restores into a
   staging folder, verifies it, then applies it.
8. Restart the app when prompted so the restored vault is loaded.

Restore replaces rather than merges, and always asks first. Restoring a full backup alone works; to
reach the newest state the app applies the full backup and each incremental in order.

## 6. Recovering from a lost app-data folder

If the app-data folder is gone or unreadable (new machine, wiped drive, corrupted settings):

1. Install AayDocCapio and open it once. It creates a fresh, empty app-data folder.
2. Do **not** add clients or start downloads.
3. Open **Settings → Backup & Restore → Restore from Backup…**.
4. Point it at your backup folder and pick the newest snapshot.
5. Restore everything, then restart the app. Clients, portal passwords, email settings, templates,
   assessment years, activity history and documents come back together.

## 7. What is and is not backed up

Backed up (default settings):

- `tax_vault.json` — clients, PAN, DOB, encrypted portal passwords, email/SMTP settings, templates,
  download history, e-Proceedings state, theme, shortcuts, download folder setting
- `assessment_years.json`, `log_history.json`, `email_log.txt`, `challan_draft.json`
- `BatchReports/`
- Every managed client folder under the download root, including folders of clients no longer in
  the vault

Optional (off by default): `app.log`, `startup_diag.log`, `open_folder.log`, `debug/`.

Not backed up: unrelated files in your Downloads folder, browser profiles and Playwright caches,
temporary or partial downloads, the backup destination itself, symlinks and junctions, and the app's
own program files.

## 8. Troubleshooting

| Problem | What it means | What to do |
|---|---|---|
| "The backup repository is busy" | Another backup or restore is running (or a crashed run left a lock) | Wait for it to finish; a lock older than 6 hours is reclaimed automatically |
| "Not enough free space on the backup drive" | The archive would not fit | Free space, raise the size cap, or exclude documents |
| Restore refuses a snapshot with a chain error | An incremental in the chain is missing or corrupt | Pick the newest snapshot whose chain is complete, usually the last full backup |
| Scheduled backup recorded as "skipped" | Repository is encrypted and no password was entered, or a download batch was running | Open the app and run **Backup Now**, or disable encryption for unattended schedules |
| Verify reports a hash mismatch | The archive changed or was damaged after writing | Delete that snapshot and run a new full backup; do not restore from it |
