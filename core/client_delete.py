"""core/client_delete.py — B-40 WS-3 cascade delete for a client.

Deleting a client must not leave anything behind that still refers to it:

* litigation matters, their fee/billing entries, case/document/hearing
  overrides and per-case history (``settings.litigation``, schema 1 and 2),
  plus the manually kept ITAT case list (``settings.litigation.itat_cases``),
* IT case close flags (``settings.eproc_case_state``),
* the GST vault key (``settings.gst_case_state``) when WS-2 writes one,
* download history, return-status timeline and the tax-audit flag,
* auto-fetch scope / queue entries (the ``enabled`` switch is never touched),
* the client's ``log_history.json`` entries, and
* the client's own folder in the download root.

Design rules (see ``PlansofThisProject/B-40_ws3_cascade_delete.md``):

* Discovery (:func:`inventory_client`), in-memory removal
  (:func:`purge_client_data`) and disk work (:func:`handle_client_folders`)
  are separate functions so each can be tested on its own.
* Nothing raises because a piece is missing — a missing key is a no-op and a
  missing folder is ``skipped``. A *real* disk failure is reported with its
  error text and the folder is left exactly where it was.
* One vault write per batch: :func:`delete_clients` saves the whole document
  once, after every client in the batch has been purged.
* A second run is a no-op.

Every client-specific key is matched on a boundary — ``KEY:`` inside a case
uid and ``KEY-`` inside a folder name — so ``GSTLOGIN01`` never matches
``GSTLOGIN010`` and ``AABCP1234F`` never matches ``AABCP1234F2-Sample``.
"""

from __future__ import annotations

import copy
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime

__all__ = [
    "ClientKeys",
    "ClientInventory",
    "FolderOutcome",
    "DeletedClientReport",
    "normalise_key",
    "folder_safe",
    "is_keyed_by",
    "folder_matches",
    "client_keys",
    "folder_keys",
    "inventory_client",
    "purge_client_data",
    "handle_client_folders",
    "delete_clients",
    "client_inventories",
    "client_folder_prefix",
    "result_message",
    "QUARANTINE_DIR_NAME",
    "MODES",
]

#: Folder created inside the download root to hold moved client folders.
QUARANTINE_DIR_NAME = "_Deleted Clients"

#: How the client's folder is handled on disk.
MODE_QUARANTINE = "quarantine"
MODE_DELETE = "delete"
MODES = (MODE_QUARANTINE, MODE_DELETE)

# Characters a Windows file name cannot contain, plus control characters.
_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

# Settings namespaces the cascade reads. Kept as module constants so a test
# (or a future sibling workstream) can see every key this module touches.
_SETTINGS_KEY = "settings"
_LITIGATION = "litigation"
_EPROC_CASE_STATE = "eproc_case_state"
_GST_CASE_STATE = "gst_case_state"       # written by B-40 WS-2; absent today
_EPROC_AUTOFETCH = "eproc_autofetch"
_DOC_DOWNLOADS = "doc_downloads"          # not written today; purged defensively
_DOWNLOAD_HISTORY = "download_history"
_RETURN_STATUS = "return_status_history"
_AUDIT_APPLICABLE = "audit_applicable"


# ---------------------------------------------------------------------------
# Key helpers — the only rules allowed to compare keys, uids and folder names
# ---------------------------------------------------------------------------

def normalise_key(value) -> str:
    """``str(value).strip().upper()``; ``""`` for ``None``."""
    if value is None:
        return ""
    return str(value).strip().upper()


def folder_safe(text: str) -> str:
    """Upper-cased text with path-forbidden characters and whitespace removed.

    Mirrors the app's ``name_safe`` rule (``app.py``, ``"".join(c if
    c.isalnum() or c in " _-" else "")``) except that spaces are dropped too,
    so a legacy folder renamed by hand still matches its client. PANs and GST
    usernames are alphanumeric, so for them this only upper-cases.
    """
    text = _UNSAFE_CHARS.sub("", str(text or ""))
    return re.sub(r"\s+", "", text).upper()


