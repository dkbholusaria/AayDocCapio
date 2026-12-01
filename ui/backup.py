"""
ui/backup.py
============
Backup & Restore UI (F-19 / #19).

A thin Qt layer over the `backup` package: the service owns settings, the
periodic scheduler tick and the worker threads, and the dialogs never touch a
repository directly. All file work happens off the Qt main thread; results come
back through signals, as the rest of the app does.

Design notes:
* the repository is the single place data lives, so every button goes through
  `BackupService.repository()`;
* a running backup or restore disables the other actions rather than queueing,
  because the repository lock would refuse the second one anyway;
* scheduled runs never prompt: an encrypted repository records a skip instead.
"""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from backup.catalog import CatalogError
from backup.engine import BackupEngine, BackupError, BackupJob
from backup.repository import Repository, RepositoryError
from backup.restore import RestoreError, RestoreOptions, build_plan, restore
from backup.retention import format_size, plan_purge
from backup.scheduler import is_due, missed_run, next_run_label, record_result
from backup.settings import FREQUENCIES, BackupSettings
from backup.store import (
    known_client_folders,
    load_settings,
    resolve_documents_root,
    save_settings,
)
from ui._theme import _t

FREQUENCY_LABELS = {
    "manual": "Manual only",
    "daily": "Daily",
    "weekly": "Weekly",
    "every_n_days": "Every N days",
    "every_n_hours": "Every N hours",
}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _fmt_time(value: str) -> str:
    if not value:
        return "never"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return parsed.strftime("%d %b %Y, %H:%M")


def _dialog_style() -> str:
    t = _t()
    return (
        f"QDialog{{background:{t.bg_window};}}"
        f"QLabel{{color:{t.text_primary};background:transparent;}}"
        f"QCheckBox{{color:{t.text_primary};background:transparent;spacing:6px;}}"
        f"QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox,QTimeEdit{{"
        f"background:{t.bg_input};color:{t.text_primary};border:1px solid {t.border};"
        f"border-radius:6px;padding:4px 6px;}}"
        f"QPushButton{{background:{t.bg_panel};color:{t.text_primary};border:1px solid {t.border};"
        f"border-radius:6px;padding:6px 14px;}}"
        f"QTableWidget{{background:{t.bg_table};color:{t.text_primary};"
        f"gridline-color:{t.border};border:1px solid {t.border};}}"
    )


