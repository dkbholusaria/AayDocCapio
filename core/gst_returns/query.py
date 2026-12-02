"""Read-side helpers for the GST Returns page and for other features."""

from __future__ import annotations

import json
import os

from core.gst_returns.model import ReturnRecord
from core.gst_returns.store import find_returns
from core.gst_returns.tables import tables_for


def client_folder(root: str, client: dict) -> str:
    """The client's archive folder, matching the app's folder naming."""
    ident = (str(client.get("pan") or "").strip().upper()
             or str(client.get("gst_username") or "").strip().upper())
    name = "".join(ch for ch in str(client.get("name") or "")
                   if ch.isalnum() or ch in " _-")
    return os.path.join(root, f"{ident}-{name}" if ident else name)


def records_for(client_dir: str, *, fy: str | None = None,
                period: str | None = None,
                report_code: str | None = None) -> list[ReturnRecord]:
    return find_returns(client_dir, fy=fy, period=period,
                        report_code=report_code)


def find_record(client_dir: str, report_code: str, period: str,
                fy: str | None = None) -> ReturnRecord | None:
    matches = find_returns(client_dir, fy=fy, period=period,
                           report_code=report_code)
    return matches[0] if matches else None


def json_files(client_dir: str, record: ReturnRecord) -> list[str]:
    paths = []
    for item in record.files:
        if item.format.lower() != "json":
            continue
        path = os.path.join(client_dir, item.rel_path.replace("/", os.sep))
        if os.path.isfile(path):
            paths.append(path)
    return paths


def load_payload(client_dir: str, record: ReturnRecord):
    """Load the first JSON member of a record; the parts are separate files."""
    paths = json_files(client_dir, record)
    if not paths:
        return None
    try:
        with open(paths[0], "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def preview_tables(client_dir: str, record: ReturnRecord):
    payload = load_payload(client_dir, record)
    if payload is None:
        return []
    return tables_for(record.report_code, payload)


def has_preview(client_dir: str, record: ReturnRecord | None) -> bool:
    if record is None:
        return False
    return bool(json_files(client_dir, record))
