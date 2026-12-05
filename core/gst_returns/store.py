"""File tree, metadata, dedupe and index rules for GST returns/ledgers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import Iterable

from core.gst_returns.model import (
    STATUS_NOT_APPLICABLE,
    STATUS_NOT_FILED,
    STATUS_NO_RECORDS,
    LedgerWindow,
    ReturnRecord,
    SourceFile,
    file_id,
)

SCHEMA = 1
_RETURNS_DIR = "GST-Returns"
_LEDGERS_DIR = "GST-Ledgers"
_META = "_meta.json"
_INDEX = "_index.json"
_UNSAFE = re.compile(r"[^A-Za-z0-9 _.\-]+")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_segment(value: str, fallback: str = "item") -> str:
    text = _UNSAFE.sub("_", (value or "").strip()).strip(" ._")
    return text or fallback


def returns_root(client_dir: str) -> str:
    return os.path.join(client_dir, _RETURNS_DIR)


def ledgers_root(client_dir: str) -> str:
    return os.path.join(client_dir, _LEDGERS_DIR)


def report_dir(client_dir: str, fy_key: str, report_code: str) -> str:
    return os.path.join(returns_root(client_dir), safe_segment(fy_key),
                        safe_segment(report_code))


def ledger_dir(client_dir: str, fy_key: str, ledger_code: str) -> str:
    return os.path.join(ledgers_root(client_dir), safe_segment(fy_key),
                        safe_segment(ledger_code))


def report_filename(report_code: str, gstin: str, period_key: str,
                    ext: str = "json", part: str = "") -> str:
    base = f"{safe_segment(report_code)}_{safe_segment(gstin)}_{safe_segment(period_key)}"
    if part and part != "main":
        base += f"_{safe_segment(part)}"
    return f"{base}.{(ext or 'json').lstrip('.')}"


def ledger_filename(ledger_code: str, gstin: str, start: str, end: str,
                    ext: str = "json") -> str:
    start_key = (start or "").replace("-", "")
    end_key = (end or "").replace("-", "")
    return (f"{safe_segment(ledger_code)}_{safe_segment(gstin)}_"
            f"{start_key}-{end_key}.{(ext or 'json').lstrip('.')}")


def report_path(client_dir: str, fy_key: str, report_code: str, gstin: str,
                period_key: str, ext: str = "json", part: str = "") -> str:
    return os.path.join(report_dir(client_dir, fy_key, report_code),
                        report_filename(report_code, gstin, period_key,
                                        ext=ext, part=part))


def dedupe_path(folder: str, filename: str) -> str:
    """A non-colliding path for ``filename`` inside ``folder``."""
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, filename)
    if not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(filename)
    index = 2
    while True:
        candidate = os.path.join(folder, f"{stem}_{index}{ext}")
        if not os.path.exists(candidate):
            return candidate
        index += 1


def ledger_path(client_dir: str, fy_key: str, ledger_code: str, gstin: str,
                start: str, end: str, ext: str = "json") -> str:
    return os.path.join(ledger_dir(client_dir, fy_key, ledger_code),
                        ledger_filename(ledger_code, gstin, start, end, ext=ext))


def write_json_atomic(path: str, payload) -> str:
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=folder, prefix=".tmp-", suffix=".json",
        delete=False)
    try:
        json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, path)
    finally:
        if not handle.closed:
            handle.close()
        if os.path.exists(handle.name):
            try:
                os.unlink(handle.name)
            except OSError:
                pass
    return path


def read_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def attach_file(client_dir: str, files: list[SourceFile], path: str,
                *, format: str = "", part: str = "main",
                origin: str = "portal", zip_member: str = "") -> SourceFile:
    """Add or replace one file entry using its path relative to the client."""
    rel = os.path.relpath(path, client_dir).replace(os.sep, "/")
    entry = SourceFile(
        rel_path=rel,
        format=(format or os.path.splitext(path)[1].lstrip(".")).lower(),
        part=part or "main",
        bytes=os.path.getsize(path) if os.path.exists(path) else 0,
        sha256=sha256_file(path) if os.path.exists(path) else "",
        downloaded_at=now_iso(),
        content_type="",
        origin=origin,
        zip_member=zip_member,
    )
    files[:] = [item for item in files if item.part != entry.part
                or item.format != entry.format]
    files.append(entry)
    return entry


def meta_path(folder: str) -> str:
    return os.path.join(folder, _META)


def load_meta(folder: str) -> dict:
    data = read_json(meta_path(folder), {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("schema", SCHEMA)
    data.setdefault("records", {})
    if not isinstance(data.get("records"), dict):
        data["records"] = {}
    return data


def save_meta(folder: str, data: dict) -> str:
    payload = dict(data or {})
    payload["schema"] = SCHEMA
    payload.setdefault("records", {})
    return write_json_atomic(meta_path(folder), payload)


def _record_key(record: ReturnRecord) -> str:
    return f"{record.period_key}|{record.gstin}"


def upsert_return(client_dir: str, record: ReturnRecord) -> ReturnRecord:
    folder = report_dir(client_dir, record.fy_key, record.report_code)
    meta = load_meta(folder)
    meta.setdefault("report_code", record.report_code)
    meta.setdefault("gstin", record.gstin)
    meta["records"][_record_key(record)] = record.to_dict()
    save_meta(folder, meta)
    return record


def get_return(client_dir: str, fy_key: str, report_code: str, gstin: str,
               period_key: str) -> ReturnRecord | None:
    folder = report_dir(client_dir, fy_key, report_code)
    meta = load_meta(folder)
    payload = meta["records"].get(f"{period_key}|{gstin}")
    return ReturnRecord.from_dict(payload) if payload else None


def find_returns(client_dir: str, *, gstin: str | None = None,
                 fy: str | None = None, period: str | None = None,
                 report_code: str | None = None) -> list[ReturnRecord]:
    root = returns_root(client_dir)
    found: list[ReturnRecord] = []
    if not os.path.isdir(root):
        return found
    for fy_name in sorted(os.listdir(root)):
        fy_dir = os.path.join(root, fy_name)
        if not os.path.isdir(fy_dir):
            continue
        for code in sorted(os.listdir(fy_dir)):
            folder = os.path.join(fy_dir, code)
            if not os.path.isdir(folder):
                continue
            for payload in load_meta(folder)["records"].values():
                record = ReturnRecord.from_dict(payload)
                if gstin and record.gstin != gstin:
                    continue
                if fy and record.fy_key != fy:
                    continue
                if period and record.period_key != period:
                    continue
                if report_code and record.report_code != report_code.upper():
                    continue
                found.append(record)
    return found


def record_complete(client_dir: str, record: ReturnRecord) -> bool:
    if record.status in {STATUS_NO_RECORDS, STATUS_NOT_APPLICABLE,
                         STATUS_NOT_FILED} and not record.files:
        return True
    if not record.files:
        return False
    for item in record.files:
        if not item.sha256:
            return False
        path = os.path.join(client_dir, item.rel_path.replace("/", os.sep))
        if not os.path.isfile(path):
            return False
        if sha256_file(path) != item.sha256:
            return False
    return True


def ledger_window_key(window: LedgerWindow) -> str:
    return f"{window.ledger_code}|{window.gstin}|{window.start}|{window.end}"


def upsert_ledger_window(client_dir: str, window: LedgerWindow) -> LedgerWindow:
    folder = ledger_dir(client_dir, _fy_key_for(window.start), window.ledger_code)
    meta = load_meta(folder)
    meta.setdefault("ledger_code", window.ledger_code)
    meta.setdefault("gstin", window.gstin)
    meta["records"][ledger_window_key(window)] = window.to_dict()
    save_meta(folder, meta)
    return window


def find_ledger_windows(client_dir: str, *, gstin: str | None = None,
                        ledger_code: str | None = None) -> list[LedgerWindow]:
    root = ledgers_root(client_dir)
    found: list[LedgerWindow] = []
    if not os.path.isdir(root):
        return found
    for fy_name in sorted(os.listdir(root)):
        fy_dir = os.path.join(root, fy_name)
        if not os.path.isdir(fy_dir):
            continue
        for code in sorted(os.listdir(fy_dir)):
            folder = os.path.join(fy_dir, code)
            if not os.path.isdir(folder):
                continue
            for payload in load_meta(folder)["records"].values():
                window = LedgerWindow.from_dict(payload)
                if gstin and window.gstin != gstin:
                    continue
                if ledger_code and window.ledger_code != ledger_code.upper():
                    continue
                found.append(window)
    return found


def _fy_key_for(iso_date: str) -> str:
    from datetime import date
    try:
        day = date.fromisoformat(iso_date)
    except (TypeError, ValueError):
        day = date.today()
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def _scan_records(root: str, scheme: str) -> list[dict]:
    records: list[dict] = []
    if not os.path.isdir(root):
        return records
    for dirpath, _dirnames, filenames in os.walk(root):
        if _META not in filenames:
            continue
        meta = load_meta(dirpath)
        records.extend(meta.get("records", {}).values())
    return records


def build_index(client_dir: str) -> dict:
    returns_payload = {
        "schema": SCHEMA,
        "generated_at": now_iso(),
        "records": _scan_records(returns_root(client_dir), "return"),
    }
    ledgers_payload = {
        "schema": SCHEMA,
        "generated_at": now_iso(),
        "records": _scan_records(ledgers_root(client_dir), "ledger"),
    }
    write_json_atomic(os.path.join(returns_root(client_dir), _INDEX),
                      returns_payload)
    write_json_atomic(os.path.join(ledgers_root(client_dir), _INDEX),
                      ledgers_payload)
    return {"returns": returns_payload, "ledgers": ledgers_payload}


def load_index(client_dir: str) -> dict:
    returns_index = read_json(
        os.path.join(returns_root(client_dir), _INDEX), None)
    ledgers_index = read_json(
        os.path.join(ledgers_root(client_dir), _INDEX), None)
    if not isinstance(returns_index, dict) or not isinstance(ledgers_index, dict):
        return build_index(client_dir)
    return {"returns": returns_index, "ledgers": ledgers_index}


def missing_files(client_dir: str, files: Iterable[SourceFile]) -> list[str]:
    missing = []
    for item in files:
        path = os.path.join(client_dir, item.rel_path.replace("/", os.sep))
        if not os.path.isfile(path):
            missing.append(item.rel_path)
        elif item.sha256 and sha256_file(path) != item.sha256:
            missing.append(item.rel_path)
    return missing
