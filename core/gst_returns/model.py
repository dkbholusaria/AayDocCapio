"""Pure records, periods and deterministic ids for GST returns and ledgers."""

from __future__ import annotations

import calendar
import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable

_FY_RE = re.compile(r"^(\d{4})-(\d{2})$")
_PERIOD_RE = re.compile(r"^(\d{2})(\d{4})$")

EARLIEST_LEDGER_DATE = date(2017, 7, 1)
MAX_LEDGER_MONTHS = 12

#: Stored status values. The UI maps these to one message and one action.
STATUS_OK = "ok"
STATUS_NO_RECORDS = "no_records"
STATUS_NOT_APPLICABLE = "not_applicable"
STATUS_NOT_FILED = "not_filed"
STATUS_PENDING = "pending"
STATUS_TIMEOUT = "timeout"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"

ALL_STATUSES = (
    STATUS_OK,
    STATUS_NO_RECORDS,
    STATUS_NOT_APPLICABLE,
    STATUS_NOT_FILED,
    STATUS_PENDING,
    STATUS_TIMEOUT,
    STATUS_PARTIAL,
    STATUS_FAILED,
)


def _fy_key(for_date: date) -> str:
    start = for_date.year if for_date.month >= 4 else for_date.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def _fy_start(for_date: date) -> date:
    year = for_date.year if for_date.month >= 4 else for_date.year - 1
    return date(year, 4, 1)


def _fy_end(for_date: date) -> date:
    year = for_date.year if for_date.month >= 4 else for_date.year - 1
    return date(year + 1, 3, 31)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


@dataclass(frozen=True)
class FiscalYear:
    """A GST financial year, 1 April to 31 March."""

    key: str
    start: date
    end: date

    @classmethod
    def parse(cls, key: str) -> "FiscalYear":
        match = _FY_RE.match((key or "").strip())
        if not match:
            raise ValueError(f"invalid financial year: {key!r}")
        start_year = int(match.group(1))
        end_part = int(match.group(2))
        if end_part != (start_year + 1) % 100:
            raise ValueError(f"financial year does not end in the right year: {key!r}")
        return cls(key=f"{start_year}-{end_part:02d}",
                   start=date(start_year, 4, 1),
                   end=date(start_year + 1, 3, 31))

    @classmethod
    def of(cls, for_date: date) -> "FiscalYear":
        return cls.parse(_fy_key(for_date))

    @property
    def annual_period(self) -> str:
        """The annual return period, for example ``032025`` for FY 2024-25."""
        return f"03{self.end.year}"

    def periods(self, kind: str = "month") -> list["Period"]:
        return iter_periods([self.key], kind=kind)


