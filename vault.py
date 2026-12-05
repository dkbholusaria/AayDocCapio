import os
import re
import sys
import csv
import json
import uuid
import shutil
import tempfile
import datetime
from base64 import urlsafe_b64encode
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_PAN_RE = re.compile(r'^[A-Z]{3}[PCHFATBLJG][A-Z][0-9]{4}[A-Z]$')
# A deductor TAN is 4 letters + 5 digits + 1 letter, e.g. ABCD12345E.
# Deliberately a separate regex, not a loosened PAN rule — the app must be
# able to tell the two apart (TDS flows are TAN-only).
_TAN_RE = re.compile(r'^[A-Z]{4}[0-9]{5}[A-Z]$')
_DOB_RE = re.compile(r'^(\d{2})-(\d{2})-(\d{4})$')


def identify_type(value: str) -> str:
    """Return "PAN", "TAN", or "" for a client identity value."""
    v = (value or "").strip().upper()
    if _PAN_RE.match(v):
        return "PAN"
    if _TAN_RE.match(v):
        return "TAN"
    return ""

def credential_sources(client: dict) -> list:
    """Which portal flows this client belongs to: "Income Tax", "TDS", "GST".

    The three are independent: a client can be any combination — all three at
    once is normal for a taxpayer who also has a deductor and GST login, and
    each module simply uses its own user id. A client can also be GST-only
    (no PAN, absent from every income-tax list) or TDS-only. Records saved
    before the flags existed fall back to "has usable credentials".
    """
    def flag(key, fallback):
        value = client.get(key)
        return fallback if value is None else bool(value)

    gst_has = bool((client.get("gst_username") or "")
                   and (client.get("gst_password") or ""))
    tds_has = bool((client.get("tds_username") or "")
                   and (client.get("tds_password") or ""))
    it_has = bool(client.get("id_type") == "PAN"
                  and (client.get("pan") or "") and (client.get("password") or ""))

    out = []
    if flag("enable_income_tax", it_has) and it_has:
        out.append("Income Tax")
    if flag("enable_tds", tds_has) and tds_has:
        out.append("TDS")
    if flag("enable_gst", gst_has) and gst_has:
        out.append("GST")
    return out


# Accepted import formats → normalised DD-MM-YYYY
_DOB_FORMATS = [
    '%d-%m-%Y',   # 06-07-1974  (already correct)
    '%d/%m/%Y',   # 06/07/1974
    '%d.%m.%Y',   # 06.07.1974
    '%Y-%m-%d',   # 1974-07-06  (ISO)
    '%Y/%m/%d',   # 1974/07/06
    '%d-%m-%y',   # 06-07-74
    '%d/%m/%y',   # 06/07/74
    '%d.%m.%y',   # 06.07.74
    '%d %m %Y',   # 06 07 1974
    '%d %B %Y',   # 06 July 1974
    '%d-%B-%Y',   # 06-July-1974
]

def _normalise_dob(raw: str) -> str:
    """Convert any recognised date string to DD-MM-YYYY; return raw if unrecognised."""
    # Strip time component if present (e.g. "06/07/1974 00:00:00")
    s = raw.strip().split(' ')[0].split('T')[0]
    for fmt in _DOB_FORMATS:
        try:
            return datetime.datetime.strptime(s, fmt).strftime('%d-%m-%Y')
        except ValueError:
            continue
    return raw.strip()  # let _validate_fields report the error with the original value

def _validate_fields(name: str, pan: str, dob: str, password: str,
                     enable_income_tax: bool = True):
    name = name.strip()
    pan  = pan.strip().upper()
    dob  = dob.strip()

    if not name:
        raise ValueError("Full Name is required.")
    if len(name) < 2:
        raise ValueError("Full Name must be at least 2 characters.")

    # A GST-only client is identified purely by name + GST login, so it may
    # legitimately have no PAN at all.
    if not pan:
        if enable_income_tax:
            raise ValueError("PAN / TAN is required.")
        id_type = ""
    else:
        id_type = identify_type(pan)
        if not id_type:
            raise ValueError(
                "Invalid PAN / TAN format.\n\n"
                "PAN: 5 letters + 4 digits + 1 letter   (e.g. AABCP1234F)\n"
                "TAN: 4 letters + 5 digits + 1 letter   (e.g. ABCD12345E)")

    # A deductor TAN never needs a date of birth — TDS challans are not
    # password-protected PDFs, so DOB is not used anywhere in that flow.
    if id_type == "PAN" and enable_income_tax and not dob:
        raise ValueError("Date of Birth is required for a PAN client.")

    if dob:
        m = _DOB_RE.match(dob)
        if not m:
            raise ValueError("Date of Birth must be in DD-MM-YYYY format.\nExample: 01-01-1980")
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime.date(year, month, day)
        except ValueError:
            raise ValueError(f"'{dob}' is not a valid date. Please use DD-MM-YYYY.")
        if dt >= datetime.date.today():
            raise ValueError("Date of Birth cannot be today or a future date.")
        if year < 1900:
            raise ValueError("Date of Birth year seems incorrect (before 1900).")

    if enable_income_tax and not password:
        raise ValueError("Portal Password is required.")
    if password and len(password) < 4:
        raise ValueError("Password is too short (minimum 4 characters).")

