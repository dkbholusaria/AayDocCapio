"""
backup/retention.py
===================
Retention, size-cap and full-backup-interval planning for F-19 / #19.

Everything here is a pure decision: given the catalog and the user's settings,
which chains would be deleted, how much that frees, and whether the next backup
should be a fresh full instead of an incremental. Nothing is deleted in this
module — the engine applies the plan only after the replacement archive exists
and has been verified.

The two rules that must never be broken:

* the newest chain (its full plus every incremental) is always kept;
* a chain is deleted as a whole, never a single snapshot out of the middle.

Stdlib only, no Qt, no app imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .catalog import Catalog, Chain


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PurgePlan:
    """What a purge would remove, and why it stopped."""

    delete_chain_ids: list[str] = field(default_factory=list)
    delete_snapshot_ids: list[str] = field(default_factory=list)
    kept_chain_ids: list[str] = field(default_factory=list)
    freed_bytes: int = 0
    total_bytes: int = 0
    remaining_bytes: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.delete_chain_ids

    def summary(self) -> str:
        if self.is_empty:
            return "Nothing to purge."
        return (
            f"{len(self.delete_chain_ids)} backup set(s), "
            f"{len(self.delete_snapshot_ids)} file(s), "
            f"freeing {format_size(self.freed_bytes)}"
        )


def format_size(num_bytes: int) -> str:
    """Human-readable size in MB/GB, matching the settings dialog wording."""
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def plan_purge(
    catalog: Catalog,
    max_bytes: int | None = None,
    keep_chains: int | None = None,
    max_age_days: int | None = None,
    now: datetime | None = None,
) -> PurgePlan:
    """Decide which chains to remove to honour age, count and size limits.

    Order matters: age first (a chain too old is gone regardless of how few
    there are), then the count limit, then the size cap. The newest chain is
    exempt from all three; if it alone exceeds `max_bytes`, a warning is
    returned instead of deleting it.
    """
    now = now or _utcnow()
    chains = catalog.chains()
    plan = PurgePlan(total_bytes=catalog.total_bytes())
    if not chains:
        plan.remaining_bytes = 0
        return plan

    newest_id = chains[-1].chain_id
    doomed: dict[str, Chain] = {}

    # 1. Age limit.
    if max_age_days is not None and max_age_days > 0:
        threshold = now - timedelta(days=max_age_days)
        for chain in chains:
            if chain.chain_id != newest_id and chain.newest_at < threshold:
                doomed[chain.chain_id] = chain

    # 2. Count limit: keep the newest `keep_chains` chains, oldest go first.
    if keep_chains is not None and keep_chains >= 1:
        survivors = [c for c in chains if c.chain_id not in doomed]
        for chain in survivors[: max(0, len(survivors) - keep_chains)]:
            if chain.chain_id != newest_id:
                doomed[chain.chain_id] = chain

    # 3. Size cap: drop more of the oldest survivors until the repository fits.
    if max_bytes is not None and max_bytes >= 0:
        remaining = sum(c.size_bytes for c in chains if c.chain_id not in doomed)
        for chain in chains:  # oldest first
            if remaining <= max_bytes:
                break
            if chain.chain_id == newest_id or chain.chain_id in doomed:
                continue
            doomed[chain.chain_id] = chain
            remaining -= chain.size_bytes

    ordered = [c for c in chains if c.chain_id in doomed]
    for chain in ordered:
        plan.delete_chain_ids.append(chain.chain_id)
        plan.delete_snapshot_ids.extend(chain.snapshot_ids)
        plan.freed_bytes += chain.size_bytes
    plan.kept_chain_ids = [c.chain_id for c in chains if c.chain_id not in doomed]
    plan.remaining_bytes = max(0, plan.total_bytes - plan.freed_bytes)

    if max_bytes is not None and plan.remaining_bytes > max_bytes:
        newest_chain = chains[-1]
        plan.warnings.append(
            "The newest backup set alone is larger than the maximum size "
            f"({format_size(plan.remaining_bytes)} > {format_size(max_bytes)}). "
            "It was kept; raise the limit or exclude downloaded documents."
        )
    if not plan.delete_chain_ids and max_bytes is None and keep_chains is None and max_age_days is None:
        plan.warnings.append("No retention policy is configured; nothing was purged.")
    return plan


def needs_full(
    catalog: Catalog,
    full_every_n: int | None = None,
    full_every_days: int | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Should the next snapshot be a new full backup? Returns `(needed, reason)`."""
    now = now or _utcnow()
    chain = catalog.newest_chain()
    if chain is None:
        return True, "no snapshots yet"
    if full_every_n is not None and full_every_n > 0:
        if len(chain.incrementals) >= full_every_n:
            return True, f"{len(chain.incrementals)} incrementals since the last full"
    if full_every_days is not None and full_every_days > 0:
        age = now - chain.created_at
        if age >= timedelta(days=full_every_days):
            return True, f"last full is {age.days} days old"
    return False, ""


def estimate_chain_growth(catalog: Catalog) -> float:
    """Average incremental size in the newest chain, used for space warnings."""
    chain = catalog.newest_chain()
    if chain is None or not chain.incrementals:
        return 0.0
    return sum(s.size_bytes for s in chain.incrementals) / len(chain.incrementals)


def free_space_warning(required_bytes: int, free_bytes: int) -> str:
    """Empty string when the destination has room, else a user-facing message."""
    if free_bytes >= required_bytes:
        return ""
    return (
        f"Not enough free space on the backup drive: "
        f"{format_size(required_bytes)} needed, {format_size(max(0, free_bytes))} available."
    )
