"""core/litigation/store.py — F-26 vault-backed litigation store.

Single source of truth for every mutable litigation action:

* case closed / ignored overrides,
* per-document replied / ignored overrides,
* manual personal-hearing dates,
* matters and their fee / billing / reimbursement entries,
* manually-added/fetched ITAT, GSTAT and CESTAT case-status records.

Everything is persisted under one vault settings namespace (``"litigation"``)
via ``VaultManager.get_setting`` / ``update_setting`` — the same proven,
migration-safe pattern used by ``get/save_eproc_autofetch_config``. Case
close is additionally mirrored into the legacy ``eproc_case_state`` key so the
existing Income Tax e-Proceedings workspace reflects actions taken here.

Storage shape (schema 2)::

    {
      "schema": 2,
      "cases":   {"<case_uid>": {"closed": bool, "ignored": bool}},
      "docs":    {"<doc_uid>":  {"replied": bool, "ignored": bool}},
      "hearings": {"<case_uid>": ["DD-Mon-YYYY", ...]},
      "matters": [ {Matter...} ],
      "fee":     [ {FeeEntry...} ],
      "history": {"<case_uid>": [ {"ts", "action", "label"}, ... ]},
      "itat_cases":  [ {manual ITAT case record...} ],
      "gstat_cases": [ {manual GSTAT case record...} ],
      "cestat_cases": [ {manual CESTAT case record...} ],
      "gstat_form_options": {"bench": [...], "case_type": [...],
                             "search_type": [...], "fetched": "DD-Mon-YYYY HH:MM"},
    }

Schema 1 (no ``history`` key) loads unchanged: ``_normalise`` only fills the
new key in memory, so an old vault is not rewritten until the next mutation.
Case close is mirrored into ``eproc_case_state`` for ``it:`` uids and
``gst_case_state`` for ``gst:`` uids, so each module's own workspace shows the
same state the hub does.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from core.litigation.model import (
    FEE_KINDS,
    FEE_STATUSES,
    HISTORY_ACTIONS,
    FeeEntry,
    Matter,
)

SETTINGS_KEY = "litigation"
_EPROC_CASE_STATE_KEY = "eproc_case_state"
_GST_CASE_STATE_KEY = "gst_case_state"
_SCHEMA = 2
_HISTORY_CAP = 200
_TS_FMT = "%d-%b-%Y %H:%M"

MODULE_IT = "it"
MODULE_GST = "gst"
_KNOWN_MODULES = (MODULE_IT, MODULE_GST, "tds", "mca")


def _empty() -> dict:
    return {
        "schema": _SCHEMA,
        "cases": {},
        "docs": {},
        "hearings": {},
        "matters": [],
        "fee": [],
        "history": {},
        "itat_cases": [],
        "gstat_cases": [],
        "cestat_cases": [],
        "gstat_form_options": {},
    }


def _normalise(raw) -> dict:
    """Fill defaults and coerce shape so callers never see KeyErrors."""
    data = _empty()
    if not isinstance(raw, dict):
        return data
    data["schema"] = _SCHEMA
    for key in ("cases", "docs", "hearings"):
        val = raw.get(key)
        if isinstance(val, dict):
            data[key] = val
    if isinstance(raw.get("matters"), list):
        data["matters"] = [m for m in raw["matters"] if isinstance(m, dict)]
    if isinstance(raw.get("fee"), list):
        data["fee"] = [f for f in raw["fee"] if isinstance(f, dict)]
    if isinstance(raw.get("itat_cases"), list):
        data["itat_cases"] = [c for c in raw["itat_cases"] if isinstance(c, dict)]
    if isinstance(raw.get("gstat_cases"), list):
        data["gstat_cases"] = [c for c in raw["gstat_cases"] if isinstance(c, dict)]
    if isinstance(raw.get("cestat_cases"), list):
        data["cestat_cases"] = [c for c in raw["cestat_cases"] if isinstance(c, dict)]
    if isinstance(raw.get("gstat_form_options"), dict):
        data["gstat_form_options"] = raw["gstat_form_options"]
    # Schema 1 -> 2 migration: the payload only gains ``history``; the default
    # (an empty dict) is the whole migration, nothing existing is dropped.
    if isinstance(raw.get("history"), dict):
        data["history"] = {
            uid: [entry for entry in entries if isinstance(entry, dict)]
            for uid, entries in raw["history"].items()
            if isinstance(entries, list)
        }
    return data


def _native_from_uid(case_uid_value: str) -> str:
    """Strip any known module prefix (``it:``, ``gst:``, ``tds:``, ``mca:``)."""
    module, sep, native = (case_uid_value or "").partition(":")
    return native if sep and module in _KNOWN_MODULES else case_uid_value


def _history_case_uid(doc_uid: str) -> str:
    """Best-effort case uid for a document-level override.

    The hub writes doc overrides as ``"<module>:<native doc id>"``, the events
    path may pass a full event uid ``"<case>|<kind>|<native>"``. History is
    kept on the case, so the part before the first ``|`` is used when it looks
    like an event uid, else the doc uid itself. The doc-level truth stays in
    ``docs``; this only feeds the per-case audit trail.
    """
    head, sep, _rest = (doc_uid or "").partition("|")
    return head if sep and head else (doc_uid or "")


class LitigationStore:
    """Reads/writes the litigation namespace over a ``VaultManager``."""

    def __init__(self, vault):
        self._vault = vault

    # -- whole-document --------------------------------------------------

    def get(self) -> dict:
        return _normalise(self._vault.get_setting(SETTINGS_KEY, {}))

    def save(self, data: dict) -> dict:
        clean = _normalise(data)
        self._vault.update_setting(SETTINGS_KEY, clean)
        return clean

    # -- case overrides --------------------------------------------------

    def case_closed(self, case_uid_value: str) -> bool:
        entry = self.get()["cases"].get(case_uid_value) or {}
        return bool(entry.get("closed"))

    def case_ignored(self, case_uid_value: str) -> bool:
        entry = self.get()["cases"].get(case_uid_value) or {}
        return bool(entry.get("ignored"))

    def set_case_closed(self, case_uid_value: str, closed: bool) -> None:
        data = self.get()
        entry = data["cases"].setdefault(case_uid_value, {})
        changed = bool(entry.get("closed")) != bool(closed) \
            or "closed" not in entry
        entry["closed"] = bool(closed)
        if changed:
            self._append_history(data, case_uid_value,
                                 "closed" if closed else "reopened")
        self.save(data)
        if changed:
            self._mirror_case_state(case_uid_value, bool(closed))

    def set_cases_closed(self, closed_by_uid: dict) -> int:
        """Close/reopen many cases in ONE vault write.

        A bulk action in a workspace must not rewrite the whole store once per
        row, so the batch path saves once and mirrors once per module key.
        Returns how many cases actually changed state.
        """
        if not closed_by_uid:
            return 0
        data = self.get()
        changed: list[tuple[str, bool]] = []
        seen: set[str] = set()
        for uid, closed in (closed_by_uid or {}).items():
            if not uid or uid in seen:
                continue
            seen.add(uid)
            entry = data["cases"].setdefault(uid, {})
            was_open = bool(entry.get("closed")) != bool(closed) \
                or "closed" not in entry
            entry["closed"] = bool(closed)
            if was_open:
                self._append_history(data, uid,
                                     "closed" if closed else "reopened")
                changed.append((uid, bool(closed)))
        if not changed:
            return 0
        self.save(data)
        self._mirror_case_states(changed)
        return len(changed)

    def set_case_ignored(self, case_uid_value: str, ignored: bool) -> None:
        data = self.get()
        entry = data["cases"].setdefault(case_uid_value, {})
        changed = bool(entry.get("ignored")) != bool(ignored) \
            or "ignored" not in entry
        entry["ignored"] = bool(ignored)
        if changed:
            self._append_history(data, case_uid_value,
                                 "ignored" if ignored else "unignored")
        self.save(data)

    def _mirror_case_state(self, case_uid_value: str, closed: bool) -> None:
        """Mirror a close/reopen into the module's own workspace key."""
        if case_uid_value.startswith(f"{MODULE_IT}:"):
            key = _EPROC_CASE_STATE_KEY
        elif case_uid_value.startswith(f"{MODULE_GST}:"):
            key = _GST_CASE_STATE_KEY
        else:
            return
        native = _native_from_uid(case_uid_value)
        state = self._vault.get_setting(key, {}) or {}
        state = dict(state) if isinstance(state, dict) else {}
        existing = state.get(native)
        entry = dict(existing) if isinstance(existing, dict) else {}
        entry["closed"] = bool(closed)
        state[native] = entry
        self._vault.update_setting(key, state)

    def _mirror_case_states(self, pairs) -> None:
        """Mirror several close/reopen pairs, one write per module key."""
        by_key: dict[str, dict] = {}
        for uid, closed in pairs or []:
            if uid.startswith(f"{MODULE_IT}:"):
                key = _EPROC_CASE_STATE_KEY
            elif uid.startswith(f"{MODULE_GST}:"):
                key = _GST_CASE_STATE_KEY
            else:
                continue
            native = _native_from_uid(uid)
            by_key.setdefault(key, {})[native] = bool(closed)
        for key, values in by_key.items():
            state = self._vault.get_setting(key, {}) or {}
            state = dict(state) if isinstance(state, dict) else {}
            for native, closed in values.items():
                existing = state.get(native)
                entry = dict(existing) if isinstance(existing, dict) else {}
                entry["closed"] = closed
                state[native] = entry
            self._vault.update_setting(key, state)

    def case_close_overrides(self) -> dict:
        return {
            uid: bool(entry.get("closed"))
            for uid, entry in self.get()["cases"].items()
            if "closed" in entry
        }

    # -- document overrides ---------------------------------------------

    def doc_replied(self, doc_uid: str) -> bool:
        entry = self.get()["docs"].get(doc_uid) or {}
        return bool(entry.get("replied"))

    def set_doc_replied(self, doc_uid: str, replied: bool) -> None:
        data = self.get()
        entry = data["docs"].setdefault(doc_uid, {})
        changed = bool(entry.get("replied")) != bool(replied) \
            or "replied" not in entry
        entry["replied"] = bool(replied)
        if changed:
            self._append_history(data, _history_case_uid(doc_uid),
                                 "replied" if replied else "unreplied",
                                 _native_from_uid(doc_uid))
        self.save(data)

    def set_docs_replied(self, replied_by_uid: dict) -> int:
        """Mark many documents replied/unreplied in one vault write."""
        if not replied_by_uid:
            return 0
        data = self.get()
        changed = 0
        seen: set[str] = set()
        for uid, replied in (replied_by_uid or {}).items():
            if not uid or uid in seen:
                continue
            seen.add(uid)
            entry = data["docs"].setdefault(uid, {})
            differs = bool(entry.get("replied")) != bool(replied) \
                or "replied" not in entry
            entry["replied"] = bool(replied)
            if differs:
                self._append_history(data, _history_case_uid(uid),
                                     "replied" if replied else "unreplied",
                                     _native_from_uid(uid))
                changed += 1
        if not changed:
            return 0
        self.save(data)
        return changed

    def set_doc_ignored(self, doc_uid: str, ignored: bool) -> None:
        data = self.get()
        entry = data["docs"].setdefault(doc_uid, {})
        changed = bool(entry.get("ignored")) != bool(ignored) \
            or "ignored" not in entry
        entry["ignored"] = bool(ignored)
        if changed:
            self._append_history(data, _history_case_uid(doc_uid),
                                 "ignored" if ignored else "unignored",
                                 _native_from_uid(doc_uid))
        self.save(data)

    def doc_overrides(self) -> dict:
        return {
            uid: {
                "replied": bool(entry.get("replied")),
                "ignored": bool(entry.get("ignored")),
            }
            for uid, entry in self.get()["docs"].items()
        }

    # -- manual hearing dates -------------------------------------------

    def hearings(self, case_uid_value: str) -> list:
        return list(self.get()["hearings"].get(case_uid_value) or [])

    def add_hearing(self, case_uid_value: str, date_label: str) -> None:
        date_label = (date_label or "").strip()
        if not date_label:
            return
        data = self.get()
        bucket = data["hearings"].setdefault(case_uid_value, [])
        if date_label not in bucket:
            bucket.append(date_label)
            self._append_history(data, case_uid_value, "hearing_added",
                                 date_label)
        self.save(data)

    def remove_hearing(self, case_uid_value: str, date_label: str) -> None:
        data = self.get()
        bucket = data["hearings"].get(case_uid_value) or []
        data["hearings"][case_uid_value] = [d for d in bucket if d != date_label]
        if date_label in bucket:
            self._append_history(data, case_uid_value, "hearing_removed",
                                 date_label)
        self.save(data)

    def record_hearing_change(self, case_uid_value: str, previous: str,
                              current: str) -> bool:
        """Archive a replaced next-hearing date so the calendar keeps it.

        The tab shows only the latest next-hearing date; every earlier date is
        kept in ``hearings`` and rendered by the adapters. Returns True when a
        previous date was archived.
        """
        prev = (previous or "").strip()
        cur = (current or "").strip()
        if not prev or not cur or prev == cur:
            return False
        data = self.get()
        bucket = data["hearings"].setdefault(case_uid_value, [])
        if prev in bucket:
            return False
        bucket.append(prev)
        self._append_history(data, case_uid_value, "hearing_added", prev)
        self.save(data)
        return True

    def all_hearings(self) -> dict:
        return dict(self.get()["hearings"])

    # -- per-case action history (schema 2) ------------------------------

    def _append_history(self, data: dict, case_uid_value: str, action: str,
                        label: str = "", ts: str = "") -> None:
        """Append one history entry in memory (caller calls ``save``)."""
        if action not in HISTORY_ACTIONS or not case_uid_value:
            return
        history = data.setdefault("history", {})
        if not isinstance(history, dict):
            history = {}
            data["history"] = history
        bucket = history.setdefault(case_uid_value, [])
        if not isinstance(bucket, list):
            bucket = []
            history[case_uid_value] = bucket
        bucket.append({
            "ts": (ts or "").strip() or datetime.now().strftime(_TS_FMT),
            "action": action,
            "label": (label or "").strip(),
        })
        if len(bucket) > _HISTORY_CAP:
            del bucket[:len(bucket) - _HISTORY_CAP]

    def add_history(self, case_uid_value: str, action: str, label: str = "",
                    ts: str = "") -> None:
        """Record one action against a case (no-op for unknown actions)."""
        if action not in HISTORY_ACTIONS or not case_uid_value:
            return
        data = self.get()
        self._append_history(data, case_uid_value, action, label, ts)
        self.save(data)

    def history(self, case_uid_value: str) -> list:
        """Action history for one case, newest first."""
        entries = self.get()["history"].get(case_uid_value) or []
        return [dict(entry) for entry in reversed(entries)]

    def all_history(self) -> dict:
        """Every case's history, newest first, keyed by case uid."""
        return {
            uid: [dict(entry) for entry in reversed(entries)]
            for uid, entries in self.get()["history"].items()
        }

    # -- ITAT cases -----------------------------------------------------

    def itat_cases(self) -> list:
        data = self.get()
        rows = data.get("itat_cases")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def save_itat_cases(self, rows: list) -> None:
        data = self.get()
        data["itat_cases"] = [r for r in rows if isinstance(r, dict)]
        self.save(data)

    def add_itat_case(self, case: dict) -> dict:
        data = self.get()
        rows = data.setdefault("itat_cases", [])
        rows.append(case)
        self.save(data)
        return case

    def update_itat_case(self, case_id: str, **fields) -> bool:
        data = self.get()
        for raw in data.get("itat_cases", []):
            if raw.get("id") == case_id:
                raw.update(fields)
                self.save(data)
                return True
        return False

    def delete_itat_case(self, case_id: str) -> bool:
        data = self.get()
        rows = data.get("itat_cases", [])
        new_rows = [r for r in rows if r.get("id") != case_id]
        if len(new_rows) == len(rows):
            return False
        data["itat_cases"] = new_rows
        self.save(data)
        return True

    # -- GSTAT cases -----------------------------------------------------

    def gstat_cases(self) -> list:
        data = self.get()
        rows = data.get("gstat_cases")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def save_gstat_cases(self, rows: list) -> None:
        data = self.get()
        data["gstat_cases"] = [r for r in rows if isinstance(r, dict)]
        self.save(data)

    def add_gstat_case(self, case: dict) -> dict:
        data = self.get()
        data.setdefault("gstat_cases", []).append(case)
        self.save(data)
        return case

    def update_gstat_case(self, case_id: str, **fields) -> bool:
        data = self.get()
        for raw in data.get("gstat_cases", []):
            if raw.get("id") == case_id:
                raw.update(fields)
                self.save(data)
                return True
        return False

    def delete_gstat_case(self, case_id: str) -> bool:
        data = self.get()
        rows = data.get("gstat_cases", [])
        new_rows = [r for r in rows if r.get("id") != case_id]
        if len(new_rows) == len(rows):
            return False
        data["gstat_cases"] = new_rows
        self.save(data)
        return True

    def gstat_form_options(self) -> dict:
        """Last bench / case-type / search-type lists read from the portal.

        Empty until the first successful read; the view falls back to its
        bundled lists until then.
        """
        rows = self.get().get("gstat_form_options")
        out = {}
        if isinstance(rows, dict):
            for key in ("bench", "case_type", "search_type"):
                opts = rows.get(key)
                out[key] = [
                    (str(o[0]), str(o[1])) for o in (opts or [])
                    if isinstance(o, (list, tuple)) and len(o) == 2
                ]
        return {
            "bench": out.get("bench", []),
            "case_type": out.get("case_type", []),
            "search_type": out.get("search_type", []),
            "fetched": str(rows.get("fetched") or "") if isinstance(rows, dict) else "",
        }

    def save_gstat_form_options(self, options: dict) -> dict:
        """Persist the portal dropdown lists (``{"bench"/"case_type"/... : [...]}``)."""
        data = self.get()
        kept = {}
        for key in ("bench", "case_type", "search_type"):
            kept[key] = [
                [str(o[0]), str(o[1])] for o in (options.get(key) or [])
                if isinstance(o, (list, tuple)) and len(o) == 2
            ]
        kept["fetched"] = datetime.now().strftime(_TS_FMT)
        data["gstat_form_options"] = kept
        self.save(data)
        return kept

    # -- CESTAT cases ----------------------------------------------------

    def cestat_cases(self) -> list:
        data = self.get()
        rows = data.get("cestat_cases")
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def save_cestat_cases(self, rows: list) -> None:
        data = self.get()
        data["cestat_cases"] = [r for r in rows if isinstance(r, dict)]
        self.save(data)

    def add_cestat_case(self, case: dict) -> dict:
        data = self.get()
        data.setdefault("cestat_cases", []).append(case)
        self.save(data)
        return case

    def update_cestat_case(self, case_id: str, **fields) -> bool:
        data = self.get()
        for raw in data.get("cestat_cases", []):
            if raw.get("id") == case_id:
                raw.update(fields)
                self.save(data)
                return True
        return False

    def delete_cestat_case(self, case_id: str) -> bool:
        data = self.get()
        rows = data.get("cestat_cases", [])
        new_rows = [r for r in rows if r.get("id") != case_id]
        if len(new_rows) == len(rows):
            return False
        data["cestat_cases"] = new_rows
        self.save(data)
        return True

    # -- matters ---------------------------------------------------------

    def matters(self) -> list:
        return [_matter_from(d) for d in self.get()["matters"]]

    def matter(self, matter_id: str):
        for matter in self.matters():
            if matter.id == matter_id:
                return matter
        return None

    def add_matter(self, client_pan: str, client_name: str, title: str,
                   description: str = "", created: str = "") -> Matter:
        data = self.get()
        matter = Matter(
            id=f"m_{uuid.uuid4().hex[:10]}",
            client_pan=(client_pan or "").strip().upper(),
            client_name=(client_name or "").strip(),
            title=(title or "").strip() or "Untitled matter",
            description=description or "",
            created=created or "",
        )
        data["matters"].append({
            "id": matter.id,
            "client_pan": matter.client_pan,
            "client_name": matter.client_name,
            "title": matter.title,
            "description": matter.description,
            "created": matter.created,
        })
        self.save(data)
        return matter

    def update_matter(self, matter_id: str, **fields) -> bool:
        data = self.get()
        for raw in data["matters"]:
            if raw.get("id") == matter_id:
                for key in ("client_pan", "client_name", "title",
                            "description", "created"):
                    if key in fields:
                        value = fields[key]
                        raw[key] = value.strip().upper() if key == "client_pan" else value
                self.save(data)
                return True
        return False

    def delete_matter(self, matter_id: str) -> None:
        data = self.get()
        data["matters"] = [m for m in data["matters"] if m.get("id") != matter_id]
        data["fee"] = [f for f in data["fee"] if f.get("matter_id") != matter_id]
        for entry in data["cases"].values():
            if entry.get("matter_id") == matter_id:
                entry.pop("matter_id", None)
        self.save(data)

    # -- case <-> matter links ------------------------------------------

    def case_matter_id(self, case_uid_value: str) -> str:
        entry = self.get()["cases"].get(case_uid_value) or {}
        return entry.get("matter_id", "") or ""

    def link_case(self, case_uid_value: str, matter_id: str) -> None:
        data = self.get()
        previous = self.case_matter_id(case_uid_value)
        if matter_id:
            data["cases"].setdefault(case_uid_value, {})["matter_id"] = matter_id
        else:
            entry = data["cases"].get(case_uid_value)
            if entry is not None:
                entry.pop("matter_id", None)
        if (previous or "") != (matter_id or ""):
            self._append_history(data, case_uid_value,
                                 "linked" if matter_id else "unlinked",
                                 matter_id or previous)
        self.save(data)

    def case_matter_map(self) -> dict:
        return {
            uid: entry.get("matter_id", "")
            for uid, entry in self.get()["cases"].items()
            if entry.get("matter_id")
        }

    # -- fees / billing / reimbursements ---------------------------------

    def fees(self, matter_id: str = "") -> list:
        entries = [_fee_from(d) for d in self.get()["fee"]]
        if matter_id:
            return [e for e in entries if e.matter_id == matter_id]
        return entries

    def add_fee(self, matter_id: str, kind: str, label: str, amount: float,
                status: str, date: str = "", note: str = "") -> FeeEntry:
        kind = kind if kind in FEE_KINDS else "fee"
        status = status if status in FEE_STATUSES else "outstanding"
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            amount = 0.0
        data = self.get()
        entry = FeeEntry(
            id=f"f_{uuid.uuid4().hex[:10]}",
            matter_id=matter_id,
            kind=kind,
            label=(label or "").strip() or FEE_KINDS[0],
            amount=amount,
            status=status,
            date=date or "",
            note=note or "",
        )
        data["fee"].append({
            "id": entry.id,
            "matter_id": entry.matter_id,
            "kind": entry.kind,
            "label": entry.label,
            "amount": entry.amount,
            "status": entry.status,
            "date": entry.date,
            "note": entry.note,
        })
        self.save(data)
        return entry

    def update_fee(self, fee_id: str, **fields) -> bool:
        data = self.get()
        for raw in data["fee"]:
            if raw.get("id") == fee_id:
                for key in ("kind", "label", "amount", "status", "date", "note"):
                    if key in fields:
                        raw[key] = fields[key]
                if raw.get("kind") not in FEE_KINDS:
                    raw["kind"] = "fee"
                if raw.get("status") not in FEE_STATUSES:
                    raw["status"] = "outstanding"
                try:
                    raw["amount"] = float(raw.get("amount", 0.0))
                except (TypeError, ValueError):
                    raw["amount"] = 0.0
                self.save(data)
                return True
        return False

    def delete_fee(self, fee_id: str) -> None:
        data = self.get()
        data["fee"] = [f for f in data["fee"] if f.get("id") != fee_id]
        self.save(data)


def _matter_from(raw: dict) -> Matter:
    return Matter(
        id=raw.get("id", ""),
        client_pan=raw.get("client_pan", ""),
        client_name=raw.get("client_name", ""),
        title=raw.get("title", ""),
        description=raw.get("description", ""),
        created=raw.get("created", ""),
    )


def _fee_from(raw: dict) -> FeeEntry:
    try:
        amount = float(raw.get("amount", 0.0))
    except (TypeError, ValueError):
        amount = 0.0
    return FeeEntry(
        id=raw.get("id", ""),
        matter_id=raw.get("matter_id", ""),
        kind=raw.get("kind", "fee"),
        label=raw.get("label", ""),
        amount=amount,
        status=raw.get("status", "outstanding"),
        date=raw.get("date", ""),
        note=raw.get("note", ""),
    )