@dataclass(frozen=True)
class Period:
    """A GST return period.

    ``key`` is the portal's ``MMYYYY`` form. ``kind`` decides the span:
    a month, a quarter ending in that month, or an annual period (``03YYYY``).
    """

    key: str
    kind: str
    start: date
    end: date
    fy_key: str

    @classmethod
    def parse(cls, key: str, kind: str = "month") -> "Period":
        raw = (key or "").strip()
        match = _PERIOD_RE.match(raw)
        if not match:
            raise ValueError(f"invalid period: {key!r}")
        month = int(match.group(1))
        year = int(match.group(2))
        if not 1 <= month <= 12:
            raise ValueError(f"invalid month in period: {key!r}")
        if kind not in {"month", "quarter", "year"}:
            raise ValueError(f"invalid period kind: {kind!r}")

        if kind == "month":
            start, end = date(year, month, 1), _month_end(year, month)
        elif kind == "quarter":
            if month not in {3, 6, 9, 12}:
                raise ValueError(f"quarter period must end in Mar/Jun/Sep/Dec: {key!r}")
            start_month = month - 2
            start = date(year, start_month, 1)
            end = _month_end(year, month)
        else:
            if month != 3:
                raise ValueError(f"annual period must be 03YYYY: {key!r}")
            start, end = date(year - 1, 4, 1), date(year, 3, 31)

        return cls(key=raw, kind=kind, start=start, end=end,
                   fy_key=_fy_key(start))

    @classmethod
    def at(cls, for_date: date, kind: str = "month") -> "Period":
        if kind == "year":
            annual = FiscalYear.of(for_date).annual_period
            return cls.parse(annual, kind="year")
        if kind == "quarter":
            month = ((for_date.month - 1) // 3 + 1) * 3
            year = for_date.year
            return cls.parse(f"{month:02d}{year:04d}", kind="quarter")
        return cls.parse(f"{for_date.month:02d}{for_date.year:04d}", kind="month")

    @property
    def label(self) -> str:
        if self.kind == "year":
            return f"FY {self.fy_key}"
        if self.kind == "quarter":
            quarter = ((self.end.month - 4) % 12) // 3 + 1
            return f"Q{quarter} {self.fy_key}"
        return self.start.strftime("%b-%Y")

    @property
    def is_annual(self) -> bool:
        return self.kind == "year"


def iter_periods(fy_keys: Iterable[str], kind: str = "month") -> list[Period]:
    """Expand financial years into ordered, de-duplicated periods."""
    seen: set[str] = set()
    out: list[Period] = []
    for fy_key in fy_keys:
        fy = FiscalYear.parse(fy_key)
        if kind == "year":
            keys = [fy.annual_period]
        elif kind == "quarter":
            keys = [f"06{fy.start.year}", f"09{fy.start.year}",
                    f"12{fy.start.year}", f"03{fy.end.year}"]
        else:
            keys = [f"{month:02d}{year:04d}"
                    for year in (fy.start.year, fy.end.year)
                    for month in range(1, 13)
                    if (year == fy.start.year and month >= 4)
                    or (year == fy.end.year and month <= 3)]
        for key in keys:
            period = Period.parse(key, kind=kind)
            if period.key not in seen:
                seen.add(period.key)
                out.append(period)
    return out


def ledger_windows(start: date, end: date,
                   *, today: date | None = None) -> list[tuple[date, date]]:
    """Split a ledger date range into portal-safe windows.

    The portal caps a ledger request at 12 months. Windows are aligned to the
    financial year, the start is never earlier than 01-07-2017 and the end is
    never later than today.
    """
    today = today or date.today()
    if start < EARLIEST_LEDGER_DATE:
        start = EARLIEST_LEDGER_DATE
    if end > today:
        end = today
    if start > end:
        return []

    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        window_end = min(end, _fy_end(cursor), cursor + timedelta(days=366))
        # A financial-year window is at most 12 months; the +366 day guard
        # only protects a date range that starts outside a normal FY boundary.
        if (window_end - cursor).days > 366:
            window_end = cursor + timedelta(days=365)
        windows.append((cursor, window_end))
        cursor = window_end + timedelta(days=1)
    return windows


def money(value) -> str:
    """Normalise a portal amount to a two-decimal string; blank is 0.00."""
    if value is None or value == "":
        return "0.00"
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return "0.00"
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _digest(*parts) -> str:
    raw = "|".join("" if part is None else str(part) for part in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def report_uid(client_key: str, gstin: str, report_code: str,
               period_key: str) -> str:
    return "gstret:" + _digest(client_key, gstin, report_code, period_key)


def file_id(uid: str, part: str, ext: str) -> str:
    return f"{uid}:{part or 'main'}:{(ext or '').lstrip('.')}"


def txn_uid(gstin: str, ledger_code: str, txn_date, ref_no: str,
            seq: int | str) -> str:
    return "gstled:" + _digest(gstin, ledger_code, txn_date, ref_no, seq)


@dataclass
class SourceFile:
    rel_path: str
    format: str
    part: str = "main"
    bytes: int = 0
    sha256: str = ""
    downloaded_at: str = ""
    content_type: str = ""
    origin: str = "portal"          # portal | built
    zip_member: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SourceFile":
        return cls(**{k: v for k, v in (data or {}).items()
                      if k in cls.__dataclass_fields__})


@dataclass
class Provenance:
    host: str = ""
    endpoint_path: str = ""
    params: dict = field(default_factory=dict)
    http_status: int = 0
    generation_requested_at: str = ""
    generation_ready_at: str = ""
    parser_version: str = "1"
    schema_version: int = 1

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Provenance":
        return cls(**{k: v for k, v in (data or {}).items()
                      if k in cls.__dataclass_fields__})


@dataclass
class ReturnRecord:
    report_uid: str
    client_key: str
    gstin: str
    fy_key: str
    period_key: str
    report_code: str
    status: str = STATUS_OK
    portal_status: str = ""
    arn: str = ""
    filed_on: str = ""
    due_on: str = ""
    is_amended: bool = False
    revision: int = 1
    fetched_at: str = ""
    source_host: str = ""
    files: list[SourceFile] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    reconciliation: dict = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""
    retry_count: int = 0
    run_id: str = ""
    provenance: Provenance = field(default_factory=Provenance)
    schema: int = 1

    def to_dict(self) -> dict:
        data = asdict(self)
        data["files"] = [f.to_dict() if isinstance(f, SourceFile) else f
                         for f in self.files]
        data["provenance"] = (self.provenance.to_dict()
                              if isinstance(self.provenance, Provenance)
                              else self.provenance)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "ReturnRecord":
        payload = dict(data or {})
        payload["files"] = [SourceFile.from_dict(f)
                            for f in payload.get("files", [])]
        payload["provenance"] = Provenance.from_dict(
            payload.get("provenance", {}))
        return cls(**{k: v for k, v in payload.items()
                      if k in cls.__dataclass_fields__})


@dataclass
class LedgerWindow:
    ledger_code: str
    gstin: str
    start: str                      # YYYY-MM-DD
    end: str                        # YYYY-MM-DD
    chunk_index: int = 1
    total_chunks: int = 1
    run_id: str = ""
    status: str = STATUS_OK
    error_code: str = ""
    error_message: str = ""
    fetched_at: str = ""
    files: list[SourceFile] = field(default_factory=list)
    schema: int = 1

    @property
    def uid(self) -> str:
        return _digest(self.gstin, self.ledger_code, self.start, self.end)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["files"] = [f.to_dict() if isinstance(f, SourceFile) else f
                         for f in self.files]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "LedgerWindow":
        payload = dict(data or {})
        payload["files"] = [SourceFile.from_dict(f)
                            for f in payload.get("files", [])]
        return cls(**{k: v for k, v in payload.items()
                      if k in cls.__dataclass_fields__})


@dataclass
class ReportTable:
    """One preview/Excel table extracted from a portal report."""

    name: str
    headers: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"name": self.name, "headers": list(self.headers),
                "rows": [dict(row) for row in self.rows]}


@dataclass
class LedgerTxn:
    txn_uid: str
    ledger_code: str
    gstin: str
    txn_date: str = ""
    description: str = ""
    ref_no: str = ""
    period: str = ""
    tr_type: str = ""
    heads: dict = field(default_factory=dict)
    balance: dict = field(default_factory=dict)
    total: str = "0.00"
    running_balance: str = "0.00"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class LedgerBalance:
    ledger_code: str
    as_of: str
    opening: dict = field(default_factory=dict)
    total_debit: dict = field(default_factory=dict)
    total_credit: dict = field(default_factory=dict)
    closing: dict = field(default_factory=dict)
    reported: bool = True

    def to_dict(self) -> dict:
        return asdict(self)