def is_keyed_by(uid: str, key: str) -> bool:
    """True when ``uid`` is exactly ``key`` or starts with ``KEY:``.

    The whole segment before the colon must match, so a key ``GSTLOGIN01``
    does not swallow ``GSTLOGIN010:01``.
    """
    k = normalise_key(key)
    if not k or not isinstance(uid, str):
        return False
    u = uid.strip().upper()
    return u == k or u.startswith(k + ":")


def folder_matches(folder_name: str, key: str) -> bool:
    """True when ``folder_name`` is ``KEY`` or ``KEY-<anything>``.

    Requires the literal ``-`` after the key, so ``AABCP1234F2-Sample`` and
    ``AABCP1234FGH-Sample`` never match ``AABCP1234F``.
    """
    k = folder_safe(key)
    if not k or not folder_name:
        return False
    n = folder_safe(folder_name)
    return n == k or n.startswith(k + "-")


@dataclass(frozen=True)
class ClientKeys:
    """The identities one client is stored under."""

    assessee_id: str
    name: str = ""
    pan: str = ""            # normalised; "" for a GST-only / TDS-only client
    gst_username: str = ""   # normalised


def client_keys(record: dict) -> ClientKeys:
    """Build :class:`ClientKeys` from a *raw* vault assessee dict (no decrypt)."""
    record = record or {}
    return ClientKeys(
        assessee_id=str(record.get("id") or ""),
        name=str(record.get("name") or "").strip(),
        pan=normalise_key(record.get("pan")),
        gst_username=normalise_key(record.get("gst_username")),
    )


def folder_keys(keys: ClientKeys) -> list:
    """``[PAN, GST username]`` in matching order, duplicates and blanks dropped."""
    out = []
    for value in (keys.pan, keys.gst_username):
        k = normalise_key(value)
        if k and k not in out:
            out.append(k)
    return out


def _autofetch_keys(keys: ClientKeys) -> list:
    """Auto-fetch queue/scope identities: the PAN and ``GST:<username>``.

    Matches ``automation/eproc_scheduler.client_key``; the bare GST username
    is included as well so a hand-edited list is still cleaned.
    """
    out = list(folder_keys(keys))
    if keys.gst_username and f"GST:{keys.gst_username}" not in out:
        out.append(f"GST:{keys.gst_username}")
    return out


def _uid_matches_client(uid, keys: ClientKeys, client_folder: str = "") -> bool:
    """True when a litigation uid (``it:``, ``gst:``, ``itat:``, …) is this client's.

    ``<module>:<rest>`` is matched by any key of the client (PAN or GST
    username). For a folder-keyed module such as GST, a uid built from the
    client's own folder prefix (``gst:<PAN>-<Name>:01``) matches too — that is
    exactly how the hub builds a GST uid when the folder is PAN-named.
    """
    if not isinstance(uid, str):
        return False
    module, sep, rest = uid.strip().partition(":")
    if not sep:
        return False
    candidates = folder_keys(keys)
    if module.lower() == "gst" and client_folder:
        candidates = candidates + [normalise_key(client_folder)]
    return any(is_keyed_by(rest, k) for k in candidates)


def _record_pan(record: dict) -> str:
    return normalise_key((record or {}).get("client_pan"))


def _matter_matches(record: dict, keys: ClientKeys, client_folder: str = "") -> bool:
    candidates = folder_keys(keys)
    if client_folder:
        candidates = candidates + [normalise_key(client_folder)]
    return _record_pan(record) in candidates


# ---------------------------------------------------------------------------
# Report shapes
# ---------------------------------------------------------------------------

