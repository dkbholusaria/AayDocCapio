# ADR — Backup and restore: repository format, chain rules, scheduling scope (2026-11-30)

## Context

Every client record, portal password, email configuration and downloaded document lives only in the
live working copy: the app-data folder plus the user's download root. Nothing protects that data
against accidental deletion, a disk failure, or a corrupted settings file. Downloaded documents can
run to many gigabytes, so copying everything on every run is not practical.

Issue #19 asked for a complete, user-controlled backup and restore system and listed three decisions
that had to be settled before any code: encryption defaults, whether scheduling runs only while the
app is open, and the default size/retention policy.

## Decision

1. **Repository layout.** A dedicated `AayDocCapio-Backups/` folder inside the folder the user
   chooses, holding `catalog.json`, `snapshots/*.adcbak`, `backup.log` and `.lock`. Each `.adcbak` is
   a ZIP64 archive containing `manifest.json` plus `payload/appdata/...` and
   `payload/documents/...` entries.
2. **Chain of snapshots.** The first snapshot is full; the rest are incremental, carrying only
   new/changed files and deletion tombstones plus their base full and parent snapshot ids. A new full
   is forced when the user asks, when the configured full interval is reached, when a chain is
   invalid, or when the size cap needs compaction. The newest full and every incremental needed to
   reach the newest state are never deleted; old chains are removed only as complete units, oldest
   first, and only after a replacement full has been written and verified.
3. **Safe commit.** Every archive is written to a temporary file on the destination drive, verified
   (zip integrity, manifest, sizes, SHA-256), then renamed atomically. `catalog.json` is updated
   atomically afterwards. A lock file prevents concurrent backup or restore. Failure or cancellation
   leaves the previous good backups and the catalog untouched.
4. **Encryption is optional and off by default.** Turning it on protects a repository, but the
   password is never stored: it is held in memory for the session. An encrypted repository cannot
   back up unattended, so a scheduled run without a password is recorded as a skip with a
   notification, not as an error. Chains cannot mix encrypted and unencrypted snapshots, so enabling
   or disabling encryption starts a new full backup.
5. **Scheduling is in-app only.** A timer runs while the app is open, with a missed run caught up on
   the next launch. Backups are deferred while a download, challan or e-Proceedings batch is running.
   OS-level scheduling (Task Scheduler, launchd, systemd) stays out of scope.
6. **Defaults.** Maximum repository size 10 GB; retention keeps the last 3 full chains *and* removes
   chains older than 90 days (whichever frees more, never the newest chain); downloaded documents are
   included, diagnostic logs are not, and folders of clients no longer in the vault are included.
7. **Destinations are local only.** Internal disk, external drive or network share. No cloud
   integration in this feature.

## Alternatives considered

* **Copy the app-data folder on a timer** — simple, but grows without bound once documents are
  included, and gives no restore verification.
* **One .zip of the whole download root each run** — impossible for multi-gigabyte document sets
  within a 10 GB cap, and every run rewrites everything.
* **Encryption on by default, password stored in the vault for unattended runs** — rejected: it
  places the backup key and the encrypted data in the same place (the vault), so a stolen laptop
  loses both protections at once.
* **OS-level scheduled backups** — rejected for this issue: it needs admin rights or a helper
  service on Windows, breaks the "no background daemon" shape of the app, and cannot skip while a
  batch download is running.
* **Content-addressed deduplication across snapshots** — deferred; incremental backups already bound
  growth, and dedup would complicate verification and restore.

## Consequences

* A restore needs the full backup plus every incremental of its chain; the catalog resolves this, and
  a broken chain is reported instead of half-restored.
* With a 10 GB cap and 3 retained chains, large document sets will trigger compaction (a fresh full)
  rather than more incrementals; the UI must show used size versus the cap so this is not a surprise.
* Scheduled backups of an encrypted repository need the user present; the settings dialog says so.
* Restoring writes to a staging folder first, so a failure mid-restore does not damage the live data.

## Privacy

Backups contain the vault, so they contain portal and SMTP passwords. Backup code never logs
passwords, full PANs or document contents, and manifests store hashes and relative paths only. The
user is told, in the settings dialog and the guide, that an unencrypted backup repository is exactly
as sensitive as the app-data folder itself.
