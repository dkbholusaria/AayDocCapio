"""GST proceedings data model.

GST has its own notice/order shape (one flat list, not Income Tax proceeding
cards), so this model is separate from :mod:`ui.eproceedings_model`. It reads
the GST ``_meta.json`` files written by
:func:`automation.gst.notices.download_gst_notices`.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from automation.gst.notices import distinct_id

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_CLOSED_WORDS = ("closed", "order passed", "disposed", "completed", "final")

# Formats tried on the whole (time-stripped) string. Month names before plain
# numeric days so "17-Nov-2025" and "17 Nov 2025" both reach %d-%b-%Y.
_MONTH_FORMATS = ("%d-%b-%Y", "%d-%b-%y", "%d %b %Y", "%d %b %y",
                  "%d-%B-%Y", "%d %B %Y", "%d-%m-%Y", "%d/%m/%Y",
                  "%d.%m.%Y", "%Y-%m-%d", "%Y/%m/%d")
_TIME_SUFFIX_RE = re.compile(r"[T\s]+\d{1,2}:\d{2}(?::\d{2})?.*$")
_DISPLAY_FMT = "%d-%b-%Y"
_EMPTY_DATE_TOKENS = ("na", "n/a", "-")


@dataclass
class GstDoc:
    id: str
    kind: str
    title: str
    label: str
    files: list = field(default_factory=list)


@dataclass
class GstCase:
    id: str
    client_key: str
    client_name: str
    gstin: str
    trade_name: str
    notice_type: str
    ref_id: str
    description: str
    section: str
    issued: str
    due: str
    raw_status: str
    status: str
    responded: bool
    is_order: bool
    amount: str = ""
    doc_id: str = ""
    app_def_id: str = ""
    case_id: str = ""
    order_id: str = ""
    reply_id: str = ""
    detail_url: str = ""
    docs: list = field(default_factory=list)
    root: str = ""
    downloaded_at: str = ""
    case_source: str = ""        # "case" | "notice" | "" (from _meta.json)
    issued_raw: str = ""         # portal text as archived in _meta.json
    due_raw: str = ""            # portal text as archived in _meta.json
    legacy_ref_id: bool = False  # True when a schema-1 fake case id was hidden
    arn: str = ""                # ARN from the case-task feed
    appln_cd: str = ""           # portal application code (e.g. CNREG)
    # -- B-40 WS-2 (all defaulted so older construction sites keep working) --
    case_open: bool = True             # final word: derived close + manual override
    remanded: bool = False
    portal_closed: bool = False        # closed by the portal (order/appeal row)
    chain_key: str = ""                # set by build_cases (case_chain_key)
    history: list = field(default_factory=list)      # [GstTimelineEntry]
    limitations: list = field(default_factory=list)  # [GstLimitation]
    chains: list = field(default_factory=list)       # sibling cases in the chain
    detail_kind: str = "notice"        # notice | order | appeal-order | remand | hearing
    hearing_date: str = ""
    reply_due_date: str = ""
    payment_due_date: str = ""
    order_date: str = ""
    period_from: str = ""
    period_to: str = ""
    case_tpe_cd: str = ""
    case_type_name: str = ""
    has_appeal_order: bool = False     # chain reports an appeal order
    details: list = field(default_factory=list)   # _meta.json "details" entries
    # -- F-133: appeal <-> order linking (separate portal cases) --
    linked_case_ref: str = ""          # order number this appeal was filed against
    has_appeal: bool = False           # chain contains a filed appeal
    linked_order: object = None        # the order case this appeal challenges

    @property
    def title(self) -> str:
        parts = [self.notice_type or "GST Notice"]
        if self.section:
            parts.append(f"u/s {self.section}")
        return " ".join(parts)

    @property
    def file_count(self) -> int:
        return sum(len(doc.files) for doc in self.docs)

    # -- WS-2 display contract -------------------------------------------
    # The widgets never parse dates or invent ids; they render these.

    @property
    def display_issued(self) -> str:
        """Issue date as ``DD-Mon-YYYY``; "" when the portal text is not one."""
        return _display_date(self.issued)

    @property
    def display_due(self) -> str:
        """Reply due date as ``DD-Mon-YYYY``; "" when there is no real date.

        The portal's "As Applicable*" on case-task rows is a sentinel; the
        real date, when it exists, comes from the case folder's details.
        """
        parsed = _parse_date(self.due)
        if parsed is None:
            parsed = _due_date_from_details(self)
        return _fmt_date(parsed) if parsed is not None else ""

    @property
    def display_case_id(self) -> str:
        """The real litigation Case ID, "" when none — never a copy of ref."""
        return self.case_id

    @property
    def secondary_id_label(self) -> str:
        """Label for :attr:`app_def_id`, the portal's own name for it."""
        return "Application Def ID"

    @property
    def reference(self) -> str:
        """The ARN / Reference No the portal links a notice with."""
        return self.ref_id