@dataclass
class ClientInventory:
    """What still refers to one client, found *before* anything is removed."""

    keys: ClientKeys
    matters: list = field(default_factory=list)          # matter ids
    fees: list = field(default_factory=list)             # fee ids
    case_overrides: list = field(default_factory=list)   # litigation.cases uids
    doc_overrides: list = field(default_factory=list)    # litigation.docs uids
    hearings: list = field(default_factory=list)         # litigation.hearings uids
    history: list = field(default_factory=list)          # litigation.history uids
    itat_cases: list = field(default_factory=list)       # litigation.itat_cases ids
    eproc_case_state: list = field(default_factory=list)  # native IT case ids
    gst_case_state: list = field(default_factory=list)   # gst_case_state uids
    handler_keys: list = field(default_factory=list)     # matching folder names on disk
    download_history: bool = False   # download_history[PAN] present
    return_status: bool = False      # return_status_history[PAN] present
    audit_flags: bool = False        # audit_applicable[PAN] present
    doc_state: bool = False          # settings.doc_downloads has a PAN entry
    autofetch_scope: bool = False    # eproc_autofetch scope/queue reference
    log_history: bool = False        # log_history.json has a PAN entry

    @property
    def total_records(self) -> int:
        """Number of stored records (everything except folders)."""
        return (len(self.matters) + len(self.fees) + len(self.case_overrides)
                + len(self.doc_overrides) + len(self.hearings)
                + len(self.history) + len(self.itat_cases)
                + len(self.eproc_case_state) + len(self.gst_case_state)
                + sum(1 for flag in (self.download_history, self.return_status,
                                     self.audit_flags, self.doc_state,
                                     self.autofetch_scope, self.log_history)
                      if flag))

    @property
    def closed_flags(self) -> int:
        """Case-close style flags: litigation cases + e-Proceedings state."""
        return len(self.case_overrides) + len(self.eproc_case_state)


@dataclass
class FolderOutcome:
    """What happened to one folder."""

    path: str
    ok: bool
    action: str              # "quarantined" | "deleted" | "skipped" | "failed"
    destination: str = ""    # quarantine path when action == "quarantined"
    error: str = ""          # plain-English reason when failed


@dataclass
class DeletedClientReport:
    """Everything done for one deleted client."""

    keys: ClientKeys
    inventory: ClientInventory
    removed: dict = field(default_factory=dict)   # key -> count actually removed
    folders: list = field(default_factory=list)   # [FolderOutcome]
    warnings: list = field(default_factory=list)  # plain-English strings
    roster_removed: bool = False


# ---------------------------------------------------------------------------
# Discovery (read-only)
# ---------------------------------------------------------------------------

def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _find_folders(root: str, keys: ClientKeys) -> list:
    """Direct child folders of ``root`` that belong to this client.

    Never follows symlinks, never leaves the real download root, and only
    looks at PAN / GST username prefixes with the ``-`` boundary.
    """
    if not root or not os.path.isdir(root):
        return []
    try:
        real_root = os.path.realpath(root)
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    wanted = folder_keys(keys)
    found = []
    for entry in entries:
        if not any(folder_matches(entry, k) for k in wanted):
            continue
        full = os.path.join(root, entry)
        try:
            if os.path.islink(full) or not os.path.isdir(full):
                continue
            if os.path.dirname(os.path.realpath(full)) != real_root:
                continue
        except OSError:
            continue
        found.append(entry)
    return found


def _client_folder_name(root: str, folder_name: str) -> str:
    """The prefix ``build_cases`` reads from a folder (``<KEY>-<Name>`` → ``<KEY>``)."""
    _ = root
    return normalise_key(folder_name.split("-", 1)[0]) if folder_name else ""


