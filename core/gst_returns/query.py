"""Read-side helpers for the GST Returns page and for other features."""

from __future__ import annotations

import json
import os

from core.gst_returns.model import ReturnRecord
from core.gst_returns.registry import get_report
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
    """Load the record's JSON payload, merging multi-file parts when present.

    GSTR-2A and GSTR-2B can arrive split into several files; the viewer and the
    workbook need every row, so the parts are merged by their list fields.
    """
    paths = json_files(client_dir, record)
    if not paths:
        csv_paths = csv_files(client_dir, record)
        if csv_paths:
            try:
                with open(csv_paths[0], "r", encoding="utf-8") as handle:
                    return handle.read()
            except OSError:
                return None
        return None
    payloads = []
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payloads.append(json.load(handle))
        except (OSError, ValueError):
            continue
    if not payloads:
        return None
    merged = payloads[0]
    if len(payloads) > 1:
        merged = merge_payloads(payloads)
    return merged


def merge_payloads(payloads: list):
    """Merge split portal files: list values are concatenated, dicts merged."""
    if not payloads:
        return None
    if not isinstance(payloads[0], dict):
        return payloads[0]
    merged = dict(payloads[0])
    for payload in payloads[1:]:
        if not isinstance(payload, dict):
            continue
        for key, value in payload.items():
            if isinstance(value, list) and isinstance(merged.get(key), list):
                merged[key] = merged[key] + value
            elif isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = merge_dicts(merged[key], value)
            elif key not in merged:
                merged[key] = value
    return merged


def merge_dicts(first: dict, second: dict) -> dict:
    merged = dict(first)
    for key, value in second.items():
        if isinstance(value, list) and isinstance(merged.get(key), list):
            merged[key] = merged[key] + value
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged


def csv_files(client_dir: str, record: ReturnRecord) -> list[str]:
    paths = []
    for item in record.files:
        if item.format.lower() != "csv":
            continue
        path = os.path.join(client_dir, item.rel_path.replace("/", os.sep))
        if os.path.isfile(path):
            paths.append(path)
    return paths


def preview_tables(client_dir: str, record: ReturnRecord):
    payload = load_payload(client_dir, record)
    if payload is None:
        return []
    if get_report(record.report_code).is_ledger:
        from core.gst_returns.ledger_tables import ledger_tables
        return ledger_tables(payload, record.report_code, gstin=record.gstin)
    return tables_for(record.report_code, payload)


def has_preview(client_dir: str, record: ReturnRecord | None) -> bool:
    if record is None:
        return False
    return bool(json_files(client_dir, record) or csv_files(client_dir, record))