def _parse_date(value: str):
    """Parse a portal date string; ``None`` for sentinels and junk.

    The portal writes dates as ``17-Nov-2025``, ``17 Nov 2025``,
    ``2025-11-17 10:00:00`` and plain ``DD/MM/YYYY``, and uses
    ``As Applicable*`` as a due-date sentinel. Everything here is parsed on
    the whole string (after dropping a trailing time), not on its first
    token, so the space-separated month forms are not cut down to a day.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    # The litigation case-task feed sends epoch milliseconds as a string
    # (e.g. "1704825000000").  Treat 10-13 digit numbers as epoch seconds or
    # milliseconds so old _meta.json files can still be compared by date.
    if text.isdigit() and 10 <= len(text) <= 13:
        try:
            seconds = int(text) / (1000 if len(text) >= 12 else 1)
            # Portal timestamps are IST midnight; convert before taking the
            # calendar date so a 00:00 IST record is not shown as yesterday.
            stamp = datetime.fromtimestamp(
                seconds, tz=timezone.utc) + timedelta(hours=5, minutes=30)
            return stamp.date()
        except (ValueError, OverflowError, OSError):
            return None
    lowered = text.lower()
    if lowered.startswith("as ") or lowered in _EMPTY_DATE_TOKENS:
        return None
    text = _TIME_SUFFIX_RE.sub("", text).strip()
    for fmt in _MONTH_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # Month names strptime does not recognise in full ("Sept"), and month
    # tokens inside a longer cell such as "Issued on 17 Nov 2025".
    match = re.search(r"(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ](\d{2,4})", text)
    if match:
        day, month, year = match.groups()
        month_num = _MONTHS.get(month[:3].lower())
        if month_num:
            year_num = int(year)
            if year_num < 100:
                year_num += 1900 if year_num >= 70 else 2000
            try:
                return date(year_num, month_num, int(day))
            except ValueError:
                return None
    return None


def _fmt_date(value) -> str:
    """Format a :class:`date` as ``DD-Mon-YYYY``; pass strings through."""
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.strftime(_DISPLAY_FMT)
    return (value or "").strip()


def _display_date(value) -> str:
    """Normalise a raw date string to ``DD-Mon-YYYY``.

    Unlike Income Tax, GST drops text it cannot parse: the portal's
    "As Applicable*" is a sentinel, not a date, and showing it in a compact
    line reads as wrong. The raw value stays on the case for tooltips/export.
    """
    parsed = _parse_date(value)
    return _fmt_date(parsed) if parsed is not None else ""


def _today() -> date:
    return date.today()


def _client_identity(folder_name: str) -> tuple[str, str]:
    if "-" in folder_name:
        key, name = folder_name.split("-", 1)
        return key.strip(), name.strip()
    return folder_name.strip(), folder_name.strip()


def _assessee_for(key: str, assessees: list[dict]) -> dict:
    target = (key or "").upper()
    for assessee in assessees or []:
        if (assessee.get("pan") or "").upper() == target:
            return assessee
        if (assessee.get("gst_username") or "").upper() == target:
            return assessee
    return {}


def _load_meta(root: str) -> dict:
    try:
        with open(os.path.join(root, "_meta.json"), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def iter_gst_roots(root: str) -> list[str]:
    root = os.path.abspath(root or "")
    if not os.path.isdir(root):
        return []
    if os.path.basename(root).lower() in ("gst-proceedings", "gst_proceedings"):
        return [root]
    found = []
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    for entry in entries:
        candidate = os.path.join(root, entry)
        if not os.path.isdir(candidate):
            continue
        for folder in ("GST-Proceedings", "GST_Proceedings"):
            target = os.path.join(candidate, folder)
            if os.path.isdir(target):
                found.append(target)
                break
    return found


def _status_from(meta_entry: dict, replied: bool, is_order: bool,
                 due: str, today: date) -> str:
    raw = (meta_entry.get("status") or "").strip()
    low = raw.lower()
    # B-134: an order is an open action — the appeal decision is still ahead.
    # The notice/reply rows it closes are handled per chain in _finish_cases;
    # the order itself must never disappear as "Closed" merely because the
    # portal says the case is over.
    if is_order or meta_entry.get("order_files"):
        return "Open"
    if any(word in low for word in _CLOSED_WORDS):
        return "Closed"
    if replied:
        return "Replied"
    due_date = _parse_date(due)
    if due_date is not None and due_date < today:
        return "Overdue"
    return "Open"


def _same_id(left: str, right: str) -> bool:
    """Compare two portal ids loosely: case, whitespace and numeric zeros.

    The queue stores ``caseId`` as an int in the JSON payload and as a string
    on disk, and the portal is not consistent about id casing.
    """
    def _key(raw: str) -> str:
        raw = (raw or "").strip().casefold()
        return raw.lstrip("0") if raw.isdigit() else raw

    left_key, right_key = _key(left), _key(right)
    return bool(left_key) and left_key == right_key


def _legacy_case_id(entry: dict, case_id: str, app_def_id: str,
                    ref_id: str) -> bool:
    """True when a schema-1 entry's ``case_id`` is the fake id we used to write.

    Schema 1 stored ``case_id = caseId or appDefId or refId``. So for an old
    entry, a "case id" equal to the reference (no app-def, not a case task) or
    equal to the app-def is not a case id at all. Schema-2 entries are trusted
    as written, even when a real ``caseId`` happens to equal the ARN.
    """
    if not case_id or not ref_id and not app_def_id:
        return False
    if (entry.get("source") or "").strip() == "case":
        return False
    if app_def_id and _same_id(case_id, app_def_id):
        return True
    return not app_def_id and _same_id(case_id, ref_id)


def build_cases(root: str, assessees: list[dict] | None = None,
                today: date | None = None,
                case_state: dict | None = None,
                doc_overrides: dict | None = None) -> list[GstCase]:
    raw = _scan_cases(root, assessees, today)
    return _finish_cases(raw, case_state, doc_overrides, today)


def _scan_cases(root: str, assessees: list[dict] | None = None,
                today: date | None = None) -> list[GstCase]:
    """Raw one-row-per-notice scan of every client's ``_meta.json``."""
    current = today or _today()
    assessees = assessees or []
    cases: list[GstCase] = []
    for gst_root in iter_gst_roots(root):
        client_folder = os.path.basename(os.path.dirname(gst_root))
        client_key, folder_name = _client_identity(client_folder)
        assessee = _assessee_for(client_key, assessees)
        client_name = (assessee.get("name") or folder_name or client_key).strip()
        meta = _load_meta(gst_root)
        downloaded_at = (meta.get("downloaded_at") or "").strip()
        try:
            schema = int(meta.get("schema") or 1)
        except (TypeError, ValueError):
            schema = 1

        for position, entry in enumerate(meta.get("notices") or [], start=1):
            try:
                index = int(entry.get("index"))
            except (TypeError, ValueError):
                index = position
            if index <= 0:
                index = position

            files = list(entry.get("files") or [])
            reply_files = list(entry.get("reply_files") or [])
            order_files = list(entry.get("order_files") or [])
            is_order = bool(entry.get("is_order")) or bool(order_files)
            replied = bool(entry.get("responded")) or bool(reply_files)
            notice_type = (entry.get("notice_type") or "").strip()
            ref_id = (entry.get("ref_id") or "").strip()
            due = (entry.get("due_date") or "").strip()
            raw_case_id = (entry.get("case_id") or "").strip()
            raw_app_def = (entry.get("app_def_id") or "").strip()
            source = (entry.get("source") or "").strip()
            order_id = (entry.get("order_id") or "").strip()
            legacy = (schema < 2 and raw_case_id
                      and _legacy_case_id(entry, raw_case_id, raw_app_def, ref_id))
            # None of the three ids may be a copy of another: a portal column
            # that repeats the reference / order id is not a case id.
            case_id = "" if legacy else distinct_id(
                raw_case_id, ref_id, order_id, raw_app_def)
            app_def_id = distinct_id(raw_app_def, ref_id, order_id, case_id)
            status = _status_from(entry, replied, is_order, due, current)

            docs: list[GstDoc] = []
            for kind, rels in (
                    ("notice", [f for f in files if f not in reply_files and f not in order_files]),
                    ("reply", reply_files),
                    ("order", order_files)):
                for rel in rels:
                    docs.append(GstDoc(
                        id=f"{client_key}:{index}:{kind}:{rel}",
                        kind=kind,
                        title=os.path.basename(rel),
                        label=f"{notice_type or 'Notice'} — {os.path.basename(rel)}",
                        files=[rel],
                    ))
            if not docs and files:
                for rel in files:
                    docs.append(GstDoc(
                        id=f"{client_key}:{index}:file:{rel}",
                        kind="notice",
                        title=os.path.basename(rel),
                        label=os.path.basename(rel),
                        files=[rel],
                    ))

            cases.append(GstCase(
                id=f"{client_key}:{index:02d}",
                client_key=client_key,
                client_name=client_name,
                gstin=(entry.get("gstin") or "").strip(),
                trade_name=(entry.get("trade_name") or "").strip(),
                notice_type=notice_type,
                ref_id=ref_id,
                description=(entry.get("description") or "").strip(),
                section=(entry.get("section") or "").strip(),
                issued=(entry.get("issued_on") or "").strip(),
                due=due,
                raw_status=(entry.get("status") or "").strip(),
                status=status,
                responded=replied,
                is_order=is_order,
                amount=(entry.get("amount") or "").strip(),
                doc_id=(entry.get("doc_id") or "").strip(),
                app_def_id=(entry.get("app_def_id") or "").strip(),
                case_id=case_id,
                order_id=order_id,
                reply_id=(entry.get("reply_id") or "").strip(),
                detail_url=(entry.get("detail_url") or "").strip(),
                docs=docs,
                root=gst_root,
                downloaded_at=downloaded_at,
                case_source=source,
                issued_raw=(entry.get("issued_on") or "").strip(),
                due_raw=due,
                legacy_ref_id=bool(legacy),
                arn=(entry.get("arn") or "").strip(),
                appln_cd=(entry.get("appln_cd") or "").strip(),
                **{key: (entry.get(key) or ([] if key == "details" else ""))
                   for key in ("hearing_date", "reply_due_date",
                               "payment_due_date", "order_date", "period_from",
                               "period_to", "case_tpe_cd", "case_type_name",
                               "details")
                   if isinstance(entry.get(key), (list,) if key == "details"
                                 else (str,))},
            ))
    cases.sort(key=lambda c: (_sort_date(c.issued), c.client_name.lower(),
                              c.notice_type.lower()))
    return cases