class BackupService(QObject):
    """Owns settings, the schedule tick and the background workers."""

    progress_signal = pyqtSignal(str, int, int, int, int, str)
    done_signal = pyqtSignal(object)
    error_signal = pyqtSignal(str)
    status_signal = pyqtSignal()

    def __init__(self, window, vault):
        super().__init__(window if isinstance(window, QObject) else None)
        self.window = window
        self.vault = vault
        self.settings = load_settings(vault)
        self._thread: threading.Thread | None = None
        self._cancel = False
        self._restore_thread: threading.Thread | None = None

        self._timer = QTimer(self)
        self._timer.setInterval(60_000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # -- state ------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def batch_running(self) -> bool:
        for attribute in ("_batch_task", "_eproc_auto_running"):
            value = getattr(self.window, attribute, None)
            if value:
                return True
        return False

    def repository(self) -> Repository | None:
        destination = (self.settings.destination or "").strip()
        return Repository(Path(destination).expanduser()) if destination else None

    def status(self) -> list[tuple[str, str]]:
        settings = self.settings
        rows = [
            ("Last backup", _fmt_time(settings.last_run_at)),
            ("Result", settings.last_result or "not run yet"),
            ("Next run", next_run_label(settings)),
            ("Destination", settings.destination or "not chosen"),
        ]
        repo = self.repository()
        if repo is not None and repo.exists:
            info = repo.info()
            rows.append(
                ("Used", f"{format_size(info.used_bytes)} of {format_size(settings.max_size_bytes)}")
            )
            rows.append(("Backups", f"{info.snapshot_count} snapshot(s) in {info.chain_count} set(s)"))
            if info.problems:
                rows.append(("Attention", info.problems[0]))
        else:
            rows.append(("Used", "no repository yet"))
        return rows

    def update_settings(self, settings: BackupSettings) -> BackupSettings:
        self.settings = save_settings(self.vault, settings)
        self.status_signal.emit()
        return self.settings

    # -- schedule ---------------------------------------------------------
    def _tick(self) -> None:
        if self.running or self.batch_running():
            return
        if not (is_due(self.settings) or missed_run(self.settings)):
            return
        if self.settings.encryption_enabled:
            # No stored password, so an unattended run cannot proceed.
            self._record("skipped", "Password needed for an encrypted repository.")
            return
        self.start_backup(interactive=False)

    # -- backup -----------------------------------------------------------
    def start_backup(self, forced_full: bool = False, interactive: bool = True) -> bool:
        if not (self.settings.destination or "").strip():
            if interactive:
                QMessageBox.information(
                    self.window,
                    "Choose a backup folder",
                    "Choose where backups should be kept before running one.",
                )
            return False
        if self.running:
            if interactive:
                QMessageBox.information(self.window, "Backup running", "A backup is already running.")
            return False
        if self.batch_running():
            if interactive:
                QMessageBox.information(
                    self.window,
                    "Backup postponed",
                    "A download or auto-fetch batch is running. Try again when it finishes.",
                )
            return False

        self._cancel = False
        self._thread = threading.Thread(
            target=self._backup_worker, args=(forced_full,), daemon=True
        )
        self._thread.start()
        return True

    def cancel(self) -> None:
        self._cancel = True

    def _backup_worker(self, forced_full: bool) -> None:
        try:
            from config import _app_dir, _default_download_dir
            from version import __version__

            documents_root = resolve_documents_root(self.vault, Path(_default_download_dir()))
            job = BackupJob(
                settings=self.settings,
                app_dir=Path(_app_dir()),
                documents_root=documents_root,
                known_client_folders=known_client_folders(self.vault),
                app_version=__version__,
                forced_full=forced_full,
            )
            engine = BackupEngine(job)
            engine.reporter._on_progress = self.progress_signal.emit
            engine.reporter.cancel_check = lambda: self._cancel
            result = engine.run()
        except BackupError as exc:
            self._record("failed", str(exc))
            self.error_signal.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - never let a thread die silently
            self._record("failed", "Unexpected error while backing up.")
            self.error_signal.emit(f"Backup failed unexpectedly: {exc}")
            return

        if result.cancelled:
            self._record("cancelled", result.label)
        elif result.skipped:
            self._record("skipped", result.message)
        elif result.ok:
            self._record("ok", result.label)
        else:
            self._record("failed", result.label)
        self.done_signal.emit(result)

    def _record(self, result: str, message: str) -> None:
        self.settings = record_result(self.settings, result, message)
        save_settings(self.vault, self.settings)
        self.status_signal.emit()

    # -- verify and purge -------------------------------------------------
    def verify_latest(self) -> str:
        repo = self.repository()
        if repo is None or not repo.exists:
            return "There is no backup repository yet."
        try:
            result = repo.verify(full=False)
        except (RepositoryError, CatalogError) as exc:
            return str(exc)
        return result.summary()

    def purge_preview(self):
        repo = self.repository()
        if repo is None or not repo.exists:
            return None
        return plan_purge(
            repo.load_catalog(),
            max_bytes=self.settings.max_size_bytes,
            keep_chains=self.settings.keep_chains,
            max_age_days=self.settings.max_age_days,
        )

    def apply_purge(self, plan) -> int:
        repo = self.repository()
        if repo is None or plan is None:
            return 0
        return len(repo.apply_purge(plan))

    # -- restore ----------------------------------------------------------
    def start_restore(self, options: RestoreOptions, on_progress=None) -> None:
        def worker():
            repo = self.repository()
            try:
                if repo is None:
                    raise RestoreError("Choose the backup folder to restore from.")
                result = restore(repo, options, progress=on_progress, cancel_check=lambda: self._cancel)
            except RestoreError as exc:
                self.error_signal.emit(str(exc))
                return
            except Exception as exc:  # noqa: BLE001
                self.error_signal.emit(f"Restore failed unexpectedly: {exc}")
                return
            self._record("ok" if result.ok else "cancelled", result.message)
            self.done_signal.emit(result)

        self._cancel = False
        self._restore_thread = threading.Thread(target=worker, daemon=True)
        self._restore_thread.start()

    def run_safety_backup(self, destination: str) -> None:
        """Take one full backup synchronously (called from the restore thread)."""
        from config import _app_dir, _default_download_dir
        from version import __version__

        settings = self.settings
        if destination and not settings.destination:
            settings.destination = destination
        job = BackupJob(
            settings=settings,
            app_dir=Path(_app_dir()),
            documents_root=resolve_documents_root(self.vault, Path(_default_download_dir())),
            known_client_folders=known_client_folders(self.vault),
            app_version=__version__,
            forced_full=True,
        )
        BackupEngine(job).run()


# -- widgets --------------------------------------------------------------


class BackupSection(QWidget):
    """The BACKUP & RESTORE block inside the Settings hub."""

    def __init__(self, service: BackupService, parent=None):
        super().__init__(parent)
        self.service = service
        t = _t()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        title = QLabel("BACKUP & RESTORE")
        title.setStyleSheet(
            f"color:{t.text_muted};font-size:10px;font-weight:600;background:transparent;"
        )
        layout.addWidget(title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(4)
        self._value_labels: dict[str, QLabel] = {}
        for row, (label, _value) in enumerate(service.status()):
            name = QLabel(label)
            name.setStyleSheet(f"color:{t.text_muted};font-size:11px;background:transparent;")
            value = QLabel("")
            value.setStyleSheet(f"color:{t.text_primary};font-size:12px;background:transparent;")
            value.setWordWrap(True)
            grid.addWidget(name, row, 0)
            grid.addWidget(value, row, 1)
            self._value_labels[label] = value
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        self.note = QLabel("")
        self.note.setStyleSheet(f"color:{t.text_muted};font-size:11px;background:transparent;")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        buttons = QGridLayout()
        buttons.setHorizontalSpacing(8)
        buttons.setVerticalSpacing(8)
        specs = [
            ("Backup Now", self._backup_now, "primary"),
            ("Choose Backup Location…", self._choose_location, "secondary"),
            ("Backup Settings…", self._open_settings, "secondary"),
            ("Restore from Backup…", self._restore, "secondary"),
            ("Purge Old Backups…", self._purge, "outline"),
            ("Verify Latest Backup", self._verify, "outline"),
        ]
        for index, (label, handler, variant) in enumerate(specs):
            button = QPushButton(label)
            button.setMinimumHeight(34)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if variant == "primary":
                button.setStyleSheet(
                    f"QPushButton{{background:{t.accent};color:white;border:none;"
                    f"border-radius:6px;padding:6px 14px;font-weight:600;}}"
                )
            elif variant == "outline":
                button.setStyleSheet(
                    f"QPushButton{{background:transparent;color:{t.text_muted};"
                    f"border:1px solid {t.border};border-radius:6px;padding:6px 14px;}}"
                )
            else:
                button.setStyleSheet(
                    f"QPushButton{{background:{t.bg_panel};color:{t.text_primary};"
                    f"border:1px solid {t.border};border-radius:6px;padding:6px 14px;}}"
                )
            button.clicked.connect(handler)
            buttons.addWidget(button, index // 3, index % 3)
        layout.addLayout(buttons)

        self.service.status_signal.connect(self.refresh)
        self.service.done_signal.connect(lambda _r: self.refresh())
        self.service.error_signal.connect(self._show_error)
        self.refresh()

    def refresh(self) -> None:
        rows = self.service.status()
        for label, value in rows:
            widget = self._value_labels.get(label)
            if widget is not None:
                widget.setText(value)
        settings = self.service.settings
        notes = list(settings.warnings())
        if settings.enabled and settings.last_result == "skipped":
            notes.append("The last scheduled backup was skipped: " + (settings.last_message or ""))
        self.note.setText("  ".join(n for n in notes if n))

    def _show_error(self, message: str) -> None:
        QMessageBox.warning(self, "Backup & Restore", message)

    def _backup_now(self) -> None:
        dialog = BackupProgressDialog(self.service, self)
        QTimer.singleShot(0, lambda: None if self.service.start_backup() else dialog.reject())
        dialog.exec()

    def _choose_location(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose the backup folder")
        if not chosen:
            return
        settings = self.service.settings
        settings.destination = chosen
        self.service.update_settings(settings)

    def _open_settings(self) -> None:
        BackupSettingsDialog(self.service, self).exec()

    def _restore(self) -> None:
        RestoreDialog(self.service, self).exec()

    def _purge(self) -> None:
        plan = self.service.purge_preview()
        if plan is None:
            QMessageBox.information(self, "Purge old backups", "There is no backup repository yet.")
            return
        if plan.is_empty:
            QMessageBox.information(self, "Purge old backups", "There is nothing to purge.")
            return
        answer = QMessageBox.question(
            self,
            "Purge old backups",
            f"{plan.summary()}.\n\n"
            f"{len(plan.delete_chain_ids)} backup set(s) will be deleted.\n"
            "The newest backup set is always kept.\n\nContinue?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        removed = self.service.apply_purge(plan)
        QMessageBox.information(self, "Purge old backups", f"Deleted {removed} snapshot(s).")
        self.refresh()

    def _verify(self) -> None:
        QMessageBox.information(self, "Verify backup", self.service.verify_latest())


class BackupProgressDialog(QDialog):
    """Progress with a working Cancel button."""

    def __init__(self, service: BackupService, parent=None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("Backup in progress")
        self.setFixedWidth(520)
        self.setModal(True)
        self.setStyleSheet(_dialog_style())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        self.heading = QLabel("Preparing…")
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        layout.addWidget(self.bar)
        self.detail = QLabel("")
        self.detail.setStyleSheet(f"color:{_t().text_muted};font-size:11px;")
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)

        row = QHBoxLayout()
        row.addStretch()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self._cancel)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)

        service.progress_signal.connect(self._on_progress)
        service.done_signal.connect(self._on_done)
        service.error_signal.connect(self._on_error)

    def _on_progress(self, phase, done, total, bytes_done, bytes_total, current):
        self.heading.setText(phase)
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
        if current:
            self.detail.setText(
                f"{current}   {format_size(bytes_done)} of {format_size(bytes_total)}"
            )

    def _on_done(self, result):
        self.accept()

    def _on_error(self, message):
        QMessageBox.warning(self, "Backup failed", message)
        self.reject()

    def _cancel(self):
        self.service.cancel()
        self.cancel_button.setEnabled(False)
        self.heading.setText("Cancelling…")


class BackupSettingsDialog(QDialog):
    """Every backup preference, saved as one settings object."""

    def __init__(self, service: BackupService, parent=None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("Backup settings")
        self.setMinimumWidth(620)
        self.setStyleSheet(_dialog_style())
        settings = service.settings

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        dest_row = QHBoxLayout()
        dest_row.addWidget(QLabel("Backup folder"))
        self.destination = QLineEdit(settings.destination)
        self.destination.setReadOnly(True)
        dest_row.addWidget(self.destination, stretch=1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        dest_row.addWidget(browse)
        layout.addLayout(dest_row)

        self.enabled = QCheckBox("Enable scheduled backups")
        self.enabled.setChecked(settings.enabled)
        layout.addWidget(self.enabled)

        schedule = QGridLayout()
        schedule.setHorizontalSpacing(10)
        schedule.setVerticalSpacing(8)
        schedule.addWidget(QLabel("Frequency"), 0, 0)
        self.frequency = QComboBox()
        for key in FREQUENCIES:
            self.frequency.addItem(FREQUENCY_LABELS[key], key)
        self.frequency.setCurrentIndex(max(0, self.frequency.findData(settings.frequency)))
        schedule.addWidget(self.frequency, 0, 1)

        schedule.addWidget(QLabel("Run at"), 0, 2)
        self.run_time = QTimeEdit()
        self.run_time.setDisplayFormat("HH:mm")
        from PyQt6.QtCore import QTime

        hour, minute = (settings.run_time or "21:00").split(":")[:2]
        self.run_time.setTime(QTime(int(hour), int(minute)))
        schedule.addWidget(self.run_time, 0, 3)

        schedule.addWidget(QLabel("Every N days"), 1, 0)
        self.every_n_days = QSpinBox()
        self.every_n_days.setRange(1, 365)
        self.every_n_days.setValue(settings.every_n_days)
        schedule.addWidget(self.every_n_days, 1, 1)

        schedule.addWidget(QLabel("Every N hours"), 1, 2)
        self.every_n_hours = QSpinBox()
        self.every_n_hours.setRange(1, 168)
        self.every_n_hours.setValue(settings.every_n_hours)
        schedule.addWidget(self.every_n_hours, 1, 3)

        schedule.addWidget(QLabel("Full backup every N backups"), 2, 0)
        self.full_every_n = QSpinBox()
        self.full_every_n.setRange(1, 365)
        self.full_every_n.setValue(settings.full_every_n)
        schedule.addWidget(self.full_every_n, 2, 1)

        schedule.addWidget(QLabel("Full backup every N days"), 2, 2)
        self.full_every_days = QSpinBox()
        self.full_every_days.setRange(1, 3650)
        self.full_every_days.setValue(settings.full_every_days)
        schedule.addWidget(self.full_every_days, 2, 3)
        layout.addLayout(schedule)

        weekday_row = QHBoxLayout()
        weekday_row.addWidget(QLabel("Active days"))
        self.weekday_boxes = []
        for index, name in enumerate(WEEKDAYS):
            box = QCheckBox(name)
            box.setChecked(index in settings.weekdays)
            weekday_row.addWidget(box)
            self.weekday_boxes.append(box)
        weekday_row.addStretch()
        layout.addLayout(weekday_row)

        limits = QGridLayout()
        limits.setHorizontalSpacing(10)
        limits.addWidget(QLabel("Maximum size (GB)"), 0, 0)
        self.max_size = QDoubleSpinBox()
        self.max_size.setRange(0.1, 100_000)
        self.max_size.setDecimals(1)
        self.max_size.setValue(settings.max_size_bytes / 1024 ** 3)
        limits.addWidget(self.max_size, 0, 1)
        limits.addWidget(QLabel("Keep last N backup sets"), 0, 2)
        self.keep_chains = QSpinBox()
        self.keep_chains.setRange(1, 1000)
        self.keep_chains.setValue(settings.keep_chains)
        limits.addWidget(self.keep_chains, 0, 3)
        limits.addWidget(QLabel("Delete sets older than N days"), 1, 0)
        self.max_age_days = QSpinBox()
        self.max_age_days.setRange(1, 36500)
        self.max_age_days.setValue(settings.max_age_days)
        limits.addWidget(self.max_age_days, 1, 1)
        layout.addLayout(limits)

        self.include_documents = QCheckBox("Include downloaded documents")
        self.include_documents.setChecked(settings.include_documents)
        layout.addWidget(self.include_documents)
        self.include_deleted = QCheckBox("Include folders of clients no longer in the vault")
        self.include_deleted.setChecked(settings.include_deleted_clients)
        layout.addWidget(self.include_deleted)
        self.include_logs = QCheckBox("Include diagnostic logs (app.log, startup log, debug captures)")
        self.include_logs.setChecked(settings.include_logs)
        layout.addWidget(self.include_logs)
        self.encryption = QCheckBox("Password-protect backups (password is never saved)")
        self.encryption.setChecked(settings.encryption_enabled)
        layout.addWidget(self.encryption)
        self.notify = QCheckBox("Show a message when a backup succeeds or fails")
        self.notify.setChecked(settings.notify)
        layout.addWidget(self.notify)
        self.catch_up = QCheckBox("Run a missed backup on next launch")
        self.catch_up.setChecked(settings.catch_up_missed)
        layout.addWidget(self.catch_up)

        note = QLabel(
            "Scheduled backups run only while AayDocCapio is open. An encrypted "
            "repository cannot back up unattended because the password is never stored."
        )
        note.setStyleSheet(f"color:{_t().text_muted};font-size:11px;")
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self):
        chosen = QFileDialog.getExistingDirectory(self, "Choose the backup folder")
        if chosen:
            self.destination.setText(chosen)

    def _save(self):
        settings = BackupSettings(
            destination=self.destination.text().strip(),
            enabled=self.enabled.isChecked(),
            frequency=self.frequency.currentData(),
            run_time=self.run_time.time().toString("HH:mm"),
            weekdays=[i for i, box in enumerate(self.weekday_boxes) if box.isChecked()],
            every_n_days=self.every_n_days.value(),
            every_n_hours=self.every_n_hours.value(),
            full_every_n=self.full_every_n.value(),
            full_every_days=self.full_every_days.value(),
            max_size_bytes=int(self.max_size.value() * 1024 ** 3),
            keep_chains=self.keep_chains.value(),
            max_age_days=self.max_age_days.value(),
            include_documents=self.include_documents.isChecked(),
            include_deleted_clients=self.include_deleted.isChecked(),
            include_logs=self.include_logs.isChecked(),
            encryption_enabled=self.encryption.isChecked(),
            notify=self.notify.isChecked(),
            catch_up_missed=self.catch_up.isChecked(),
            last_run_at=self.service.settings.last_run_at,
            last_result=self.service.settings.last_result,
            last_message=self.service.settings.last_message,
        )
        problems = settings.validate()
        if problems:
            QMessageBox.warning(self, "Backup settings", "\n".join(problems))
            return
        self.service.update_settings(settings)
        self.accept()


class RestoreDialog(QDialog):
    """Pick a snapshot, a scope and target folders, then restore."""

    def __init__(self, service: BackupService, parent=None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("Restore from backup")
        self.setMinimumSize(720, 560)
        self.setStyleSheet(_dialog_style())
        self._plan = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("Backup folder"))
        self.source = QLineEdit(service.settings.destination)
        source_row.addWidget(self.source, stretch=1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        source_row.addWidget(browse)
        load = QPushButton("Load snapshots")
        load.clicked.connect(self._load)
        source_row.addWidget(load)
        layout.addLayout(source_row)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Snapshot", "Type", "Created", "Files", "Clients"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._refresh_plan)
        layout.addWidget(self.table, stretch=1)

        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("Restore"))
        self.scope = QComboBox()
        self.scope.addItem("Everything", "all")
        self.scope.addItem("Clients and settings only", "settings")
        self.scope.addItem("Documents only", "documents")
        self.scope.currentIndexChanged.connect(self._refresh_plan)
        scope_row.addWidget(self.scope)
        layout.addLayout(scope_row)

        from config import _app_dir, _default_download_dir

        app_row = QHBoxLayout()
        app_row.addWidget(QLabel("App data folder"))
        self.app_dir = QLineEdit(_app_dir())
        app_row.addWidget(self.app_dir, stretch=1)
        app_browse = QPushButton("Browse…")
        app_browse.clicked.connect(lambda: self._pick_dir(self.app_dir))
        app_row.addWidget(app_browse)
        layout.addLayout(app_row)

        docs_row = QHBoxLayout()
        docs_row.addWidget(QLabel("Documents folder"))
        self.docs_dir = QLineEdit(_default_download_dir())
        docs_row.addWidget(self.docs_dir, stretch=1)
        docs_browse = QPushButton("Browse…")
        docs_browse.clicked.connect(lambda: self._pick_dir(self.docs_dir))
        docs_row.addWidget(docs_browse)
        layout.addLayout(docs_row)

        self.summary = QLabel("Load a backup folder to see what can be restored.")
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet(f"color:{_t().text_muted};font-size:11px;")
        layout.addWidget(self.summary)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText("Restore")
        self.ok_button.setEnabled(False)
        buttons.accepted.connect(self._restore)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._records = []

    # -- loading ----------------------------------------------------------
    def _pick_dir(self, field: QLineEdit):
        chosen = QFileDialog.getExistingDirectory(self, "Choose a folder")
        if chosen:
            field.setText(chosen)

    def _browse(self):
        chosen = QFileDialog.getExistingDirectory(self, "Choose the backup folder")
        if chosen:
            self.source.setText(chosen)

    def _load(self):
        destination = self.source.text().strip()
        if not destination:
            QMessageBox.information(self, "Restore", "Choose the backup folder first.")
            return
        repo = Repository(Path(destination).expanduser())
        try:
            catalog = repo.load_catalog()
            chains = catalog.chains()
        except (RepositoryError, CatalogError) as exc:
            QMessageBox.warning(self, "Restore", str(exc))
            return
        records = [record for chain in chains for record in chain.snapshots]
        self._records = records
        self.table.setRowCount(len(records))
        for row, record in enumerate(reversed(records)):
            values = [
                record.snapshot_id,
                "Full" if record.backup_type == "full" else "Incremental",
                _fmt_time(record.created_at),
                str(record.file_count),
                str(record.client_count),
            ]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        if records:
            self.table.selectRow(0)
        self._refresh_plan()

    def _selected_record(self):
        row = self.table.currentRow()
        if row < 0 or not self._records:
            return None
        return list(reversed(self._records))[row]

    def _refresh_plan(self):
        record = self._selected_record()
        if record is None:
            self.ok_button.setEnabled(False)
            self.summary.setText("Choose a snapshot to see what will be restored.")
            return
        options = RestoreOptions(
            snapshot_id=record.snapshot_id,
            scope=self.scope.currentData(),
            app_dir=Path(self.app_dir.text()).expanduser(),
            documents_root=Path(self.docs_dir.text()).expanduser(),
        )
        destination = Path(self.source.text()).expanduser()
        try:
            self._plan = build_plan(Repository(destination), options)
        except RestoreError as exc:
            self._plan = None
            self.summary.setText(str(exc))
            self.ok_button.setEnabled(False)
            return
        conflicts = len(self._plan.conflicts)
        self.summary.setText(
            f"{self._plan.summary}\n"
            f"{format_size(self._plan.total_bytes)} to restore"
            + (f", {conflicts} file(s) will be replaced" if conflicts else "")
            + ". A safety backup of the current data is taken first."
        )
        self.ok_button.setEnabled(self._plan.file_count > 0 or bool(self._plan.deletions))

    def _restore(self):
        record = self._selected_record()
        if record is None:
            return
        answer = QMessageBox.question(
            self,
            "Restore backup",
            "Restore will replace the current files in the chosen folders.\n\n"
            "A safety backup of the current data is taken first.\n"
            "AayDocCapio must be restarted afterwards.\n\nContinue?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        # Make sure the current state is kept before anything is replaced.
        service = self.service
        destination = self.source.text().strip()

        def safety_backup():
            service.run_safety_backup(destination)

        options = RestoreOptions(
            snapshot_id=record.snapshot_id,
            scope=self.scope.currentData(),
            app_dir=Path(self.app_dir.text()).expanduser(),
            documents_root=Path(self.docs_dir.text()).expanduser(),
            safety_backup=safety_backup,
        )
        progress = RestoreProgressDialog(self.service, self.service.window)
        progress.show()
        self.accept()
        self.service.start_restore(options, on_progress=progress.on_progress)


class RestoreProgressDialog(QDialog):
    def __init__(self, service: BackupService, parent=None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("Restoring")
        self.setFixedWidth(480)
        self.setStyleSheet(_dialog_style())
        layout = QVBoxLayout(self)
        self.label = QLabel("Preparing…")
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        layout.addWidget(self.bar)
        service.done_signal.connect(self._on_done)
        service.error_signal.connect(self._on_error)

    def on_progress(self, message, done, total):
        self.label.setText(message)
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)

    def _on_done(self, result):
        self.accept()
        QMessageBox.information(
            self.parent(),
            "Restore complete",
            (getattr(result, "message", "") or "Restore complete.")
            + "\n\nPlease restart AayDocCapio so the restored data is loaded.",
        )

    def _on_error(self, message):
        self.reject()
        QMessageBox.warning(self.parent(), "Restore failed", message)


def build_backup_section(window, vault) -> tuple[BackupSection, BackupService]:
    """Wire the Settings hub entry point; keeps app.py free of backup details."""
    service = BackupService(window, vault)
    return BackupSection(service), service