def inventory_client(vault, keys: ClientKeys, *, root: str = "",
                     log_store=None) -> ClientInventory:
    """Read-only scan of everything that still refers to ``keys``.

    Works from one raw-vault read; no value is decrypted. Safe to call
    before showing the confirmation dialog.
    """
    raw = _as_dict(vault._get_raw())
    settings = _as_dict(raw.get(_SETTINGS_KEY))
    litigation = _as_dict(settings.get(_LITIGATION))

    inv = ClientInventory(keys=keys)
    folders = _find_folders(root, keys) if root else []
    inv.handler_keys = folders
    client_folder = _client_folder_name(root, folders[0]) if folders else ""

    for matter in _as_list(litigation.get("matters")):
        if isinstance(matter, dict) and _matter_matches(matter, keys, client_folder):
            inv.matters.append(str(matter.get("id") or ""))
    matter_ids = {m for m in inv.matters if m}
    for fee in _as_list(litigation.get("fee")):
        if isinstance(fee, dict) and str(fee.get("matter_id") or "") in matter_ids:
            inv.fees.append(str(fee.get("id") or ""))

    for name, bucket in (("case_overrides", litigation.get("cases")),
                         ("doc_overrides", litigation.get("docs")),
                         ("hearings", litigation.get("hearings")),
                         ("history", litigation.get("history"))):
        for uid in _as_dict(bucket):
            if _uid_matches_client(uid, keys, client_folder):
                getattr(inv, name).append(uid)

    for row in _as_list(litigation.get("itat_cases")):
        if isinstance(row, dict):
            if (_record_pan(row) in folder_keys(keys)
                    or _uid_matches_client(f"itat:{row.get('id') or ''}", keys)):
                inv.itat_cases.append(str(row.get("id") or ""))

    for native in _as_dict(settings.get(_EPROC_CASE_STATE)):
        if any(is_keyed_by(native, k) for k in folder_keys(keys)):
            inv.eproc_case_state.append(native)

    for uid in _as_dict(settings.get(_GST_CASE_STATE)):
        if _uid_matches_client(uid, keys, client_folder):
            inv.gst_case_state.append(uid)

    pan = keys.pan
    if pan:
        inv.download_history = pan in _as_dict(raw.get(_DOWNLOAD_HISTORY))
        inv.return_status = pan in _as_dict(raw.get(_RETURN_STATUS))
        inv.audit_flags = pan in _as_dict(raw.get(_AUDIT_APPLICABLE))
        inv.doc_state = pan in _as_dict(settings.get(_DOC_DOWNLOADS))
        if log_store is not None:
            try:
                inv.log_history = bool(log_store.get(pan))
            except Exception:
                inv.log_history = False

    autofetch = _as_dict(settings.get(_EPROC_AUTOFETCH))
    wanted = set(_autofetch_keys(keys))
    for bucket in ("scope_pans", "queue_remaining"):
        for entry in _as_list(autofetch.get(bucket)):
            if normalise_key(entry) in wanted:
                inv.autofetch_scope = True
    return inv


# ---------------------------------------------------------------------------
# Pure purge (in-memory document; nothing saved here)
# ---------------------------------------------------------------------------

_PAN_KEYS = (_DOWNLOAD_HISTORY, _RETURN_STATUS, _AUDIT_APPLICABLE)


def purge_client_data(raw: dict, keys: ClientKeys,
                      client_folder: str = "") -> tuple[dict, dict, list]:
    """Return ``(document, removed, warnings)`` with one client removed.

    ``raw`` is never modified. ``document`` has the same shape the vault
    already stores (schema 1 or 2 of ``settings.litigation``), so the caller
    saves it once with ``vault._save_raw``. ``removed`` counts what actually
    went; a key with nothing to remove is absent, which is what makes a
    second run report nothing.

    ``client_folder`` is the folder prefix ``build_cases`` reads for the
    client (``AABCP1234F`` for ``AABCP1234F-Sample Client``) when it differs
    from the PAN / GST username; the app passes it because a GST hub uid is
    built from it.
    """
    doc = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    removed: dict = {}
    warnings: list = []
    client_folder = normalise_key(client_folder)

    def _bump(name: str, count: int = 1) -> None:
        if count:
            removed[name] = removed.get(name, 0) + count

    # -- roster --------------------------------------------------------
    assessees = _as_list(doc.get("assessees"))
    kept = [a for a in assessees if str((a or {}).get("id") or "") != keys.assessee_id]
    if len(kept) != len(assessees) and keys.assessee_id:
        doc["assessees"] = kept
        _bump("roster", 1)

    settings = doc.get(_SETTINGS_KEY)
    if not isinstance(settings, dict):
        settings = {}
        if doc.get(_SETTINGS_KEY) is not None:
            doc[_SETTINGS_KEY] = settings

    litigation = settings.get(_LITIGATION)
    if isinstance(litigation, dict):
        _purge_litigation(litigation, keys, client_folder, _bump, warnings)

    # -- case-close flags ----------------------------------------------
    state = settings.get(_EPROC_CASE_STATE)
    if isinstance(state, dict):
        keys_out = [k for k in state if any(is_keyed_by(k, fk) for fk in folder_keys(keys))]
        for k in keys_out:
            state.pop(k, None)
        _bump("eproc_case_state", len(keys_out))

    gst_state = settings.get(_GST_CASE_STATE)
    if isinstance(gst_state, dict):
        uids = [u for u in gst_state if _uid_matches_client(u, keys, client_folder)]
        for u in uids:
            gst_state.pop(u, None)
        _bump("gst_case_state", len(uids))

    # -- per-PAN settings and history -----------------------------------
    pan = keys.pan
    if pan:
        doc_downloads = settings.get(_DOC_DOWNLOADS)
        if isinstance(doc_downloads, dict) and pan in doc_downloads:
            doc_downloads.pop(pan, None)
            _bump("doc_downloads", 1)

        for bucket in _PAN_KEYS:
            data = doc.get(bucket)
            if isinstance(data, dict) and pan in data:
                data.pop(pan, None)
                _bump(bucket, 1)

    # -- auto-fetch scope / queue (never the "enabled" switch) -----------
    autofetch = settings.get(_EPROC_AUTOFETCH)
    if isinstance(autofetch, dict):
        wanted = set(_autofetch_keys(keys))
        touched = 0
        for bucket in ("scope_pans", "queue_remaining"):
            entries = autofetch.get(bucket)
            if isinstance(entries, list):
                before = len(entries)
                autofetch[bucket] = [
                    e for e in entries if normalise_key(e) not in wanted]
                touched += before - len(autofetch[bucket])
        _bump("autofetch_scope", min(1, touched))

    return doc, removed, warnings