def _sort_date(value: str) -> date:
    return _parse_date(value) or date.min


# ---------------------------------------------------------------------------
# Closing state: derived from the portal, then overridden by the user
# ---------------------------------------------------------------------------

def _state_entry_for(case: GstCase, case_state: dict | None) -> dict | None:
    """Find the ``gst_case_state`` entry for a case (``None`` when unset).

    Entries are keyed by ``case.id`` (``"<client_key>:<index>"``) and also
    carry the record's ``ref_id``. The portal renumbers rows when it adds a
    new one, so an entry whose stored reference is a *different* record must
    not be applied to the row that now holds that index; the scan below then
    finds the entry by reference instead. That keeps a manual close on the
    notice it was made for.
    """
    state = case_state if isinstance(case_state, dict) else {}
    ref = _clean_key(case.ref_id)
    entry = state.get(case.id)
    if isinstance(entry, dict):
        stored = _clean_key(entry.get("ref_id"))
        if not stored or not ref or stored.upper() == ref.upper():
            return entry
    if not ref:
        return None
    for key, candidate in state.items():
        if not isinstance(candidate, dict):
            continue
        if not str(key).startswith(f"{case.client_key}:"):
            continue
        stored_ref = _clean_key(candidate.get("ref_id"))
        if stored_ref and stored_ref.upper() == ref.upper():
            return candidate
    return None


def _doc_override_for(case: GstCase, doc_overrides: dict | None) -> dict:
    overrides = doc_overrides if isinstance(doc_overrides, dict) else {}
    for key in (f"gst:{case.id}", f"gst:{case.ref_id}", case.id):
        entry = overrides.get(key)
        if isinstance(entry, dict):
            return entry
    return {}


def _detail_bucket(case: GstCase) -> str:
    """Best document kind for a single record (order / appeal-order / ...)."""
    if case.is_order:
        text = " ".join([case.notice_type or ""] + [
            str((d or {}).get("doc_type") or "") for d in case.details or []])
        if "appeal" in text.lower():
            return "appeal-order"
        return "order"
    for detail in case.details or []:
        bucket = str((detail or {}).get("bucket") or "").lower()
        if bucket == "remand":
            return "remand"
        if bucket in ("order", "rectification"):
            return "order"
    return "notice"


def _derive_status(case: GstCase, today: date) -> str:
    """Final status shown in the table and the hub.

    A ``gst_case_state`` "closed" entry is the final word (a manual reopen of
    an order case keeps it open — reviewer decision A); otherwise the portal's
    own close state is used, then the reply/overdue words.
    """
    if not case.case_open:
        return "Closed"
    if case.remanded and not case.is_order:
        return "Remanded"
    if case.is_order:
        # B-134: an order is an open action until an appeal order exists. Its
        # own "due date" (often a payment date) must not turn it into Overdue.
        if case.has_appeal_order:
            return "Under appeal"
        if case.has_appeal:
            return "Closed"          # s.107 listed: the order is linked to its appeal
        if _is_demand_order(case):
            s107 = _appeal_clock(case, "107")
            if s107 is not None and s107[1] < today:
                return "Urgent overdue"   # 3 months gone, no appeal filed
        return "Open"
    if case.responded:
        return "Replied"
    due = _due_date_of(case)
    if due is not None and due < today:
        return "Overdue"
    return "Open"


def _finish_cases(cases: list[GstCase], case_state, doc_overrides,
                  today) -> list[GstCase]:
    """Chain, close, timeline and limitation enrichment, in that order."""
    current = today or _today()
    chains = build_chains(cases)
    for chain in chains:
        chain_portal_closed = bool(chain["portal_closed"])
        orders = [row for row in chain["cases"] if row.is_order]
        for case in chain["cases"]:
            case.chain_key = chain["key"]
            case.chains = list(chain["cases"])
            case.remanded = bool(chain["remanded"])
            case.has_appeal_order = bool(chain["has_appeal_order"])
            case.has_appeal = bool(chain["has_appeal"])
            if case.is_order:
                # B-134: the order is an open action for the appeal decision,
                # even when the portal calls the case closed.
                case.portal_closed = False
                case.case_open = True
            elif _closed_by_later_order(case, orders):
                case.portal_closed = True
                case.case_open = False
            else:
                case.portal_closed = chain_portal_closed
                case.case_open = not chain_portal_closed
    for case in cases:
        entry = _state_entry_for(case, case_state)
        if isinstance(entry, dict) and "closed" in entry:
            case.case_open = not bool(entry["closed"])
        if _doc_override_for(case, doc_overrides).get("replied"):
            case.responded = True
    for case in cases:
        case.detail_kind = _detail_bucket(case)
        case.status = _derive_status(case, current)
        case.history = build_timeline(case)
        case.limitations = compute_limitations(case, current)
    return cases


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------

# Case-folder detail keys that hold a reply/payment due date, in the order
# they should win. The case-task feed itself only says "As Applicable*".
_DUE_DETAIL_KEYS = ("reply_due_date", "due_date", "payment_due_date")


def _due_date_from_details(case: GstCase) -> date | None:
    """Reply/payment due date recorded in the case folder, if any."""
    for key in _DUE_DETAIL_KEYS:
        for detail in case.details or []:
            if isinstance(detail, dict):
                parsed = _parse_date(detail.get(key))
                if parsed is not None:
                    return parsed
    return None


