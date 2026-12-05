"""core/litigation/model.py — F-26 unified litigation data model.

Module-agnostic records shared by every tax module's litigation adapter and
by the Litigation hub UI. Nothing here imports PyQt or any module-specific
code, so the core stays a pure, testable domain layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field

MODULE_IT = "it"
MODULE_GST = "gst"
MODULE_TDS = "tds"
MODULE_MCA = "mca"
MODULE_ITAT = "itat"
MODULE_GSTAT = "gstat"
MODULE_CESTAT = "cestat"

MODULE_LABELS = {
    MODULE_IT: "Income Tax",
    MODULE_GST: "GST",
    MODULE_TDS: "TDS",
    MODULE_MCA: "MCA",
    MODULE_ITAT: "ITAT",
    MODULE_GSTAT: "GSTAT",
    MODULE_CESTAT: "CESTAT",
}

CASE_TYPES = ("notice", "assessment", "appeal")

EVENT_REPLY = "reply_due"
EVENT_HEARING = "hearing"
EVENT_LIMITATION = "limitation"

EVENT_KIND_LABELS = {
    EVENT_REPLY: "Reply due",
    EVENT_HEARING: "Hearing",
    EVENT_LIMITATION: "Limitation",
}

EVENT_STATE_OPEN = "open"
EVENT_STATE_REPLIED = "replied"
EVENT_STATE_IGNORED = "ignored"
EVENT_STATE_CLOSED = "closed"
EVENT_STATE_SATISFIED = "satisfied"

_HIDDEN_EVENT_STATES = frozenset({
    EVENT_STATE_REPLIED,
    EVENT_STATE_IGNORED,
    EVENT_STATE_CLOSED,
    EVENT_STATE_SATISFIED,
})

# Per-case action history (B-40 WS-2). The store keeps at most 200 entries per
# case so the vault stays small; every entry is {ts, action, label}.
HISTORY_ACTIONS = ("closed", "reopened", "ignored", "unignored", "replied",
                   "unreplied", "linked", "unlinked", "hearing_added",
                   "hearing_removed", "note")

HISTORY_LABELS = {
    "closed": "Case closed",
    "reopened": "Case reopened",
    "ignored": "Case ignored",
    "unignored": "Case un-ignored",
    "replied": "Marked replied",
    "unreplied": "Reply mark removed",
    "linked": "Linked to matter",
    "unlinked": "Matter link removed",
    "hearing_added": "Hearing date added",
    "hearing_removed": "Hearing date removed",
    "note": "Note",
}

FEE_KINDS = ("fee", "billing", "reimbursement")
FEE_KIND_LABELS = {
    "fee": "Fee",
    "billing": "Billing",
    "reimbursement": "Reimbursement",
}

FEE_STATUSES = ("agreed", "billed", "received", "outstanding", "reimbursed")
FEE_STATUS_LABELS = {
    "agreed": "Agreed",
    "billed": "Billed",
    "received": "Received",
    "outstanding": "Outstanding",
    "reimbursed": "Reimbursed",
}


@dataclass(frozen=True)
class UnifiedCase:
    """One case/proceeding, normalized from any module."""

    uid: str
    module: str
    native_id: str
    client_pan: str
    client_name: str
    title: str
    assessment_year: str
    status: str
    urgency: str
    case_type: str
    matter_id: str = ""
    closed: bool = False
    replied: bool = False
    ignored: bool = False
    # B-40 WS-2 — every field below is defaulted so existing construction
    # sites (positional and ``dataclasses.replace``) keep working.
    issued: str = ""            # display "DD-Mon-YYYY" (raw fallback)
    due: str = ""               # reply/payment due, display form
    issued_date: object = None  # datetime.date | None (parsed)
    due_date: object = None
    limitation: str = ""        # nearest limitation, display form
    limitation_date: object = None
    has_limitation: bool = False  # True when a limit is open / due soon / overdue

    @property
    def module_label(self) -> str:
        return MODULE_LABELS.get(self.module, self.module.upper())

    @property
    def is_open(self) -> bool:
        return not self.closed and self.status not in ("Closed",)


@dataclass(frozen=True)
class UnifiedEvent:
    """A dated milestone on a case (reply due / hearing / limitation)."""

    eid: str
    case_uid: str
    module: str
    kind: str
    title: str
    date: object
    state: str
    urgency: str
    native_doc_id: str = ""

    @property
    def kind_label(self) -> str:
        return EVENT_KIND_LABELS.get(self.kind, self.kind)

    @property
    def visible(self) -> bool:
        return self.state not in _HIDDEN_EVENT_STATES


@dataclass(frozen=True)
class CaseAction:
    """One entry of a case's action history (schema-2 litigation store)."""

    ts: str          # "DD-Mon-YYYY HH:MM" — local time, plain display
    action: str      # one of HISTORY_ACTIONS
    label: str = ""  # free text (matter title, note body, hearing date)


@dataclass
class FeeEntry:
    """One fee / billing / reimbursement line on a matter."""

    id: str
    matter_id: str
    kind: str
    label: str
    amount: float
    status: str
    date: str = ""
    note: str = ""


@dataclass
class Matter:
    """A client matter that notices/assessments/appeals can be linked to."""

    id: str
    client_pan: str
    client_name: str
    title: str
    description: str = ""
    created: str = ""
    fees: list = field(default_factory=list)


def case_uid(module: str, native_id: str) -> str:
    """Stable uid for a case across modules."""
    return f"{module}:{native_id}"


def event_uid(case_uid_value: str, kind: str, native_key: str) -> str:
    """Stable uid for an event (so ignore state survives rescans)."""
    return f"{case_uid_value}|{kind}|{native_key}"


def history_label(action: str) -> str:
    """Plain-English label for a stored history action."""
    return HISTORY_LABELS.get(action, (action or "").replace("_", " ").title())


def format_action(entry: dict) -> str:
    """Render one stored history dict as ``"05-Nov-2026 · Case closed"``.

    Only the day is shown — the side pane is narrow and the exact clock time
    adds nothing a CA needs at a glance. ``label`` is appended after an em dash
    when it adds information the generic action label does not carry (a note
    body, a matter title).
    """
    if not isinstance(entry, dict):
        return ""
    text = history_label(entry.get("action", ""))
    stamp = (entry.get("ts") or "").strip().split(" ")[0]
    label = (entry.get("label") or "").strip()
    body = text
    if label and label.lower() != text.lower():
        body = f"{text} \u2014 {label}"
    return f"{stamp} \u00b7 {body}" if stamp else body


def matter_totals(fees) -> dict:
    """Aggregate fee entries into per-kind and per-status totals."""
    totals = {
        "fee": 0.0, "billing": 0.0, "reimbursement": 0.0,
        "agreed": 0.0, "billed": 0.0, "received": 0.0,
        "outstanding": 0.0, "reimbursed": 0.0,
    }
    for entry in fees:
        try:
            amount = float(entry.amount)
        except (TypeError, ValueError):
            continue
        if entry.kind in totals:
            totals[entry.kind] += amount
        if entry.status in totals:
            totals[entry.status] += amount
    return totals