def _purge_litigation(litigation: dict, keys: ClientKeys, client_folder: str,
                      bump, warnings: list) -> None:
    """Remove this client's matters, fees, overrides, history and ITAT rows."""
    candidate_keys = folder_keys(keys) + ([client_folder] if client_folder else [])

    matters = litigation.get("matters")
    removed_ids = set()
    if isinstance(matters, list):
        kept = []
        for matter in matters:
            if isinstance(matter, dict) and _record_pan(matter) in candidate_keys:
                removed_ids.add(str(matter.get("id") or ""))
            else:
                kept.append(matter)
        if len(kept) != len(matters):
            litigation["matters"] = kept
            bump("matters", len(matters) - len(kept))

    fees = litigation.get("fee")
    if isinstance(fees, list):
        kept = [f for f in fees
                if not (isinstance(f, dict) and str(f.get("matter_id") or "") in removed_ids)]
        if len(kept) != len(fees):
            litigation["fee"] = kept
            bump("fees", len(fees) - len(kept))

    for name in ("cases", "docs", "hearings", "history"):
        bucket = litigation.get(name)
        if not isinstance(bucket, dict):
            continue
        gone = [uid for uid in bucket
                if _uid_matches_client(uid, keys, client_folder)]
        for uid in gone:
            bucket.pop(uid, None)
        bump(name, len(gone))

    # A case linked to a matter of this client that the uid rule did not
    # catch belongs to someone else — a data error, flagged not deleted.
    cases = litigation.get("cases")
    if isinstance(cases, dict) and removed_ids:
        for uid, entry in cases.items():
            if isinstance(entry, dict) and str(entry.get("matter_id") or "") in removed_ids:
                warnings.append(
                    f"A case update ({uid}) is still linked to a deleted matter "
                    "but belongs to a different client, so it was left as it is.")

    rows = litigation.get("itat_cases")
    if isinstance(rows, list):
        kept = []
        for row in rows:
            if isinstance(row, dict) and (
                    _record_pan(row) in candidate_keys
                    or _uid_matches_client(f"itat:{row.get('id') or ''}", keys)):
                continue
            kept.append(row)
        if len(kept) != len(rows):
            litigation["itat_cases"] = kept
            bump("itat_cases", len(rows) - len(kept))


# ---------------------------------------------------------------------------
# Disk: quarantine (default) or delete the client folders
# ---------------------------------------------------------------------------

def _plain_error(exc: BaseException) -> str:
    """A message a CA can act on, with the system's own words appended."""
    text = str(exc).strip() or type(exc).__name__
    if isinstance(exc, PermissionError):
        reason = "Windows or the folder's permissions stopped the move"
    elif isinstance(exc, FileNotFoundError):
        reason = "The folder or a file inside it disappeared"
    elif isinstance(exc, OSError):
        if getattr(exc, "errno", None) in (28, 112):
            reason = "There is not enough free space on the download drive"
        else:
            reason = "The computer reported a problem"
    else:
        reason = "An unexpected problem occurred"
    return f"{reason}: {text}"