def _due_date_of(case: GstCase) -> date | None:
    """Parsed reply/payment due date for a case (None when unset/sentinel).

    The portal's notice feed can say "As Applicable*" while the case folder
    it belongs to carries the real reply/payment due date, so the folder's
    dates are the fallback rather than a blank due date forever.
    """
    for value in (case.due, case.reply_due_date, case.payment_due_date):
        parsed = _parse_date(value)
        if parsed is not None:
            return parsed
    return _due_date_from_details(case)


def _entry_kind_from_text(text: str) -> str:
    low = (text or "").lower()
    if "adjourn" in low:
        return "adjournment"
    if "hearing" in low:
        return "hearing"
    if "remand" in low:
        return "remand"
    if "appeal" in low:
        return "appeal-order"
    if "rectif" in low:
        return "order"
    return ""


def _hearing_rows(case: GstCase) -> list[GstTimelineEntry]:
    rows: list[GstTimelineEntry] = []
    if case.hearing_date:
        date_text = _display_date(case.hearing_date)
        if date_text:
            rows.append(GstTimelineEntry(
                key=f"{case.id}:hearing:{date_text}",
                case_id=case.id, kind="hearing",
                title="Personal hearing",
                date_text=date_text, status="Scheduled", parent=case.id))
    seen = {row.key for row in rows}
    for position, detail in enumerate(case.details or [], start=1):
        if not isinstance(detail, dict):
            continue
        text = " ".join(str(detail.get(key) or "") for key in
                        ("doc_type", "ntcsubj", "folder", "order_type"))
        kind = _entry_kind_from_text(text)
        date_value = (detail.get("hearing_date")
                      or detail.get("notice_date")
                      or detail.get("order_date"))
        date_text = _display_date(date_value)
        if kind in ("hearing", "adjournment") and date_text:
            key = f"{case.id}:{kind}:{position}:{date_text}"
            if key in seen:
                continue
            seen.add(key)
            title = ("Adjournment" if kind == "adjournment"
                     else (detail.get("hearing_subject") or "Personal hearing"))
            rows.append(GstTimelineEntry(
                key=key, case_id=case.id, kind=kind, title=str(title),
                date_text=date_text, parent=case.id,
                note=str(detail.get("order_reason") or detail.get("venue")
                         or "")))
    return rows


def _document_rows(case: GstCase) -> list[GstTimelineEntry]:
    rows: list[GstTimelineEntry] = []
    for position, detail in enumerate(case.details or [], start=1):
        if not isinstance(detail, dict):
            continue
        bucket = str(detail.get("bucket") or "").lower()
        if bucket in ("order", "rectification"):
            kind = "order"
        elif bucket == "remand":
            kind = "remand"
        elif bucket == "reply":
            kind = "reply"
        elif bucket in ("notice",):
            kind = "notice"
        else:
            continue
        date_text = _display_date(detail.get("order_date")
                                  or detail.get("notice_date")
                                  or detail.get("reply_date"))
        if kind == "notice" and date_text == case.display_issued:
            continue          # the record's own issue row already covers it
        title = (detail.get("order_type") or detail.get("doc_type")
                 or detail.get("folder") or kind).strip()
        rows.append(GstTimelineEntry(
            key=f"{case.id}:detail:{bucket}:{position}",
            case_id=case.id,
            kind=("appeal-order" if "appeal" in title.lower() and kind == "order"
                  else kind),
            title=str(title).title() if str(title).isupper() else str(title),
            date_text=date_text,
            status=("Closed" if kind in ("order", "rectification")
                    else ""),
            parent=case.id,
            note=str(detail.get("order_no") or detail.get("order_number")
                     or detail.get("reference_no") or "")))
    return rows


def build_timeline(case: GstCase) -> list[GstTimelineEntry]:
    """Portal rows of a case's own chain, oldest first (stable keys)."""
    rows: list[GstTimelineEntry] = []
    issued_text = case.display_issued
    rows.append(GstTimelineEntry(
        key=f"{case.id}:issued",
        case_id=case.id,
        kind=case.detail_kind or "notice",
        title=case.title,
        date_text=issued_text,
        status=case.status,
        files=[rel for doc in case.docs for rel in (doc.files or [])
               if doc.kind in ("notice", "order")],
        parent="",
    ))
    rows.extend(_document_rows(case))
    rows.extend(_hearing_rows(case))
    if case.responded:
        reply_date = _display_date(case.reply_id) or ""
        rows.append(GstTimelineEntry(
            key=f"{case.id}:reply",
            case_id=case.id, kind="reply",
            title="Reply filed", date_text=reply_date,
            status="Replied", parent=case.id,
            files=[rel for doc in case.docs if doc.kind == "reply"
                   for rel in (doc.files or [])]))
    rows = _dedupe_rows(rows)
    rows.sort(key=lambda row: (_sort_date(row.date_text),
                               _kind_order(row.kind), row.key))
    return rows


def _kind_order(kind: str) -> int:
    return {"notice": 0, "hearing": 1, "adjournment": 2, "reply": 3,
            "order": 4, "appeal-order": 5, "remand": 6,
            "manual": 7}.get(kind, 3)


def _dedupe_rows(rows: list[GstTimelineEntry]) -> list[GstTimelineEntry]:
    seen = set()
    unique = []
    for row in rows:
        if row.key in seen:
            continue
        seen.add(row.key)
        unique.append(row)
    return unique


def timeline_entries(case: GstCase, manual: list[dict] | None = None
                     ) -> list[GstTimelineEntry]:
    """Portal rows plus manual entries (``{date, action, note}`` from store)."""
    rows = list(case.history or build_timeline(case))
    for position, entry in enumerate(manual or [], start=1):
        if not isinstance(entry, dict):
            continue
        date_text = _display_date(entry.get("date") or entry.get("ts") or "")
        note = (entry.get("note") or entry.get("label") or "").strip()
        if not date_text and not note:
            continue
        rows.append(GstTimelineEntry(
            key=f"{case.id}:manual:{position}:{date_text}",
            case_id=case.id, kind="manual",
            title=("Note" if entry.get("action") in (None, "", "note")
                   else str(entry.get("action")).replace("_", " ").title()),
            date_text=date_text,
            status="", note=note, source="manual", parent=case.id))
    rows.sort(key=lambda row: (_sort_date(row.date_text),
                               _kind_order(row.kind), row.key))
    return rows


