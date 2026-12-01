"""
backup
======
Backup and restore for AayDocCapio (F-19 / #19).

Everything in this package is stdlib-only and Qt-free so the repository format,
chain rules, retention and scheduling can be unit tested without the app. The
UI layer calls into these modules from a worker thread.

Layout:
    paths.py      safe relative paths, client-folder pattern, noise filtering
    inventory.py  which files must be backed up
    manifest.py   manifest schema and hashing
    archive.py    ZIP64 writing/reading, atomic commit, verification
    catalog.py    repository index and chain resolution
    lock.py       one writer at a time
    retention.py  purge planning and full-backup interval
    settings.py   backup settings with defaults and validation
    scheduler.py  next-run/due/catch-up computation
    engine.py     full and incremental backup runs
    restore.py    chain validation, staging restore and apply
"""