def _free_destination(parent: str, name: str) -> str:
    target = os.path.join(parent, name)
    if not os.path.exists(target):
        return target
    for n in range(2, 100):
        target = os.path.join(parent, f"{name}-{n}")
        if not os.path.exists(target):
            return target
    raise OSError(f"No free name left in {parent} for {name}")


def _refuse_reason(name: str) -> str:
    """Why ``name`` is not a folder this function may touch ("" when it is fine)."""
    if not isinstance(name, str) or not name.strip():
        return "The folder name is empty."
    if os.path.basename(name) != name or name in (".", ".."):
        return "The name is a path, not a folder inside the download folder."
    if name.startswith("_"):
        return "Folders starting with an underscore are managed by the app."
    if name == QUARANTINE_DIR_NAME:
        return "The _Deleted Clients folder itself is never moved."
    return ""


def handle_client_folders(root: str, folder_names: list, *,
                          mode: str = MODE_QUARANTINE,
                          now: datetime | None = None,
                          quarantine_dir_name: str = QUARANTINE_DIR_NAME,
                          ) -> list:
    """Move (or, in ``delete`` mode, erase) the client's folders.

    ``quarantine`` moves each folder to
    ``<root>/_Deleted Clients/<folder>-<YYYYMMDD-HHMMSS>/`` on the same
    volume; a name clash gets ``-2``, ``-3``, … A move that fails leaves the
    folder exactly where it was and is reported as ``failed`` — there is
    never a fallback to deleting it. ``delete`` is only reachable through
    the dialog's explicit double opt-in.
    """
    if mode not in MODES:
        raise ValueError(f"Unknown folder mode {mode!r}; use one of {MODES}")
    outcomes = []
    if not root or not os.path.isdir(root):
        return outcomes
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    real_root = os.path.realpath(root)

    for name in folder_names or []:
        reason = _refuse_reason(name)
        if reason:
            outcomes.append(FolderOutcome(path=str(name), ok=False,
                                          action="failed", error=reason))
            continue
        src = os.path.join(root, name)
        try:
            if os.path.islink(src):
                outcomes.append(FolderOutcome(
                    path=src, ok=False, action="failed",
                    error="This is a link to somewhere else, so it was left alone."))
                continue
            if not os.path.isdir(src):
                outcomes.append(FolderOutcome(path=src, ok=True, action="skipped"))
                continue
            if os.path.dirname(os.path.realpath(src)) != real_root:
                outcomes.append(FolderOutcome(
                    path=src, ok=False, action="failed",
                    error="This folder points outside the download folder, so it was left alone."))
                continue
        except OSError as exc:
            outcomes.append(FolderOutcome(path=src, ok=False, action="failed",
                                          error=_plain_error(exc)))
            continue

        if mode == MODE_DELETE:
            outcomes.append(_delete_folder(src))
            continue

        quarantine_root = os.path.join(root, quarantine_dir_name)
        try:
            os.makedirs(quarantine_root, exist_ok=True)
            target = _free_destination(quarantine_root, f"{name}-{stamp}")
            shutil.move(src, target)
        except OSError as exc:
            outcomes.append(FolderOutcome(path=src, ok=False, action="failed",
                                          error=_plain_error(exc)))
            continue
        outcomes.append(FolderOutcome(path=src, ok=True, action="quarantined",
                                      destination=target))
    return outcomes


def _delete_folder(src: str) -> FolderOutcome:
    failures = []

    def _onexc(func, path, exc):
        failures.append(f"{path}: {exc}")

    try:
        # Python 3.12+ runs every failure through onexc and keeps going, so
        # one locked file does not hide the others.
        shutil.rmtree(src, onexc=_onexc)
    except TypeError:      # Python < 3.12 has no onexc
        try:
            shutil.rmtree(src, onerror=lambda f, p, e: failures.append(f"{p}: {e}"))
        except OSError as exc:
            return FolderOutcome(path=src, ok=False, action="failed",
                                 error=_plain_error(exc))
    except OSError as exc:
        return FolderOutcome(path=src, ok=False, action="failed",
                             error=_plain_error(exc))
    if failures:
        return FolderOutcome(
            path=src, ok=False, action="failed",
            error="Some files could not be erased: " + "; ".join(failures[:3]))
    return FolderOutcome(path=src, ok=True, action="deleted")