# ---------------------------------------------------------------------------
# Limitation clocks
# ---------------------------------------------------------------------------
#
# Statutory arithmetic, worked out for planning only:
#   * reply/payment        -> the portal's own due date
#   * s.73(1) / s.74(1)    -> 3 years from the due date of the annual return
#                             (GSTR-9) for the tax period of the notice
#   * s.73(10) / s.74(10)  -> 3 years from the due date of the annual return
#                             for the FY in which the order was passed
#   * s.107(1)             -> 3 months + 1 month condonation from the date the
#                             order was communicated
#   * s.112(1)             -> 3 months from the date the first-appeal order was
#                             communicated (GST Appellate Tribunal)
# Every date here is COMPUTED and must be verified against the portal and the
# Act (extensions by notification are not modelled). The UI shows
# LIMITATION_NOTE wherever these rows appear.

def _add_months(value: date, months: int) -> date:
    import calendar
    total = value.year * 12 + (value.month - 1) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))


def _add_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


def _within_months(value: date, months: int) -> date:
    """End of a "within N months from <date>" period.

    A period of three months beginning on 01-Feb ends on 30-Apr, so the day
    before the same date three months later — not on 01-May.
    """
    return _add_months(value, months) - timedelta(days=1)


def _fy_of(value: date) -> str:
    """Indian FY label for a date, e.g. ``"2017-18"``."""
    start = value.year if value.month >= 4 else value.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def _annual_return_due(fy_start: int) -> date:
    """Due date of GSTR-9 for the FY starting in ``fy_start`` (31 Dec).

    Statutory date only; extension notifications are not modelled.
    """
    return date(fy_start + 1, 12, 31)


_PERIOD_RE = re.compile(
    r"(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ](\d{2,4})"
    r"|(\d{4})-(\d{2})-(\d{2})"
    r"|(\d{2})/(\d{4})")


def _parse_period(value) -> date | None:
    """First date found in a tax-period string, if any."""
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    match = _PERIOD_RE.search(text)
    if not match:
        return None
    if match.group(1):
        day, month, year = match.group(1), match.group(2), match.group(3)
        month_num = _MONTHS.get(month[:3].lower())
        if not month_num:
            return None
        year_num = int(year) + (2000 if len(year) == 2 else 0)
        try:
            return date(year_num, month_num, int(day))
        except ValueError:
            return None
    if match.group(4):
        try:
            return date(int(match.group(4)), int(match.group(5)),
                        int(match.group(6)))
        except ValueError:
            return None
    return None


def _limitation_status(due: date, satisfied: bool, today: date) -> str:
    if satisfied:
        return "Satisfied"
    if due < today:
        return "Overdue"
    if (due - today).days <= 7:
        return "Due soon"
    return "Open"


def _elapsed_pct(start: date | None, due: date, today: date) -> int:
    if start is None:
        return 0
    span = (due - start).days
    if span <= 0:
        return 100 if today >= due else 0
    elapsed = (today - start).days
    return int(max(0, min(100, round(elapsed * 100 / span))))


def _record_provision(case: GstCase) -> str:
    """s.73 vs s.74 for the record (from its section field / detail rows)."""
    texts = [case.section or ""] + [str((d or {}).get("section") or "")
                                    for d in case.details or []]
    joined = " ".join(texts)
    numbers = set(re.findall(r"\b7[34]\b", joined))
    if "74" in numbers:
        return "s.74"
    return "s.73"


def _section_numbers(case: GstCase) -> set[str]:
    texts = [case.section or ""] + [str((d or {}).get("section") or "")
                                    for d in case.details or []]
    return set(re.findall(r"\b\d+\b", " ".join(texts)))


def _period_start(case: GstCase) -> date | None:
    """First date of the tax period of a notice/order, when one parses."""
    candidates = [case.period_from, case.period_to]
    for detail in case.details or []:
        if isinstance(detail, dict):
            candidates += [detail.get("period_from"), detail.get("period_to")]
    candidates.append(case.description)
    for value in candidates:
        parsed = _parse_period(value)
        if parsed is not None:
            return parsed
    return None


def _order_date(case: GstCase) -> date | None:
    for value in (case.order_date, case.issued, case.display_issued):
        parsed = _parse_date(value)
        if parsed is not None:
            return parsed
    for detail in case.details or []:
        if isinstance(detail, dict):
            parsed = _parse_date(detail.get("order_date"))
            if parsed is not None:
                return parsed
    return None


def _period_label(start: date | None) -> str:
    return _fy_of(start) if start is not None else ""


def _lim_clock_row(case: GstCase, suffix: str, title: str, provision: str,
                   start: date | None, due: date, today: date, basis: str,
                   satisfied: bool = False) -> GstLimitation:
    return GstLimitation(
        key=f"{case.id}:limitation:{suffix}",
        title=title,
        provision=provision,
        due_date=_fmt_date(due),
        status=_limitation_status(due, satisfied, today),
        elapsed_pct=_elapsed_pct(start, due, today),
        source_doc=case.id,
        basis=basis,
    )


def _within_months_date(value: date, months: int) -> date:
    """Last day of a "within N months" period that starts on ``value``."""
    return _within_months(value, months)


def _is_demand_order(case: GstCase) -> bool:
    """True for an order that carries a demand (the appealable kind).

    Appeal orders, remand orders and proceeding-closure orders are not
    demand orders; only these start the s.107 / s.112 windows.
    """
    text = " ".join(str(v) for v in (case.notice_type, case.case_type_name,
                                     case.description)
                    + tuple((d or {}).get("doc_type", "")
                            for d in case.details or []
                            if isinstance(d, dict))).lower()
    if "appeal" in text or "remand" in text:
        return False
    if "dropped" in text or "closure" in text:
        return False
    return True


def _appeal_clock(case: GstCase, which: str) -> tuple[date, date] | None:
    """(start, deadline) of the appeal window for this record.

    ``107`` — first appeal, 3 months from the date the order is
    communicated; ``112`` — second appeal, 3 months from the appeal order.
    Strictly 3 months: the extra condonation month is not counted (F-133).
    """
    start = _order_date(case)
    if start is None:
        return None
    return start, _within_months_date(start, 3)