class VaultManager:
    """
    Manages secure CRUD operations for Standalone Tax Downloader.
    Stores details in an encrypted local JSON vault.
    """
    def __init__(self, vault_path=None, master_password="automated_tax_app_key"):
        if vault_path is None:
            # When frozen by PyInstaller use folder next to .exe, not _MEIPASS
            if getattr(sys, "frozen", False):
                base_dir = os.path.dirname(sys.executable)
            else:
                base_dir = os.path.dirname(os.path.abspath(__file__))
            self.vault_file = os.path.join(base_dir, "tax_vault.json")
        else:
            self.vault_file = vault_path
        
        # Derive cryptographic key
        salt = b'secure_tax_salt'
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=100000,
        )
        self._key = urlsafe_b64encode(kdf.derive(master_password.encode()))
        self._cipher = Fernet(self._key)
        
        # Initialize and migrate/ensure schema
        self._ensure_vault()

    def _ensure_vault(self):
        dir_name = os.path.dirname(self.vault_file)
        if dir_name:
            os.makedirs(dir_name, exist_ok=True)
        if not os.path.exists(self.vault_file):
            self._save_raw({"assessees": [], "settings": {}})
        else:
            data = self._get_raw()
            updated = False
            assessees = data.get("assessees")
            if not isinstance(assessees, list):
                data["assessees"] = []
                updated = True
            else:
                # A hand-edited/partially restored vault can contain a null or
                # a string where a client object belongs. Keep the valid
                # clients and never let one bad entry abort startup.
                clean = [entry for entry in assessees if isinstance(entry, dict)]
                if len(clean) != len(assessees):
                    data["assessees"] = clean
                    updated = True
            if not isinstance(data.get("settings"), dict):
                data["settings"] = {}
                updated = True

            # Migrate old entries if needed (add uuid, clean up keys)
            for entry in data["assessees"]:
                if "id" not in entry:
                    entry["id"] = str(uuid.uuid4())
                    updated = True
                if "pan" in entry:
                    entry["pan"] = str(entry.get("pan") or "").strip().upper()
                if "id_type" not in entry:
                    entry["id_type"] = identify_type(entry.get("pan", ""))
                    updated = True
                if "email" not in entry:
                    entry["email"] = ""
                    updated = True
                if "cc" not in entry:
                    entry["cc"] = ""
                    updated = True
                if "credential_invalid" not in entry:
                    entry["credential_invalid"] = False
                    updated = True

            if updated:
                self._save_raw(data)

    def _get_raw(self):
        try:
            with open(self.vault_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError:
            return {"assessees": [], "settings": {}}
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            self._preserve_corrupt_vault()
            return {"assessees": [], "settings": {}}
        if not isinstance(data, dict):
            self._preserve_corrupt_vault()
            return {"assessees": [], "settings": {}}
        return data

    def _preserve_corrupt_vault(self):
        """Keep an unreadable vault beside the app instead of overwriting it."""
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = f"{self.vault_file}.corrupt-{stamp}"
        try:
            os.replace(self.vault_file, target)
        except OSError:
            try:
                shutil.copy2(self.vault_file, target)
            except OSError:
                pass

    def _save_raw(self, data):
        """Write the vault atomically, so a crash cannot leave half a file."""
        directory = os.path.dirname(os.path.abspath(self.vault_file)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tax_vault-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)
            os.replace(tmp_name, self.vault_file)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def encrypt_password(self, password: str) -> str:
        if not password:
            return ""
        return self._cipher.encrypt(password.encode('utf-8')).decode('utf-8')

    def decrypt_password(self, encrypted_pwd: str) -> str:
        if not encrypted_pwd:
            return ""
        try:
            return self._cipher.decrypt(encrypted_pwd.encode('utf-8')).decode('utf-8')
        except Exception:
            return ""

    # --- Assessee CRUD Operations ---

    def get_all_assessees(self):
        """Returns all assessees with decrypted passwords for utility."""
        raw_data = self._get_raw()
        assessees = []
        for a in raw_data.get("assessees", []):
            decrypted = a.copy()
            decrypted["password"] = self.decrypt_password(a.get("password_enc", ""))
            decrypted["gst_password"] = self.decrypt_password(
                a.get("gst_password_enc", ""))
            decrypted["gst_username"] = a.get("gst_username", "")
            decrypted["tds_username"] = a.get("tds_username", "")
            decrypted["tds_password"] = self.decrypt_password(
                a.get("tds_password_enc", ""))
            assessees.append(decrypted)
        return assessees

    @staticmethod
    def _login_key(value: str) -> str:
        """Portal logins are compared case- and space-insensitively — the GST
        flows already upper-case the stored username."""
        return (value or "").strip().upper()

    def _login_owner(self, raw_data: dict, field: str, value: str,
                     exclude_id: str = None) -> dict:
        """Return the *other* client already using ``value`` in ``field``
        (``gst_username`` / ``tds_username``), or ``None``.

        A blank value never matches, so clients without a GST/TDS login are
        unaffected. ``exclude_id`` lets an edit keep its own username."""
        key = self._login_key(value)
        if not key:
            return None
        for a in raw_data.get("assessees", []):
            if exclude_id and a.get("id") == exclude_id:
                continue
            if self._login_key(a.get(field, "")) == key:
                return a
        return None

    def add_update_assessee(self, name: str, pan: str, dob: str, password: str,
                            assessee_id: str = None, email: str = "", cc: str = "",
                            group: str = "", gst_username: str = "",
                            gst_password: str = "", tds_username: str = "",
                            tds_password: str = "", enable_income_tax=None,
                            enable_gst=None, enable_tds=None) -> str:
        """Adds or updates a single assessee.

        ``gst_username`` / ``gst_password`` are the optional GST portal login
        (F-20) and ``tds_username`` / ``tds_password`` the optional TDS/TRACES
        login (a second e-Filing login some clients use instead of their PAN).
        An empty value clears the stored one — callers such as the
        Add/Edit Client dialog always pass the current field contents, so this
        stays predictable.

        A GST-only (or TDS-only) client has no PAN, so a blank PAN is never
        used to match an existing client — otherwise every new GST-only client
        would overwrite the previous one (B-52). A GST / TDS username that is
        already used by *another* client is rejected as "already exists".

        ``enable_income_tax`` / ``enable_gst`` / ``enable_tds`` record which
        portal flows the client belongs to. ``None`` means "infer from the
        credentials", so callers that predate the flags keep working; the dialog
        passes explicit booleans.
        """
        raw_data = self._get_raw()
        it_on = (bool(password) if enable_income_tax is None
                 else bool(enable_income_tax))
        _validate_fields(name, pan, dob, password, enable_income_tax=it_on)
        pan = pan.strip().upper()

        password_enc = self.encrypt_password(password)
        gst_username = (gst_username or "").strip()
        gst_password_enc = (self.encrypt_password(gst_password)
                            if gst_password else "")
        tds_username = (tds_username or "").strip()
        tds_password_enc = (self.encrypt_password(tds_password)
                            if tds_password else "")

        gst_on = (bool(gst_username and gst_password) if enable_gst is None
                  else bool(enable_gst))
        tds_on = (bool(tds_username and tds_password) if enable_tds is None
                  else bool(enable_tds))
        flags = {
            "enable_income_tax": it_on,
            "enable_gst": gst_on,
            "enable_tds": tds_on,
        }

        # Which existing record, if any, this save refers to. Worked out before
        # the duplicate check so a plain re-save (same PAN and same login) is
        # recognised as an update of that very client.
        target = None
        if assessee_id:
            for a in raw_data["assessees"]:
                if a.get("id") == assessee_id:
                    target = a
                    break
        elif pan:
            for a in raw_data["assessees"]:
                if a.get("pan") == pan:
                    target = a
                    break

        # A portal login identifies one client. Refuse to hand the same GST or
        # TDS username to a second record — otherwise two clients would drive
        # the same portal account and the last save would silently win (B-52).
        # The login is checked whenever one is supplied, not only when its
        # portal is ticked: a stored login still belongs to exactly one client
        # (an import can carry a username with its flag set to No).
        for field, value, label in (("gst_username", gst_username, "GST"),
                                    ("tds_username", tds_username, "TDS")):
            other = self._login_owner(
                raw_data, field, value,
                exclude_id=(target or {}).get("id") or assessee_id)
            if other is not None:
                raise ValueError(
                    f'A client with the {label} username "{value}" already '
                    f'exists — {other.get("name") or "unnamed client"}.\n\n'
                    "Use Edit Client to update that client, or enter a "
                    f"different {label} username.")

        # The same PAN / TAN is one client, but it must not quietly swap a
        # portal login that client already has — a genuine change of login goes
        # through Edit Client (B-52: the same silent-overwrite trap that hit
        # GST-only clients). A blank incoming login leaves the stored one alone.
        if target is not None and not assessee_id:
            for field, incoming, label in (("gst_username", gst_username, "GST"),
                                           ("tds_username", tds_username, "TDS")):
                stored = self._login_key(target.get(field, ""))
                wanted = self._login_key(incoming)
                if stored and wanted and stored != wanted:
                    raise ValueError(
                        f'A client with the PAN / TAN "{pan}" already '
                        f'exists — {target.get("name") or "unnamed client"}, '
                        f"with a different {label} username.\n\n"
                        "Use Edit Client to change that client, or check the "
                        "details you entered.")

        found = False
        if assessee_id:
            # Update by ID
            for i, a in enumerate(raw_data["assessees"]):
                if a.get("id") == assessee_id:
                    credential_invalid = (
                        bool(a.get("credential_invalid", False))
                        if self.decrypt_password(a.get("password_enc", "")) == password
                        else False)
                    raw_data["assessees"][i] = {
                        "id": assessee_id,
                        "name": name.strip(),
                        "pan": pan,
                        "id_type": identify_type(pan),
                        "dob": dob.strip(),
                        "password_enc": password_enc,
                        "email": email.strip(),
                        "cc": cc.strip(),
                        "group": group.strip(),
                        "credential_invalid": credential_invalid,
                        "gst_username": gst_username,
                        "gst_password_enc": gst_password_enc,
                        "tds_username": tds_username,
                        "tds_password_enc": tds_password_enc,
                        **flags,
                    }
                    found = True
                    break
        else:
            # Check if PAN already exists to update it, or treat as new.
            # Only a *real* PAN can identify a client: GST-only and TDS-only
            # clients have no PAN, and matching "" against "" made every new
            # GST-only client overwrite the last one (B-52).
            for i, a in enumerate(raw_data["assessees"]):
                if pan and a.get("pan") == pan:
                    assessee_id = a.get("id") or str(uuid.uuid4())
                    credential_invalid = (
                        bool(a.get("credential_invalid", False))
                        if self.decrypt_password(a.get("password_enc", "")) == password
                        else False)
                    # A save with the login field left empty keeps the login
                    # already stored, rather than wiping it (B-52).
                    if not gst_username:
                        gst_username = a.get("gst_username", "")
                        gst_password_enc = a.get("gst_password_enc", "")
                    if not tds_username:
                        tds_username = a.get("tds_username", "")
                        tds_password_enc = a.get("tds_password_enc", "")
                    raw_data["assessees"][i] = {
                        "id": assessee_id,
                        "name": name.strip(),
                        "pan": pan,
                        "id_type": identify_type(pan),
                        "dob": dob.strip(),
                        "password_enc": password_enc,
                        "email": email.strip(),
                        "cc": cc.strip(),
                        "group": group.strip(),
                        "credential_invalid": credential_invalid,
                        "gst_username": gst_username,
                        "gst_password_enc": gst_password_enc,
                        "tds_username": tds_username,
                        "tds_password_enc": tds_password_enc,
                        **flags,
                    }
                    found = True
                    break

        if not found:
            new_id = str(uuid.uuid4())
            raw_data["assessees"].append({
                "id": new_id,
                "name": name.strip(),
                "pan": pan,
                "id_type": identify_type(pan),
                "dob": dob.strip(),
                "password_enc": password_enc,
                "email": email.strip(),
                "cc": cc.strip(),
                "group": group.strip(),
                "credential_invalid": False,
                "gst_username": gst_username,
                "gst_password_enc": gst_password_enc,
                "tds_username": tds_username,
                "tds_password_enc": tds_password_enc,
                **flags,
            })
            assessee_id = new_id

        self._save_raw(raw_data)
        return assessee_id

    # --- Client Groups (F-11) ---
    # A group is just a shared value of one client's own "group" field —
    # same lightweight model download_history already uses for AY labels
    # (a plain string, not a managed entity with its own storage), so no
    # migration is needed for vault files written before this feature.

    @staticmethod
    def credential_sources(client: dict) -> list:
        """See module-level credential_sources()."""
        return credential_sources(client)

    def get_all_groups(self) -> list:
        """Distinct group names, sorted — the union of an explicit roster
        (raw_data["known_groups"], so a group can be created ahead of
        assigning any client to it — see add_group()) and whatever values
        client records actually carry (defensive, covers a group assigned
        before ever being added to the roster). Powers every group
        dropdown/combo, so they never drift from what's actually usable."""
        raw_data = self._get_raw()
        roster = {g.strip() for g in raw_data.get("known_groups", [])}
        from_clients = {a.get("group", "").strip() for a in raw_data.get("assessees", [])}
        groups = roster | from_clients
        groups.discard("")
        return sorted(groups)

    def add_group(self, name: str) -> bool:
        """Adds a group to the roster with no client assigned to it yet —
        lets a group be set up ahead of time rather than only ever being
        creatable from within a client's own Group field. Returns False
        if it already exists (as a roster entry or on some client)."""
        name = name.strip()
        if not name or name in self.get_all_groups():
            return False
        raw_data = self._get_raw()
        raw_data.setdefault("known_groups", []).append(name)
        self._save_raw(raw_data)
        return True

    def set_client_group(self, assessee_id: str, group: str) -> bool:
        """Dedicated single-field setter for bulk-assign — avoids routing
        through add_update_assessee(), which needs every other field
        re-supplied. Returns True if the client was found."""
        raw_data = self._get_raw()
        for a in raw_data.get("assessees", []):
            if a.get("id") == assessee_id:
                a["group"] = group.strip()
                self._save_raw(raw_data)
                return True
        return False

    def rename_group(self, old: str, new: str) -> int:
        """Renames a group — across every client currently in it AND in
        the roster (so renaming a still-empty group doesn't just make it
        vanish). Returns the number of clients updated."""
        raw_data = self._get_raw()
        old = old.strip()
        new = new.strip()
        count = 0
        for a in raw_data.get("assessees", []):
            if a.get("group", "").strip() == old:
                a["group"] = new
                count += 1
        roster = raw_data.setdefault("known_groups", [])
        if old in roster:
            roster.remove(old)
        if new and new not in roster:
            roster.append(new)
        self._save_raw(raw_data)
        return count

    def clear_group(self, group: str) -> int:
        """"Deletes" a group — un-groups every client in it (never deletes
        the clients themselves) and drops it from the roster so it stops
        appearing as a selectable option. Returns the number un-grouped."""
        return self.rename_group(group, "")

    def update_assessee_email(self, pan: str, email: str, cc: str = "") -> bool:
        """Update only the email and cc fields for a client by PAN. Returns True if found."""
        raw_data = self._get_raw()
        pan = pan.strip().upper()
        for entry in raw_data["assessees"]:
            if entry.get("pan") == pan:
                entry["email"] = email.strip()
                entry["cc"] = cc.strip()
                self._save_raw(raw_data)
                return True
        return False

    def delete_assessee(self, assessee_id: str):
        """Deletes an assessee by ID."""
        raw_data = self._get_raw()
        raw_data["assessees"] = [a for a in raw_data["assessees"] if a.get("id") != assessee_id]
        self._save_raw(raw_data)

    # --- Download History ---
    # Keyed (pan, ay_label, doc_type) so a batch touching several document
    # types (e.g. 26AS + Filed Returns) for the same client/AY doesn't have
    # one call's status silently overwrite another's.

    # Worst-status-wins ranking for collapsing several doc types into one
    # grid cell — higher rank displays when multiple doc types disagree.
    _STATUS_RANK = {"❌": 4, "⚠": 3, "🕐": 2, "⏹": 2, "⬜": 1, "✅": 0}

    @staticmethod
    def _status_rank(status: str) -> int:
        for prefix, rank in VaultManager._STATUS_RANK.items():
            if status.startswith(prefix):
                return rank
        return 0

    def record_download(self, pan: str, ay_label: str, doc_type: str, status: str, path: str):
        """Record the last download status + path for a client/AY/doc_type triple."""
        raw_data = self._get_raw()
        pan = pan.strip().upper()
        hist = raw_data.setdefault("download_history", {})
        ay_map = hist.setdefault(pan, {})
        existing = ay_map.get(ay_label)
        # Backward compatibility: older versions stored the leaf directly as
        # {"status", "path", "ts"} with no doc_type axis. Migrate any such
        # entry in place to {"legacy": <old leaf>} before adding doc_type,
        # so old data is re-homed rather than lost.
        if isinstance(existing, dict) and "status" in existing:
            ay_map[ay_label] = {"legacy": existing}
        doc_map = ay_map.setdefault(ay_label, {})
        doc_map[doc_type] = {
            "status": status,
            "path": path,
            "ts": datetime.datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        }
        self._save_raw(raw_data)

    def get_download_history(self, ay_label: str) -> dict:
        """Return {pan: {doc_type: {"status":..., "path":..., "ts":...}}} for the given AY label."""
        raw_data = self._get_raw()
        hist = raw_data.get("download_history", {})
        result = {}
        for pan, ay_map in hist.items():
            entry = ay_map.get(ay_label)
            if entry is None:
                continue
            # Backward compat for reads of never-migrated old-shape entries.
            if "status" in entry:
                entry = {"legacy": entry}
            result[pan] = entry
        return result

    def get_download_history_summary(self, ay_label: str) -> dict:
        """Return {pan: {"status": <worst doc_type's status text>, "ts": ..., "path": ...,
        "breakdown": [(doc_type, status_text), ...]}} — collapses multiple
        doc types into one display-ready summary per client for the grid."""
        history = self.get_download_history(ay_label)
        summary = {}
        for pan, doc_map in history.items():
            if not doc_map:
                continue
            breakdown = sorted(doc_map.items(), key=lambda kv: kv[0])
            worst_doc_type, worst_entry = max(
                doc_map.items(), key=lambda kv: self._status_rank(kv[1].get("status", ""))
            )
            summary[pan] = {
                "status": worst_entry.get("status", ""),
                "ts": worst_entry.get("ts", ""),
                "path": worst_entry.get("path", ""),
                "breakdown": [(dt, e.get("status", "")) for dt, e in breakdown],
            }
        return summary

    # --- ITR Processing Status (F-67) ---
    # Separate top-level key from download_history — this isn't a document
    # download record, it's the portal's own status-timeline text for a
    # client/AY, refreshed by an explicit "Update" action, not implied by
    # any download having happened.

    def record_return_status(self, pan: str, ay_label: str, status: str,
                              status_date: str = "", filing_date: str = "", ack_no: str = "",
                              filed=None, section: str = "", revised=None,
                              revised_section: str = "", rectified=None,
                              e_verified=None, processed=None, refund_status: str = "",
                              everify_pending=None):
        """Record the latest known ITR processing status for a client/AY.
        `ts` is when THIS app last checked, distinct from both `status_date`
        (the date the PORTAL itself shows against that status step, e.g.
        "Aug 3, 2026") and `filing_date` (when the return was filed).
        The optional flags (filed/revised/rectified/e_verified/processed/
        everify_pending) default to None when unknown; `refund_status` is
        "paid", "adjusted", "pending" or "" for unspecified."""
        raw_data = self._get_raw()
        pan = pan.strip().upper()
        hist = raw_data.setdefault("return_status_history", {})
        ay_map = hist.setdefault(pan, {})
        ay_map[ay_label] = {
            "status": status,
            "status_date": status_date,
            "filing_date": filing_date,
            "ack_no": ack_no,
            "filed": filed,
            "section": section,
            "revised": revised,
            "revised_section": revised_section,
            "rectified": rectified,
            "e_verified": e_verified,
            "processed": processed,
            "refund_status": refund_status,
            "everify_pending": everify_pending,
            "ts": datetime.datetime.now().strftime("%d-%b-%Y %H:%M:%S"),
        }
        self._save_raw(raw_data)

    def get_return_status(self, ay_label: str) -> dict:
        """{pan: {status, status_date, filing_date, ack_no, filed, section,
        revised, revised_section, rectified, e_verified, processed,
        refund_status, everify_pending, ts}} for one AY — only clients that
        have actually been checked at least once."""
        raw_data = self._get_raw()
        hist = raw_data.get("return_status_history", {})
        return {
            pan: ay_map[ay_label]
            for pan, ay_map in hist.items()
            if ay_label in ay_map
        }

    def get_return_status_all(self) -> dict:
        """{pan: {ay_label: {status, status_date, ...}}} — every client/AY
        ever checked (same rich fields as get_return_status), for the status
        window's "All Years" view."""
        raw_data = self._get_raw()
        return raw_data.get("return_status_history", {})

    def get_audit_applicable(self, pan: str, ay_label: str) -> bool:
        """Whether the client/PAN has a tax audit flagged for that AY.
        Returns False when unset."""
        raw_data = self._get_raw()
        audit = raw_data.get("audit_applicable", {})
        return bool(audit.get(pan.strip().upper(), {}).get(ay_label, False))

    def set_audit_applicable(self, pan: str, ay_label: str, value: bool):
        """Upsert the per-client/per-AY audit flag, saved to the vault."""
        raw_data = self._get_raw()
        pan = pan.strip().upper()
        audit = raw_data.setdefault("audit_applicable", {})
        audit.setdefault(pan, {})[ay_label] = bool(value)
        self._save_raw(raw_data)

    def get_audit_applicable_for_year(self, ay_label: str) -> dict:
        """{pan: bool} for one AY — only PANs that have an audit entry
        for that year."""
        raw_data = self._get_raw()
        audit = raw_data.get("audit_applicable", {})
        return {
            pan: ay_map[ay_label]
            for pan, ay_map in audit.items()
            if ay_label in ay_map
        }

    # --- Bulk Import / Export ---

    def import_bulk(self, file_path: str) -> tuple:
        """
        Imports assessees from an Excel (.xlsx) or CSV (.csv) file.
        Expects columns: Name, PAN, DOB, Password.
        Optional columns: Group, Email, CC, GST Username, GST Password,
        TDS Username, TDS Password.
        Returns: (added_count, updated_count, errors)
        """
        if not os.path.exists(file_path):
            return 0, [f"File {file_path} does not exist."]
        
        try:
            if file_path.endswith('.xlsx'):
                from openpyxl import load_workbook
                wb = load_workbook(file_path, data_only=True)
                # Files this app writes now carry a leading "Instructions"
                # sheet (see _write_client_table_file) — pick "Clients"
                # explicitly rather than trusting wb.active, which just
                # reflects whichever sheet was active when last saved.
                ws = wb["Clients"] if "Clients" in wb.sheetnames else wb.active
                raw_rows = list(ws.iter_rows(values_only=True))
                if not raw_rows:
                    return 0, ["File is empty."]
                headers = [str(c).strip().lower() if c is not None else "" for c in raw_rows[0]]
                # BUG FIX (2026-09-03): padding the Clients table out to a
                # 50-row minimum for bulk entry means openpyxl reports those
                # blank padded rows as real rows on read-back — filter out
                # anything with no actual content before validating rows.
                data_rows = [
                    row for row in raw_rows[1:]
                    if any(c is not None and str(c).strip() != "" for c in row)
                ]
            elif file_path.endswith('.csv'):
                with open(file_path, newline='', encoding='utf-8-sig') as f:
                    reader = csv.reader(f)
                    raw_rows = list(reader)
                if not raw_rows:
                    return 0, ["File is empty."]
                headers = [str(c).strip().lower() for c in raw_rows[0]]
                data_rows = [row for row in raw_rows[1:] if any(c.strip() for c in row)]
            else:
                return 0, ["Unsupported file format. Please use Excel (.xlsx) or CSV (.csv)."]
        except Exception as e:
            return 0, [f"Failed to read file: {str(e)}"]

        required_cols = {'name', 'pan', 'dob', 'password'}
        missing = required_cols - set(headers)
        if missing:
            return 0, [f"Missing required columns: {', '.join(missing)}. Headers must include: Name, PAN, DOB, Password."]

        col = {h: i for i, h in enumerate(headers)}
        added_count = 0
        updated_count = 0
        errors = []

        # Only a real PAN identifies an existing client — a blank one must not
        # make the next GST-only row look like an update (B-52).
        existing_pans = {a.get("pan") for a in self.get_all_assessees()
                         if a.get("pan")}

        for idx, row in enumerate(data_rows):
            row_num = idx + 2
            try:
                def _cell(key):
                    v = row[col[key]] if key in col and col[key] < len(row) else None
                    return str(v).strip() if v is not None and str(v).strip() not in ("", "None") else ""

                name = _cell('name')
                pan = _cell('pan').upper()

                dob_val = row[col['dob']] if col['dob'] < len(row) else None
                if dob_val is None or str(dob_val).strip() in ("", "None"):
                    dob = ""
                elif isinstance(dob_val, (datetime.datetime, datetime.date)):
                    dob = dob_val.strftime('%d-%m-%Y')
                else:
                    dob = _normalise_dob(str(dob_val).strip())

                password = _cell('password')
                email = _cell('email') if 'email' in col else ""
                cc = _cell('cc') if 'cc' in col else ""
                group = _cell('group') if 'group' in col else ""
                gst_username = _cell('gst username') if 'gst username' in col else ""
                gst_password = _cell('gst password') if 'gst password' in col else ""
                tds_username = _cell('tds username') if 'tds username' in col else ""
                tds_password = _cell('tds password') if 'tds password' in col else ""

                def _flag(*names):
                    """Optional yes/no columns; None when the file omits them."""
                    for nm in names:
                        if nm in col:
                            raw = _cell(nm).lower()
                            if raw in ("yes", "y", "true", "1", "enabled"):
                                return True
                            if raw in ("no", "n", "false", "0", "disabled"):
                                return False
                    return None

                en_it = _flag('enable income tax', 'income tax enabled')
                en_gst = _flag('enable gst', 'gst enabled')
                en_tds = _flag('enable tds', 'tds enabled')

                if en_tds or en_gst or en_it is False:
                    needed = (not name) or (not password and en_it is not False)
                    if en_it is not False:
                        needed = needed or (not pan)
                    else:
                        needed = not name
                    if needed:
                        errors.append(
                            f"Row {row_num}: Missing values for the enabled portal.")
                        continue
                elif not name or not pan or not dob or not password:
                    errors.append(f"Row {row_num}: Missing values in Name, PAN, DOB, or Password.")
                    continue

                if pan and len(pan) != 10:
                    errors.append(f"Row {row_num}: Invalid PAN length (must be 10 characters).")
                    continue

                is_existing = pan in existing_pans
                self.add_update_assessee(name, pan, dob, password, email=email,
                                         cc=cc, group=group,
                                         gst_username=gst_username,
                                         gst_password=gst_password,
                                         tds_username=tds_username,
                                         tds_password=tds_password,
                                         enable_income_tax=en_it,
                                         enable_gst=en_gst,
                                         enable_tds=en_tds)
                if is_existing:
                    updated_count += 1
                else:
                    if pan:
                        existing_pans.add(pan)
                    added_count += 1
            except Exception as e:
                errors.append(f"Row {row_num}: Error importing entry: {str(e)}")

        return added_count, updated_count, errors

    def generate_template(self, file_path: str):
        """Generates an Excel import template with sample columns."""
        headers = ["Name", "Group", "PAN", "DOB", "Password", "Email", "CC",
                   "TDS Username", "TDS Password", "GST Username", "GST Password",
                   "Enable Income Tax", "Enable GST", "Enable TDS"]
        sample = ["Sample Client", "", "AABCP1234F", "01-01-1980", "testpass",
                  "client@example.com", "spouse@example.com;accountant@firm.com",
                  "tdsuser01", "YourTdsPassword", "gstuser01", "YourGstPassword",
                  "Yes", "No", "No"]
        target = file_path if (file_path.endswith('.csv') or file_path.endswith('.xlsx')) else file_path + ".xlsx"
        self._write_client_table_file(target, headers, [sample])

    def export_data(self, file_path: str):
        """Exports all saved assessees (with decrypted passwords) to Excel or CSV."""
        assessees = self.get_all_assessees()
        headers = ["Name", "Group", "PAN", "DOB", "Password", "Email", "CC",
                   "TDS Username", "TDS Password", "GST Username", "GST Password",
                   "Enable Income Tax", "Enable GST", "Enable TDS"]

        def _yn(enabled):
            return "Yes" if enabled else "No"

        rows = []
        for a in assessees:
            src = credential_sources(a)
            rows.append([
                a.get("name", ""), a.get("group", ""), a.get("pan", ""),
                a.get("dob", ""), a.get("password", ""), a.get("email", ""),
                a.get("cc", ""), a.get("tds_username", ""),
                a.get("tds_password", ""), a.get("gst_username", ""),
                a.get("gst_password", ""),
                _yn("Income Tax" in src), _yn("GST" in src), _yn("TDS" in src),
            ])
        self._write_client_table_file(file_path, headers, rows)

    def _client_instructions_text(self) -> str:
        """Plain-text version of the Client Master Instructions sheet, for
        the CSV path (CSV has no second sheet to carry it) — same wording
        as the Excel version, kept in one place per column below."""
        lines = [
            "Client Master — Import Template",
            "AayDoc Capio™  ·  © 2026  ·  Developed by CA. Deepak Bhholusaria  ·  "
            "linkedin.com/in/bhholusaria  ·  deepak@ailearrning.guru",
            "",
            "HOW TO FILL IN THIS TEMPLATE",
            "=" * 29,
            "",
            "One row per client.",
            "",
            "Name",
            "  The client's name, just for you to recognise them by.",
            "",
            "Group",
            "  Optional — e.g. a family or firm name (\"Bholusaria Family\"). Leave "
            "blank if this client isn't part of a group. Importing the same group "
            "name for several clients groups them together in the app. (The Excel "
            "version of this template has a separate \"Groups\" sheet and a "
            "dropdown here instead of free text — CSV doesn't support that.)",
            "",
            "PAN",
            "  The client's 10-character PAN, e.g. AABCP1234F. If a PAN already "
            "exists in AayDocCapio, importing it again updates that client instead "
            "of adding a duplicate.",
            "",
            "DOB",
            "  Date of birth, as DD-MM-YYYY (e.g. 01-01-1980). A few other common "
            "date formats are also accepted.",
            "",
            "Password",
            "  The client's ITD e-Filing portal password.",
            "",
            "TDS Username / TDS Password",
            "  Optional. The client's TDS / TRACES login on the income-tax "
            "e-Filing portal. Some clients log in there with a different user "
            "than their PAN, so it is stored separately.",
            "",
            "Enable Income Tax / Enable GST / Enable TDS",
            "  Yes or No. Which portal flows the client belongs to. A GST-only "
            "client (Yes for GST only) does not appear in the income-tax lists; "
            "a TDS client appears only in the TDS hub. Leave blank to infer "
            "from the credentials you filled in.",
            "",
            "GST Username / GST Password",
            "  Optional. The client's GST portal login (services.gst.gov.in), used "
            "for GST work. Leave both blank if the client has no GST login — the "
            "rest of the row still imports normally.",
            "",
            "Email / CC",
            "  Optional. Email is who reports get sent to; CC can have more than "
            "one address, separated by semicolons.",
            "",
            "Note: Name, PAN, DOB, and Password are all required — a row missing "
            "any of these is skipped and listed as an error when you import it. "
            "Group, Email, CC, TDS Username, TDS Password, GST Username and "
            "GST Password are optional.",
            "",
            "Note: this file has real portal passwords in plain text once you fill "
            "it in (or once you export your saved clients) — keep it somewhere safe "
            "and delete it when you're done with it.",
        ]
        return "\n".join(lines)

    def _write_client_table_file(self, path, headers, rows):
        """Shared writer for both the import template and the full-data
        export — same branded/table-formatted layout the bulk tax challan
        template uses (see ui/dialogs.py's _write_table_file), kept
        consistent across the app's two Excel import flows."""
        if path.endswith(".csv"):
            with open(path, 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow(headers)
                w.writerows(rows)
            instructions_path = re.sub(r"\.csv$", "", path, flags=re.IGNORECASE) + "_Instructions.txt"
            with open(instructions_path, "w", encoding="utf-8") as f:
                f.write(self._client_instructions_text())
            return

        from openpyxl import Workbook
        from openpyxl.worksheet.table import Table, TableStyleInfo
        from openpyxl.worksheet.datavalidation import DataValidation
        from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
        from openpyxl.utils import get_column_letter

        wb = Workbook()
        ws = wb.active
        ws.title = "Clients"
        ws.append(headers)
        for row in rows:
            ws.append(row)

        last_col_letter = get_column_letter(len(headers))
        MIN_TEMPLATE_ROWS = 50
        table_last_row = max(len(rows), MIN_TEMPLATE_ROWS) + 1
        tab = Table(displayName="Clients", ref=f"A1:{last_col_letter}{table_last_row}")
        tab.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2", showFirstColumn=False, showLastColumn=False,
            showRowStripes=True, showColumnStripes=False,
        )
        ws.add_table(tab)
        ws.freeze_panes = "A2"
        col_widths = {"Name": 22, "Group": 20, "PAN": 14, "DOB": 12, "Password": 20,
                      "Email": 26, "CC": 30, "GST Username": 18, "GST Password": 20,
                      "TDS Username": 18, "TDS Password": 20,
                      "Enable Income Tax": 17, "Enable GST": 12, "Enable TDS": 12}
        for i, label in enumerate(headers, start=1):
            ws.column_dimensions[get_column_letter(i)].width = col_widths.get(label, 16)
        for row_cells in ws.iter_rows(min_row=2, max_row=max(table_last_row, 2), max_col=len(headers)):
            for cell in row_cells:
                cell.alignment = Alignment(vertical="center")

        # ── "Groups" sheet — user-editable list backing the Group column's ──
        # dropdown on "Clients". Confirmed live: the user wanted a real
        # sheet to add group names to, not just a free-text cell — pre-
        # filled with whatever groups already exist in the app, with
        # headroom to type in new ones directly here before picking them
        # on the Clients sheet. Unlike the challan template's hidden
        # "Lists" sheet, this one is deliberately left VISIBLE and
        # editable, since adding a group here is itself part of the
        # intended workflow, not just internal dropdown plumbing.
        if "Group" in headers:
            col_group = get_column_letter(headers.index("Group") + 1)
            ws_groups = wb.create_sheet("Groups")
            ws_groups["A1"] = "Group Name"
            existing_groups = self.get_all_groups()
            for i, g in enumerate(existing_groups, start=2):
                ws_groups.cell(row=i, column=1, value=g)
            ws_groups.column_dimensions["A"].width = 30

            # Same real-Excel-Table treatment as the Clients sheet (banded
            # rows, filter arrow, frozen header) — confirmed live, plain
            # unstyled cells here read as inconsistent with Clients.
            MIN_GROUPS_ROWS = 20
            groups_last_row = max(len(existing_groups), MIN_GROUPS_ROWS) + 1
            tab_groups = Table(displayName="Groups", ref=f"A1:A{groups_last_row}")
            tab_groups.tableStyleInfo = TableStyleInfo(
                name="TableStyleMedium2", showFirstColumn=False, showLastColumn=False,
                showRowStripes=True, showColumnStripes=False,
            )
            ws_groups.add_table(tab_groups)
            ws_groups.freeze_panes = "A2"
            for row_cells in ws_groups.iter_rows(min_row=2, max_row=max(groups_last_row, 2), max_col=1):
                for cell in row_cells:
                    cell.alignment = Alignment(vertical="center")

            GROUPS_MAX_ROWS = 200  # headroom for groups added directly on this sheet
            dv_group = DataValidation(
                type="list", formula1=f"Groups!$A$2:$A${GROUPS_MAX_ROWS + 1}",
                allow_blank=True, showErrorMessage=True, errorStyle="stop",
            )
            dv_group.errorTitle = "Unknown Group"
            dv_group.error = 'Add this group to the "Groups" sheet first, then pick it here.'
            ws.add_data_validation(dv_group)
            dv_group.add(f"{col_group}2:{col_group}{table_last_row}")

        # ── "Instructions" sheet — same brand banner + Column/What to enter ─
        # table layout as the tax challan template (ui/dialogs.py), so both
        # of the app's import flows read as the same product.
        NAVY = "0A1628"
        GREY = "94A3B8"
        BANNER_FILL = PatternFill(start_color=NAVY, end_color=NAVY, fill_type="solid")
        HEADER_FILL = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
        BAND_FILL = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")
        NOTE_FILL = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
        thin = Side(style="thin", color="BFBFBF")
        box_border = Border(left=thin, right=thin, top=thin, bottom=thin)

        ws_help = wb.create_sheet("Instructions", 0)
        ws_help.sheet_view.showGridLines = False
        ws_help.column_dimensions["A"].width = 22
        ws_help.column_dimensions["B"].width = 95

        r = 1
        ws_help.merge_cells(f"A{r}:B{r}")
        title_cell = ws_help.cell(row=r, column=1, value="Client Master — Import Template")
        title_cell.font = Font(bold=True, size=13, color="FFFFFF")
        title_cell.fill = BANNER_FILL
        title_cell.alignment = Alignment(vertical="center", horizontal="center")
        ws_help.row_dimensions[r].height = 28
        r += 1

        ws_help.merge_cells(f"A{r}:B{r}")
        credit_cell = ws_help.cell(
            row=r, column=1,
            value="AayDoc Capio™  ·  © 2026  ·  Developed by CA. Deepak Bhholusaria  ·  "
                  "linkedin.com/in/bhholusaria  ·  deepak@ailearrning.guru",
        )
        credit_cell.font = Font(size=8, color=GREY)
        credit_cell.fill = BANNER_FILL
        credit_cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
        ws_help.row_dimensions[r].height = 18
        r += 2

        ws_help.merge_cells(f"A{r}:B{r}")
        heading_cell = ws_help.cell(row=r, column=1, value="How to fill in this template")
        heading_cell.font = Font(bold=True, size=13, color=NAVY)
        heading_cell.alignment = Alignment(vertical="center", indent=1)
        ws_help.row_dimensions[r].height = 22
        r += 1

        ws_help.merge_cells(f"A{r}:B{r}")
        intro_cell = ws_help.cell(row=r, column=1, value="One row per client.")
        intro_cell.font = Font(italic=True, color="595959")
        intro_cell.alignment = Alignment(wrap_text=True, vertical="top", indent=1)
        r += 2

        header_row = r
        for col, text in ((1, "Column"), (2, "What to enter")):
            c = ws_help.cell(row=header_row, column=col, value=text)
            c.font = Font(bold=True, color="1F4E78")
            c.fill = HEADER_FILL
            c.border = box_border
            c.alignment = Alignment(vertical="center", indent=1)
        r += 1

        sections = [
            ("Name", "The client's name, just for you to recognise them by."),
            ("Group",
             'Optional — e.g. a family or firm name ("Bholusaria Family"). Pick one '
             'from the dropdown, or leave blank if this client isn\'t part of a '
             'group. To add a new group, type its name on the "Groups" sheet first '
             '— it then shows up in this dropdown.'),
            ("PAN",
             "The client's 10-character PAN, e.g. AABCP1234F. If a PAN already exists "
             "in AayDocCapio, importing it again updates that client instead of adding "
             "a duplicate."),
            ("DOB",
             "Date of birth, as DD-MM-YYYY (e.g. 01-01-1980). A few other common date "
             "formats are also accepted."),
            ("Password", "The client's ITD e-Filing portal password."),
            ("TDS Username / TDS Password",
             "Optional. The client's TDS / TRACES login on the income-tax e-Filing "
             "portal. Some clients log in there with a different user than their PAN, "
             "so it is stored separately."),
            ("Enable Income Tax / Enable GST / Enable TDS",
             "Yes or No — which portal flows this client belongs to. A GST-only "
             "client does not appear in the income-tax lists, and a TDS client "
             "appears only in the TDS hub. Blank means \"infer from credentials\"."),
            ("GST Username / GST Password",
             "Optional. The client's GST portal login (services.gst.gov.in), used for "
             "GST work. Leave both blank if the client has no GST login — the rest of "
             "the row still imports normally."),
            ("Email / CC",
             "Optional. Email is who reports get sent to; CC can have more than one "
             "address, separated by semicolons."),
        ]
        for i, (field, desc) in enumerate(sections):
            field_cell = ws_help.cell(row=r, column=1, value=field)
            desc_cell = ws_help.cell(row=r, column=2, value=desc)
            fill = BAND_FILL if i % 2 == 1 else None
            for c in (field_cell, desc_cell):
                c.border = box_border
                if fill:
                    c.fill = fill
            field_cell.font = Font(bold=True)
            field_cell.alignment = Alignment(wrap_text=True, vertical="top", indent=1)
            desc_cell.alignment = Alignment(wrap_text=True, vertical="top", indent=1)
            ws_help.row_dimensions[r].height = 36
            r += 1

        r += 1
        ws_help.merge_cells(f"A{r}:B{r}")
        note_cell = ws_help.cell(
            row=r, column=1,
            value="Note: Name, PAN, DOB, and Password are all required — a row missing "
                  "any of these is skipped and listed as an error when you import it. "
                  "Group, Email, CC, TDS Username, TDS Password, GST Username and "
                  "GST Password are optional.",
        )
        note_cell.font = Font(bold=True, color="7F6000")
        note_cell.fill = NOTE_FILL
        note_cell.border = box_border
        note_cell.alignment = Alignment(wrap_text=True, vertical="center", indent=1)
        ws_help.row_dimensions[r].height = 32
        r += 1

        ws_help.merge_cells(f"A{r}:B{r}")
        security_note_cell = ws_help.cell(
            row=r, column=1,
            value="Note: this file has real portal passwords in plain text once you "
                  "fill it in (or once you export your saved clients) — keep it "
                  "somewhere safe and delete it when you're done with it.",
        )
        security_note_cell.font = Font(bold=True, color="7F6000")
        security_note_cell.fill = NOTE_FILL
        security_note_cell.border = box_border
        security_note_cell.alignment = Alignment(wrap_text=True, vertical="center", indent=1)
        ws_help.row_dimensions[r].height = 32
        r += 1

        if "Group" in headers:
            ws_help.merge_cells(f"A{r}:B{r}")
            groups_note_cell = ws_help.cell(
                row=r, column=1,
                value='Note: to add a new group, type its name on the "Groups" sheet '
                      "first — it then appears in the Group column's dropdown here.",
            )
            groups_note_cell.font = Font(bold=True, color="7F6000")
            groups_note_cell.fill = NOTE_FILL
            groups_note_cell.border = box_border
            groups_note_cell.alignment = Alignment(wrap_text=True, vertical="center", indent=1)
            ws_help.row_dimensions[r].height = 32

        wb.active = wb["Instructions"]
        wb.save(path)

    # --- Settings Management ---

    def get_setting(self, key: str, default=None):
        raw_data = self._get_raw()
        return raw_data.get("settings", {}).get(key, default)

    def update_setting(self, key: str, value):
        raw_data = self._get_raw()
        raw_data["settings"][key] = value
        self._save_raw(raw_data)

    # --- e-Proceedings auto-fetch (F-13) ---

    def set_client_credential_invalid(self, pan: str, invalid: bool) -> bool:
        """Flag (or clear) a client whose portal password appears to have changed."""
        raw_data = self._get_raw()
        target = pan.strip().upper()
        found = False
        for entry in raw_data.get("assessees", []):
            if entry.get("pan", "").upper() == target:
                entry["credential_invalid"] = bool(invalid)
                found = True
        if found:
            self._save_raw(raw_data)
        return found

    def get_credential_invalid(self) -> set:
        """Return PANs currently blocked from automatic sync."""
        return {
            entry.get("pan", "").upper()
            for entry in self._get_raw().get("assessees", [])
            if entry.get("credential_invalid")
        }

    def get_eproc_autofetch_config(self) -> dict:
        from automation.eproc_scheduler import normalise_config
        return normalise_config(self.get_setting("eproc_autofetch", {}))

    def save_eproc_autofetch_config(self, cfg: dict) -> dict:
        from automation.eproc_scheduler import normalise_config
        normalised = normalise_config(cfg)
        self.update_setting("eproc_autofetch", normalised)
        return normalised

    # --- Email / SMTP Settings ---

    _EMAIL_DEFAULTS = {
        "smtp_host": "",
        "smtp_port": "587",
        "smtp_user": "",
        "smtp_from": "",            # optional Send-As address; uses smtp_user when blank
        "smtp_password_enc": "",
        "smtp_use_tls": True,       # legacy — kept for back-compat; use smtp_encryption
        "smtp_encryption": "STARTTLS",  # "STARTTLS" | "SSL/TLS" | "None"
        "firm_name": "",
        "bcc_addresses": "",
        "email_subject_tpl": "[Action Required] Your Annual Income Tax Documents for {ay} | {client_name}",
        "email_body_tpl": (
            "<p>Dear {client_name},</p>"
            "<p>We hope this message finds you well.</p>"
            "<p>Please find attached your Income Tax documents for <b>{ay}</b>, "
            "as downloaded from the Income Tax Department's e-Filing portal:</p>"
            "<p>{documents}</p>"
            "<p>Kindly review the attached documents at your earliest convenience. "
            "If you notice any discrepancies or have any queries, please do not "
            "hesitate to contact us and we will be happy to assist you.</p>"
            "<p>Please note that these documents are sourced directly from the "
            "IT Department portal and are provided for your reference and records.</p>"
            "<p>Warm regards,<br><b>{firm_name}</b></p>"
        ),
    }

    def get_email_settings(self) -> dict:
        raw = self._get_raw().get("settings", {})
        cfg = {}
        for k, default in self._EMAIL_DEFAULTS.items():
            cfg[k] = raw.get(k, default)
        # Migrate legacy smtp_use_tls → smtp_encryption
        if "smtp_encryption" not in raw and "smtp_use_tls" in raw:
            cfg["smtp_encryption"] = "STARTTLS" if raw["smtp_use_tls"] else "None"
        # Migrate plain-text body template → HTML
        body = cfg.get("email_body_tpl", "")
        if body and not body.lstrip().startswith("<"):
            import html as _html
            cfg["email_body_tpl"] = (
                "<p style='white-space:pre-wrap'>"
                + _html.escape(body).replace("\n", "<br>")
                + "</p>"
            )
        # Decrypt password for caller
        cfg["smtp_password"] = self.decrypt_password(cfg.get("smtp_password_enc", ""))
        return cfg

    def save_email_settings(self, cfg: dict):
        """Save SMTP settings. Pass plain-text 'smtp_password'; it will be encrypted."""
        raw_data = self._get_raw()
        s = raw_data.setdefault("settings", {})
        for k in self._EMAIL_DEFAULTS:
            if k == "smtp_password_enc":
                continue
            if k in cfg:
                s[k] = cfg[k]
        if "smtp_password" in cfg and cfg["smtp_password"]:
            s["smtp_password_enc"] = self.encrypt_password(cfg["smtp_password"])
        elif "smtp_password" in cfg and not cfg["smtp_password"]:
            # Blank password clears the stored encrypted value
            s["smtp_password_enc"] = ""
        self._save_raw(raw_data)

    # --- Litigation calendar sync (F-45) ---

    _CALENDAR_DEFAULTS = {
        "calendar_sync_enabled": False,
        "calendar_provider": "custom",
        "calendar_server_url": "",
        "calendar_username": "",
        "calendar_password_enc": "",
        "calendar_url": "",
        "calendar_name": "",
        "calendar_hide_details": False,
        "calendar_include_pan": False,
        "calendar_auto_sync": False,
        "calendar_last_sync": "",
        "calendar_last_status": "",
        "calendar_event_map": {},
    }

    def get_calendar_settings(self) -> dict:
        """Return calendar-sync settings with the app password decrypted."""
        raw = self._get_raw().get("settings", {})
        cfg = {}
        for key, default in self._CALENDAR_DEFAULTS.items():
            value = raw.get(key, default)
            if isinstance(default, dict):
                value = dict(value or {})
            elif isinstance(default, bool):
                value = bool(value)
            cfg[key] = value
        cfg["calendar_password"] = self.decrypt_password(
            cfg.get("calendar_password_enc", ""))
        return cfg

    def save_calendar_settings(self, cfg: dict):
        """Save calendar settings. Pass plain-text ``calendar_password``."""
        raw_data = self._get_raw()
        settings = raw_data.setdefault("settings", {})
        for key in self._CALENDAR_DEFAULTS:
            if key == "calendar_password_enc":
                continue
            if key in cfg:
                settings[key] = cfg[key]
        if "calendar_password" in cfg:
            password = cfg["calendar_password"] or ""
            settings["calendar_password_enc"] = (
                self.encrypt_password(password) if password else "")
        self._save_raw(raw_data)

    # --- ntfy push reminders (F-45) ---

    _NTFY_DEFAULTS = {
        "ntfy_enabled": False,
        "ntfy_url": "https://ntfy.sh",
        "ntfy_topic": "",
        "ntfy_auth_enc": "",
        "ntfy_token_enc": "",
        "ntfy_priority": "default",   # min | low | default | high | max
        "ntfy_notify_days": [7, 1],   # days before an open deadline
        "ntfy_notify_morning": True,  # also remind on the day itself
        "ntfy_last_sent": {},         # {event_uid: {"hash": str, "ts": str}}
        "ntfy_last_status": "",
    }

    def get_ntfy_settings(self) -> dict:
        """Return ntfy reminder settings with the auth secret decrypted."""
        raw = self._get_raw().get("settings", {})
        cfg = {}
        for key, default in self._NTFY_DEFAULTS.items():
            value = raw.get(key, default)
            if isinstance(default, dict):
                value = dict(value or {})
            elif isinstance(default, list):
                value = list(value or [])
            elif isinstance(default, bool):
                value = bool(value)
            cfg[key] = value
        mode, _, secret = (cfg.pop("ntfy_auth_enc", "") or "").partition(":")
        legacy = cfg.pop("ntfy_token_enc", "") or ""
        if mode not in ("basic", "token"):
            mode, secret = ("token", legacy) if legacy else ("", "")
        cfg["ntfy_secret_mode"] = mode
        cfg["ntfy_secret"] = self.decrypt_password(secret or "")
        return cfg

    def save_ntfy_settings(self, cfg: dict):
        """Save ntfy settings.

        ``ntfy_secret`` is plain text with ``ntfy_secret_mode`` = "basic"
        (``user:password``) or "token"; a blank secret clears the stored value.
        """
        raw_data = self._get_raw()
        settings = raw_data.setdefault("settings", {})
        for key in self._NTFY_DEFAULTS:
            if key in ("ntfy_auth_enc", "ntfy_token_enc"):
                continue
            if key in cfg:
                settings[key] = cfg[key]
        if "ntfy_secret" in cfg:
            mode = cfg.get("ntfy_secret_mode") or ""
            secret = cfg["ntfy_secret"] or ""
            if mode in ("basic", "token") and secret:
                settings["ntfy_auth_enc"] = (
                    f"{mode}:" + self.encrypt_password(secret))
            else:
                settings["ntfy_auth_enc"] = ""
            settings["ntfy_token_enc"] = ""
        self._save_raw(raw_data)

    # --- Google Calendar OAuth (F-45) ---

    _GOOGLE_CALENDAR_DEFAULTS = {
        "google_sync_enabled": False,
        "google_client_id": "",
        "google_client_secret_enc": "",
        "google_refresh_token_enc": "",
        "google_access_token_enc": "",
        "google_token_expires": 0,
        "google_scope": "",
        "google_email": "",
        "google_calendar_id": "",
        "google_calendar_name": "",
        "google_hide_details": False,
        "google_include_pan": False,
        "google_auto_sync": False,
        "google_last_sync": "",
        "google_last_status": "",
        "google_event_map": {},
    }

    # Plain-text names accepted on save, mapped to their encrypted key.
    _GOOGLE_CALENDAR_SECRETS = {
        "google_client_secret": "google_client_secret_enc",
        "google_refresh_token": "google_refresh_token_enc",
        "google_access_token": "google_access_token_enc",
    }

    def get_google_calendar_settings(self) -> dict:
        """Return Google Calendar settings with the secrets decrypted."""
        raw = self._get_raw().get("settings", {})
        cfg = {}
        for key, default in self._GOOGLE_CALENDAR_DEFAULTS.items():
            value = raw.get(key, default)
            if isinstance(default, dict):
                value = dict(value or {})
            elif isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, int):
                try:
                    value = int(value or 0)
                except (TypeError, ValueError):
                    value = 0
            cfg[key] = value
        for plain, enc_key in self._GOOGLE_CALENDAR_SECRETS.items():
            cfg[plain] = self.decrypt_password(cfg.get(enc_key, ""))
        return cfg

    def save_google_calendar_settings(self, cfg: dict):
        """Save Google Calendar settings.

        Pass plain-text ``google_client_secret``, ``google_refresh_token``
        and ``google_access_token``; a blank value clears the stored copy.
        """
        raw_data = self._get_raw()
        settings = raw_data.setdefault("settings", {})
        for key in self._GOOGLE_CALENDAR_DEFAULTS:
            if key in self._GOOGLE_CALENDAR_SECRETS.values():
                continue
            if key in cfg:
                settings[key] = cfg[key]
        for plain, enc_key in self._GOOGLE_CALENDAR_SECRETS.items():
            if plain in cfg:
                value = cfg[plain] or ""
                settings[enc_key] = (
                    self.encrypt_password(value) if value else "")
        self._save_raw(raw_data)

    _ALL_DOCS = ["26as_pdf", "26as_xlsx", "168_pdf", "168_xlsx", "ais_pdf", "ais_xlsx", "tis_pdf",
                 "itr_form", "itr_receipt", "itr_v", "intimation"]

    def _make_legacy_template(self, cfg: dict) -> dict:
        return {
            "name":    "Legacy Template",
            "subject": cfg.get("email_subject_tpl", self._EMAIL_DEFAULTS["email_subject_tpl"]),
            "body":    cfg.get("email_body_tpl",    self._EMAIL_DEFAULTS["email_body_tpl"]),
            "docs":    {k: True for k in self._ALL_DOCS},
        }

    def get_email_templates(self) -> list:
        """Return list of template dicts. Auto-creates 'Legacy Template' from existing settings if none exist."""
        raw_data = self._get_raw()
        s = raw_data.get("settings", {})
        templates = s.get("email_templates")
        if not templates:
            # First run — migrate existing subject/body into Legacy Template
            cfg = self.get_email_settings()
            templates = [self._make_legacy_template(cfg)]
            s = raw_data.setdefault("settings", {})
            s["email_templates"]  = templates
            s["active_template"]  = "Legacy Template"
            self._save_raw(raw_data)
        return templates

    def save_email_templates(self, templates: list):
        raw_data = self._get_raw()
        raw_data.setdefault("settings", {})["email_templates"] = templates
        self._save_raw(raw_data)

    def get_active_template_name(self) -> str:
        s = self._get_raw().get("settings", {})
        templates = s.get("email_templates", [])
        name = s.get("active_template", "")
        # Fall back to first template if stored name no longer exists
        if templates and not any(t["name"] == name for t in templates):
            name = templates[0]["name"]
        return name

    def set_active_template(self, name: str):
        raw_data = self._get_raw()
        raw_data.setdefault("settings", {})["active_template"] = name
        self._save_raw(raw_data)

    def get_active_template(self) -> dict | None:
        templates = self.get_email_templates()
        name = self.get_active_template_name()
        for t in templates:
            if t["name"] == name:
                return t
        return templates[0] if templates else None