# ---------------------------------------------------------------------------
# The one orchestrator the app calls
# ---------------------------------------------------------------------------

def delete_clients(vault, ids, *, root: str = "", permanent: bool = False,
                   quarantine: bool = True, log_store=None,
                   now: datetime | None = None) -> list:
    """Delete ``ids`` from the vault, their records and their folders.

    ``permanent=True`` erases the folders (the dialog's opt-in); the default
    moves them to ``_Deleted Clients``. ``quarantine=False`` leaves the
    folders alone entirely. Passing both ``permanent=True`` and
    ``quarantine=False`` is a programming error (:class:`ValueError`).

    Returns one :class:`DeletedClientReport` per client that was found, in
    the order given by ``ids``. Unknown ids are ignored. The vault is written
    **once** for the whole batch.
    """
    if permanent and not quarantine:
        raise ValueError("Cannot both keep the folders and erase them.")
    mode = MODE_DELETE if permanent else MODE_QUARANTINE

    wanted = [str(i) for i in (ids or []) if i]
    if not wanted:
        return []

    raw = _as_dict(vault._get_raw())
    by_id = {str(a.get("id") or ""): a for a in _as_list(raw.get("assessees"))
             if isinstance(a, dict)}

    reports = []
    working = raw
    saved = False
    for assessee_id in wanted:
        record = by_id.get(assessee_id)
        if record is None:
            continue
        keys = client_keys(record)
        inventory = inventory_client(vault, keys, root=root, log_store=log_store)
        report = DeletedClientReport(keys=keys, inventory=inventory)
        client_folder = _client_folder_name(root, inventory.handler_keys[0]) \
            if inventory.handler_keys else ""

        working, removed, warnings = purge_client_data(
            working, keys, client_folder=client_folder)
        report.removed = removed
        report.warnings.extend(warnings)
        report.roster_removed = bool(removed.get("roster"))

        # Folders can only be touched when the roster entry really went.
        if not report.roster_removed:
            continue
        reports.append(report)

    if not reports:
        return []

    changed = (working != raw)
    if changed:
        try:
            vault._save_raw(working)
            saved = True
        except OSError as exc:
            for report in reports:
                report.roster_removed = False
                report.removed.pop("roster", None)
                report.warnings.append(
                    f"The client could not be removed from the vault ({_plain_error(exc)}). "
                    "Nothing was changed.")
            return reports

    for report in reports:
        if quarantine and not saved:
            continue
        _finish_report(report, root, mode, now, log_store)
    return reports


def _finish_report(report: DeletedClientReport, root: str, mode: str,
                   now, log_store) -> None:
    """Disk + log-history work for one client, after the vault was saved."""
    names = list(report.inventory.handler_keys)
    if names and (not root or not os.path.isdir(root)):
        report.warnings.append(
            "The download folder could not be found, so the client's folder "
            "was left where it is.")
    else:
        report.folders = handle_client_folders(root, names, mode=mode, now=now)
        for outcome in report.folders:
            if outcome.action in ("quarantined", "deleted"):
                report.removed["folders"] = report.removed.get("folders", 0) + 1
            elif outcome.action == "failed":
                report.warnings.append(
                    f"The folder {os.path.basename(outcome.path)!r} was left where "
                    f"it is: {outcome.error}")

    pan = report.keys.pan
    if log_store is not None and pan and report.inventory.log_history:
        try:
            if log_store.delete(pan):
                report.removed["log_history"] = 1
        except Exception as exc:      # never fail a delete over the log file
            report.warnings.append(
                f"The run history file could not be updated: {exc}. "
                "Delete log_history.json by hand if you want it gone.")