def _limitation_rows(case: GstCase, today: date) -> list[GstLimitation]:
    """Limitation rows for one record; uncomputable rows are ``Info``."""
    rows: list[GstLimitation] = []
    current = today

    # 1. Reply / payment clock — the portal's own due date.
    due = _due_date_of(case)
    if due is not None and not case.is_order and not case.responded:
        rows.append(_lim_clock_row(
            case, "reply", "Reply / payment due", "Notice",
            _parse_date(case.issued), due, current,
            "Portal reply/payment due date shown against this notice."))

    provision = _record_provision(case)
    numbers = _section_numbers(case)
    kind = case.detail_kind or ("order" if case.is_order else "notice")

    # 2. Demand orders: s.73(1) / s.74(1) and s.73(10) / s.74(10).
    is_demand = kind == "order"
    if is_demand:
        order_date = _order_date(case)
        period = _period_start(case)
        sub = provision.split(".")[1]
        if period is not None:
            fy_start = int(_fy_of(period).split("-")[0])
            return_due = _annual_return_due(fy_start)
            rows.append(_lim_clock_row(
                case, f"{sub}-1",
                f"Order within {sub}(1) — original demand",
                f"{provision}(1)",
                return_due, _add_years(return_due, 3), current,
                f"3 years from the GSTR-9 due date "
                f"({_fmt_date(return_due)}) for FY {_fy_of(period)}, the period "
                f"of the notice. Computed and must be verified."))
        else:
            rows.append(GstLimitation(
                key=f"{case.id}:limitation:{sub}-1",
                title=f"Order within {sub}(1) — original demand",
                provision=f"{provision}(1)",
                basis="The portal did not give the tax period, so no date is "
                      "computed. Check the notice for the period.",
                source_doc=case.id, status="Info"))
    if is_demand and order_date is not None:
        sub = provision.split(".")[1]
        fy_start = int(_fy_of(order_date).split("-")[0])
        order_return_due = _annual_return_due(fy_start)
        rows.append(_lim_clock_row(
            case, f"{sub}-10",
            f"Order within {sub}(10) — reconsideration / late order",
            f"{provision}(10)",
            order_return_due, _add_years(order_return_due, 3), current,
            f"3 years from the GSTR-9 due date "
            f"({_fmt_date(order_return_due)}) for FY {_fy_of(order_date)}, "
            f"the year the order was passed. Computed and must be verified."))
    elif is_demand:
        sub = provision.split(".")[1]
        rows.append(GstLimitation(
            key=f"{case.id}:limitation:{sub}-10",
            title=f"Order within {sub}(10) — reconsideration / late order",
            provision=f"{provision}(10)",
            basis="No order date found, so this date is not computed.",
            source_doc=case.id, status="Info"))

    # 3. First appeal — s.107(1). Strictly 3 months from the date the order
    #    is communicated (F-133 decision: the extra 1-month condonation is not
    #    counted, so no appeal by then makes the order "Urgent overdue").
    #    Only demand orders are appealable; appeal orders have their own s.112
    #    clock and closure/remand orders have no appeal window at all.
    if kind == "order" and is_demand:
        satisfied_107 = bool(case.has_appeal)
        passed = _appeal_clock(case, "107")
        if passed is not None:
            rows.append(_lim_clock_row(
                case, "107-1",
                "Appeal to the appellate authority",
                "s.107(1)",
                passed[0], passed[1], current,
                f"3 months from {_fmt_date(passed[0])}, the date of the "
                f"order (up to {_fmt_date(passed[1])}). Computed and must be "
                f"verified.", satisfied=satisfied_107))

    # 4. Second appeal — s.112(1) (3 months from the appeal order).
    if kind == "appeal-order":
        passed = _order_date(case)
        if passed is not None:
            due = _within_months(passed, 3)
            rows.append(_lim_clock_row(
                case, "112-1",
                "Appeal to the GST Appellate Tribunal",
                "s.112(1)",
                passed, due, current,
                f"3 months from {_fmt_date(passed)}, the date of the "
                f"appeal order (up to {_fmt_date(due)}). Computed and must be "
                f"verified."))
    return rows


def compute_limitations(case: GstCase, today: date | None = None
                        ) -> list[GstLimitation]:
    """Computed limitation clocks for one GST record (never raises)."""
    current = today or _today()
    try:
        rows = _limitation_rows(case, current)
    except Exception:          # pragma: no cover - defensive; dates only
        rows = []
    if not case.case_open:
        # A closed case keeps its rows (and the real dates) but the open /
        # due-soon rows are labelled Info so no one chases a finished matter.
        for row in rows:
            if row.status in ("Open", "Due soon"):
                row.status = "Info"
    return rows


def derive_status(case: GstCase, today: date | None = None) -> str:
    """Status of a record; the manual close entry always wins."""
    if hasattr(case, "case_open") and not case.case_open:
        return "Closed"
    return _status_from(
        {"status": case.raw_status, "order_files": case.is_order},
        case.responded, case.is_order, case.due, today or _today())


_KPI_ROW_KEYS = ("cases", "open_cases", "fresh_notices", "due7", "due15",
                 "overdue", "under_appeal", "closed_by_order", "remanded",
                 "replied", "overdue_limitations")


def _notice_bucket(case: GstCase, today: date) -> str:
    """Classify an unreplied notice for the Fresh / Due-7 / Due-15 cards.

    fresh -> more than 15 days left, or no due date given
    due7  -> due within 0..7 days
    due15 -> due within 8..15 days
    ""    -> not an unreplied, open notice (or already overdue)
    """
    if case.is_order or case.responded or not case.case_open:
        return ""
    due = _due_date_of(case)
    if due is None:
        return "fresh"
    days = (due - today).days
    if days < 0:
        return ""
    if days <= 7:
        return "due7"
    if days <= 15:
        return "due15"
    return "fresh"


def _matches_kpi(case: GstCase, key: str, today: date) -> bool:
    """One predicate shared by :func:`kpis` and :func:`filter_cases`.

    The card's number and the row count when that card is selected are
    therefore the same computation and cannot drift.
    """
    if key in ("", None):
        return True
    if key in ("cases", "total"):
        return True
    if key == "open_cases":
        return bool(case.case_open)
    if key in ("fresh_notices", "due7", "due15"):
        return _notice_bucket(case, today) == key.replace("fresh_notices",
                                                          "fresh")
    if key == "overdue":
        due = _due_date_of(case)
        return (bool(case.case_open) and not case.responded
                and not case.is_order and due is not None and due < today)
    if key == "replied":
        return bool(case.responded)
    if key == "under_appeal":
        return bool(case.case_open) and case.has_appeal_order
    if key == "closed_by_order":
        return bool(case.portal_closed) and not case.case_open
    if key == "remanded":
        return bool(case.remanded) and bool(case.case_open)
    if key == "overdue_limitations":
        return any(row.status == "Overdue" for row in case.limitations or [])
    if key == "notices":
        return not case.is_order
    return True


def kpis(cases: list[GstCase], today: date | None = None) -> dict:
    """Counts for every KPI card. Row cards equal ``filter_cases(kpi=...)``."""
    current = today or _today()
    counts = {key: 0 for key in _KPI_ROW_KEYS}
    counts.update({"total": 0, "open": 0, "orders": 0, "files": 0,
                   "demand": 0.0, "notices": 0, "limitations": 0})
    for case in cases or []:
        counts["total"] += 1
        counts["files"] += case.file_count
        counts["limitations"] += len(case.limitations or [])
        if case.is_order:
            counts["orders"] += 1
            counts["demand"] += amount_value(case)
        else:
            counts["notices"] += 1
        for key in _KPI_ROW_KEYS:
            if _matches_kpi(case, key, current):
                counts[key] += 1
    counts["open"] = counts["open_cases"]
    return counts


def filter_cases(cases: list[GstCase], search: str = "",
                 status: str = "", notice_type: str = "",
                 kpi: str = "", today: date | None = None) -> list[GstCase]:
    """Search + status + type + KPI filter (all compose with AND)."""
    query = (search or "").strip().lower()
    wanted = (status or "").strip().lower()
    kind = (notice_type or "").strip()
    current = today or _today()
    result = []
    for case in cases or []:
        if wanted and wanted != "all" and case.status.lower() != wanted:
            continue
        if kind and case.notice_type != kind:
            continue
        if kpi and not _matches_kpi(case, kpi, current):
            continue
        if query:
            haystack = " ".join((
                case.client_name, case.client_key, case.gstin, case.trade_name,
                case.notice_type, case.ref_id, case.case_id, case.app_def_id,
                case.description, case.section, case.issued, case.due,
                case.display_issued, case.display_due, case.status,
                case.arn)).lower()
            if query not in haystack:
                continue
        result.append(case)
    return result
    return result


def case_folder(case: GstCase) -> str:
    return case.root


def amount_value(case: GstCase) -> float:
    """Parse the portal's amount text; 0.0 when it is 'NA'/blank/non-numeric.

    The portal sometimes serialises large amounts in Java's scientific
    notation (``4.2575676E7`` for 4,25,75,676).  A plain digit regex stops at
    the first decimal point and returns ``4.26``, undercounting by a factor
    of ten million, so try a full float parse before falling back to the
    first number in the text.
    """
    text = (case.amount or "").replace(",", "").replace("₹", "").strip()
    if not text or text.upper() in ("NA", "N/A", "-"):
        return 0.0
    try:
        return float(text)
    except ValueError:
        pass
    match = re.search(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text)
    return float(match.group(0)) if match else 0.0


# ---------------------------------------------------------------------------
# Proceeding grouping (F-129)
# ---------------------------------------------------------------------------

@dataclass
class GstTimelineEntry:
    """One row of a GST case timeline (portal document or manual note).

    ``key`` is stable across rescans (it is derived from the case id and the
    document identity), so a manual selection survives ``refresh()``.
    """

    key: str            # "<case.id>:issued"
    case_id: str
    kind: str           # notice | reply | order | appeal-order | remand
                        # | hearing | adjournment | manual
    title: str
    date_text: str = ""  # DD-Mon-YYYY or ""
    status: str = ""     # Open / Replied / Overdue / Urgent overdue /
                         # Under appeal / Remanded / Closed
    files: list = field(default_factory=list)   # paths relative to case.root
    parent: str = ""     # case.id this entry answers / follows
    source: str = "portal"                      # "portal" | "manual"
    note: str = ""


@dataclass
class GstLimitation:
    """One computed limitation clock for a GST case.

    The date is computed guidance for planning only — every row carries the
    plain-English ``basis`` so the user can check it against the notice.
    """

    key: str            # "<case.id>:limitation:<suffix>"
    title: str
    provision: str      # "s.73(1)" etc., verbatim for display
    due_date: str = ""  # DD-Mon-YYYY; "" when it cannot be computed
    status: str = "Info"  # Open | Due soon | Overdue | Satisfied | Info
    elapsed_pct: int = 0  # 0..100
    source_doc: str = ""    # the order/notice case.id that starts the clock
    basis: str = ""         # plain-English "how this date was reached"


LIMITATION_NOTE = ("Computed guidance, not legal advice. Dates are worked out "
                   "from the notice and the statutory provisions shown — "
                   "verify them against the portal and the Act.")


def _date_part(text: str) -> str:
    """``"01-Jan-2026"`` -> ``"2026-01-01"``; "" when it is not a date."""
    parsed = _parse_date(text)
    return parsed.isoformat() if parsed is not None else ""


def _clean_key(value) -> str:
    text = str(value or "").strip()
    return "" if text.upper() in ("", "NA", "N/A", "-") else text


_ARN_TOKEN_RE = re.compile(r"^(?:AA|AD|ZD|ZA|ZN|ZO)[0-9A-Z]{8,}$", re.I)


def _attachment_arn(case: GstCase) -> str:
    """ARN token carried by a case or by one of its attachment filenames."""
    arn = _clean_key(case.arn)
    if arn:
        return arn.upper()
    for doc in case.docs or []:
        for rel in doc.files or []:
            for token in re.split(r"[^A-Za-z0-9]+", os.path.basename(rel)):
                if _ARN_TOKEN_RE.match(token):
                    return token.upper()
    return ""


def _cnreg_chain_key(case: GstCase) -> str:
    """Chain key for registration-cancellation rows.

    CNREG rows often have no shared ``case_id`` and different references: the
    show-cause notice and the later dropping order are different portal
    records.  The shared ARN in their attachment names is the link.  Older
    data without the ARN falls back to the client + GSTIN, which is the
    registration-cancellation proceeding for that registration.
    """
    if (case.appln_cd or "").strip().upper() != "CNREG":
        return ""
    arn = _attachment_arn(case)
    if arn:
        return f"cnreg|{arn}"
    gstin = _clean_key(case.gstin)
    return f"cnreg|{case.client_key}|{gstin}" if gstin else f"cnreg|{case.client_key}"


def _is_appeal_case(case: GstCase) -> bool:
    """True for the filed appeal itself (not the order it produces)."""
    if case.is_order:
        return False
    text = " ".join((case.notice_type, case.case_tpe_cd,
                     case.case_type_name)).upper()
    return "APPEL" in text or "APPEAL" in text


def _appealed_order_ref(case: GstCase) -> str:
    """The order number an appeal was filed against, from its own details."""
    for key in ("appealed_order", "order_number", "reference_no"):
        for detail in case.details or []:
            if isinstance(detail, dict):
                value = _clean_key(detail.get(key))
                if value:
                    return value
    return ""


def link_appeals(cases: list[GstCase]) -> dict[str, str]:
    """Attach filed appeals to the order cases they challenge.

    An appeal is a separate portal case (its own caseId *and* ARN); the only
    link to the case it challenges is the appealed order number
    (``orddtl.ordnum``), which equals the order row's reference.  Returns
    ``{appeal chain key: order chain key}`` — whole chains, so every row of a
    multi-row appeal case moves together — and records the link on the appeal
    rows.  Appeals whose order is not in this download are left alone.
    """
    by_ref: dict[str, GstCase] = {}
    for case in cases or []:
        ref = _clean_key(case.ref_id)
        if ref:
            by_ref.setdefault(ref, case)

    links: dict[str, str] = {}
    for case in cases or []:
        if not _is_appeal_case(case):
            continue
        target = _appealed_order_ref(case)
        linked = by_ref.get(target)
        if linked is None or linked is case:
            continue
        appeal_key = case_chain_key(case)
        order_key = case_chain_key(linked)
        if not appeal_key or appeal_key == order_key:
            continue
        case.linked_case_ref = target
        case.linked_order = linked
        links[appeal_key] = order_key
    return links


def _resolve_chain_aliases(cases: list[GstCase]) -> dict[str, str]:
    """Transitive chain-key aliases (appeal order -> appeal -> order)."""
    aliases: dict[str, str] = {}
    for source, target in link_appeals(cases).items():
        seen = {source}
        while target in aliases and target not in seen:
            seen.add(target)
            target = aliases[target]
        if target != source:
            aliases[source] = target
    return aliases