def client_folder_prefix(root: str, vault, assessee_id: str) -> str:
    """The folder prefix the workspaces read for this client (``""`` if none).

    ``build_cases`` splits a client folder on its first ``-`` and uses that as
    the key for GST hover uids, so a GST client whose folder is named after
    the PAN has uids like ``gst:AABCP1234F:01`` even though the GST username
    is different. The delete path needs the same prefix.
    """
    raw = _as_dict(vault._get_raw())
    for record in _as_list(raw.get("assessees")):
        if isinstance(record, dict) and str(record.get("id") or "") == str(assessee_id):
            folders = _find_folders(root, client_keys(record))
            return _client_folder_name(root, folders[0]) if folders else ""
    return ""


def client_inventories(vault, ids, *, root: str = "", log_store=None) -> list:
    """Inventories for the pre-delete dialog; unknown ids are skipped."""
    raw = _as_dict(vault._get_raw())
    by_id = {str(a.get("id") or ""): a for a in _as_list(raw.get("assessees"))
             if isinstance(a, dict)}
    out = []
    for assessee_id in ids or []:
        record = by_id.get(str(assessee_id))
        if record is None:
            continue
        keys = client_keys(record)
        inv = inventory_client(vault, keys, root=root, log_store=log_store)
        client_folder = _client_folder_name(root, inv.handler_keys[0]) \
            if inv.handler_keys else ""
        # Preview what the purge would find with the folder-aware rule too:
        # a GST uid built from the folder prefix is still this client's.
        if client_folder:
            settings = _as_dict(raw.get(_SETTINGS_KEY))
            litigation = _as_dict(settings.get(_LITIGATION))
            for name in ("case_overrides", "doc_overrides", "hearings", "history"):
                bucket = _as_dict(litigation.get(
                    {"case_overrides": "cases", "doc_overrides": "docs",
                     "hearings": "hearings", "history": "history"}[name]))
                extra = [u for u in bucket
                         if u not in getattr(inv, name)
                         and _uid_matches_client(u, keys, client_folder)]
                getattr(inv, name).extend(extra)
        out.append(inv)
    return out


# ---------------------------------------------------------------------------
# Plain-English result text for the app's message box
# ---------------------------------------------------------------------------

def _plural(count: int, one: str, many: str = "") -> str:
    return one if count == 1 else (many or one + "s")


def result_message(reports: list) -> tuple:
    """``(title, body, has_warnings)`` for the message shown after a delete.

    Quarantine destinations and warnings are listed in plain English; the
    body is deliberately short enough to read at a glance.
    """
    reports = [r for r in reports or []]
    removed = [r for r in reports if r.roster_removed]
    kept = [r for r in reports if not r.roster_removed]
    lines = []
    warnings = []
    for report in removed:
        name = report.keys.name or report.keys.pan or report.keys.gst_username
        tag = report.keys.pan or report.keys.gst_username or ""
        label = f"{name} ({tag})" if tag else name
        moved = [f for f in report.folders if f.action == "quarantined"]
        erased = [f for f in report.folders if f.action == "deleted"]
        extra = []
        if moved:
            extra.append("folder moved to: " + "; ".join(f.destination for f in moved))
        if erased:
            extra.append("folder erased")
        lines.append(f"{label}: {extra[0] if extra else 'folder left in place'}")
        if len(extra) > 1:
            lines.append("    " + extra[1])
        warnings.extend(report.warnings)
    for report in kept:
        name = report.keys.name or report.keys.pan or report.keys.gst_username
        warnings.append(f"{name} could not be removed.")
        warnings.extend(report.warnings)

    count = len(removed)
    title = ("Nothing was deleted" if not count
             else f"{count} {_plural(count, 'client')} deleted")
    body = []
    if lines:
        body.append("\n".join(lines))
    if warnings:
        body.append("Warnings:\n" + "\n".join(f"- {w}" for w in warnings))
    return title, "\n\n".join(body), bool(warnings) or bool(kept)



def folder_names_for(vault, ids, *, root: str) -> dict:
    """``{assessee_id: [folder names]}`` — for the dialog before it deletes."""
    raw = _as_dict(vault._get_raw())
    by_id = {str(a.get("id") or ""): a for a in _as_list(raw.get("assessees"))
             if isinstance(a, dict)}
    out = {}
    for assessee_id in ids or []:
        record = by_id.get(str(assessee_id))
        if record is None:
            continue
        out[str(assessee_id)] = _find_folders(root, client_keys(record))
    return out