def case_chain_key(case: GstCase) -> str:
    """Group key for a proceeding chain. Never returns ''.

    Priority (first non-empty wins): the registration-cancellation ARN, the
    portal case id, the application definition id (the stable join key), then
    the reference scoped to the client (a reference is only unique within one
    client), then the notice type + issue date, then the row's own id.
    Appeal rows are folded into their order's chain by :func:`build_chains`,
    not here, so this stays a pure per-row key.
    """
    cnreg = _cnreg_chain_key(case)
    if cnreg:
        return cnreg
    for candidate in (case.case_id, case.app_def_id):
        text = _clean_key(candidate)
        if text:
            return text
    ref = _clean_key(case.ref_id)
    if ref:
        return f"{case.client_key}|{ref}"
    dated = _date_part(case.display_issued)
    if dated and _clean_key(case.notice_type):
        return f"{case.client_key}|{case.notice_type}|{dated}"
    return case.id or f"{case.client_key}|row"


def _closed_by_later_order(case: GstCase, orders: list[GstCase]) -> bool:
    """True when a non-order row is followed by an order in its chain.

    B-134: an order closes the notices/replies that came before it, but it is
    not itself a closed record.  Dates are required — an undated row is left
    alone rather than guessed.
    """
    if case.is_order:
        return False
    notice_date = _parse_date(case.issued_raw or case.issued)
    if notice_date is None:
        return False
    for order in orders:
        order_date = _parse_date(order.issued_raw or order.issued)
        if order_date is not None and order_date >= notice_date:
            return True
    return False


def _chain_closed(cases: list[GstCase]) -> tuple[bool, bool]:
    """(closed by the portal, remanded) for one chain's rows.

    The mere presence of an order is deliberately NOT a chain-wide closure:
    B-134 keeps the order open for the appeal decision and closes only the
    notice rows that precede it (handled per row in :func:`_finish_cases`).
    """
    closed = False
    remanded = False
    for case in cases:
        if case.portal_closed:
            closed = True
        low = (case.raw_status or "").lower()
        if not case.is_order and any(word in low for word in _CLOSED_WORDS):
            closed = True
        for detail in case.details or []:
            bucket = (detail.get("bucket") or "").strip().lower()
            if bucket == "remand":
                remanded = True
            if bucket == "rectification":
                closed = True
            text = " ".join(str(detail.get(key) or "") for key in
                            ("doc_type", "order_type", "order_decision")).lower()
            if "appeal" in text and "order" in text:
                closed = True
            if "remand" in text:
                remanded = True
    return closed, remanded


def _has_appeal_order(cases: list[GstCase]) -> bool:
    """True when the chain carries an appeal *order*.

    A filed appeal that is still pending is not an appeal order (F-133), so
    only order rows and order-typed details count.
    """
    for case in cases:
        if case.is_order and _is_appeal_order(case):
            return True
        for detail in case.details or []:
            text = " ".join(str(detail.get(key) or "") for key in
                            ("doc_type", "order_type", "bucket")).lower()
            if "appeal" in text and "order" in text:
                return True
    return False


def _is_appeal_order(case: GstCase) -> bool:
    """True for the order an appeal produces (not a demand order)."""
    return "appeal" in " ".join((case.notice_type, case.case_type_name)).lower()


def build_chains(cases: list[GstCase]) -> list[dict]:
    """One dict per proceeding chain, biggest/newest chain first.

    A filed appeal is a separate portal case; :func:`_resolve_chain_aliases`
    folds it (and its own order) into the chain of the order it challenges.
    """
    aliases = _resolve_chain_aliases(cases or [])
    buckets: dict[str, list[GstCase]] = {}
    for case in cases or []:
        key = case_chain_key(case)
        buckets.setdefault(aliases.get(key, key), []).append(case)
    chains: list[dict] = []
    for key, rows in buckets.items():
        rows = sorted(rows, key=lambda c: (_sort_date(c.issued), c.id),
                      reverse=True)
        closed, remanded = _chain_closed(rows)
        chains.append({
            "key": key,
            "client_key": rows[0].client_key,
            "client": rows[0].client_name,
            "cases": rows,
            "latest": rows[0],
            "portal_closed": closed,
            "remanded": remanded,
            "has_appeal_order": _has_appeal_order(rows),
            "has_appeal": any(_is_appeal_case(row) for row in rows),
        })
    chains.sort(key=lambda c: (_sort_date(c["latest"].issued),
                               c["client"].lower()), reverse=True)
    return chains


def history_key(case: GstCase) -> str:
    """Stable key used to group related GST rows into one proceeding chain.

    Prefers the registration-cancellation ARN, then the real litigation case
    id, then the ARN (so an appeal chain with the same ARN and no case ids
    stays together), then the notice reference, then the row's own id.
    Legacy rows whose fake ``case_id`` was suppressed fall through to the
    same reference string they were grouped by before, so existing chains do
    not split on upgrade.
    """

    cnreg = _cnreg_chain_key(case)
    if cnreg:
        return cnreg
    return (case.case_id or case.arn or case.ref_id or case.id or "").strip()


def bucket_key(case: GstCase) -> str:
    """Grouping form of :func:`history_key` (case-insensitive; same order)."""

    return history_key(case).lower()


def proceedings_groups(cases: list[GstCase]) -> list[dict]:
    """Group GST cases into proceeding chains, newest chain first.

    Each group carries the most recent row as ``latest`` plus every related
    row (same ``case_id`` / ARN, else reference) newest-first.  This is the
    data behind the expandable "proceedings history" table; grouping is a
    presentation concern and does not change storage. Rows are bucketed by
    the case-insensitive key while ``group["key"]`` keeps the original
    casing for display.
    """

    buckets: dict[str, list[GstCase]] = {}
    for case in cases or []:
        key = bucket_key(case)
        if not key:
            continue
        buckets.setdefault(key, []).append(case)

    groups: list[dict] = []
    for _bucket, rows in buckets.items():
        rows = sorted(rows, key=lambda c: (_sort_date(c.issued), c.id),
                      reverse=True)
        latest = rows[0]
        groups.append({
            "key": history_key(latest),
            "client": latest.client_name,
            "client_key": latest.client_key,
            "gstin": latest.gstin,
            "latest": latest,
            "cases": rows,
            "count": len(rows),
        })

    groups.sort(key=lambda g: (_sort_date(g["latest"].issued),
                               g["client"].lower()), reverse=True)
    return groups


def group_for_case(cases: list[GstCase], case: GstCase) -> dict | None:
    """Return the proceeding group that contains ``case`` (or ``None``)."""

    key = bucket_key(case)
    if not key:
        return None
    for group in proceedings_groups(cases):
        if bucket_key(group["latest"]) == key:
            return group
    return None
