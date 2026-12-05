"""core/litigation/adapters — F-26 module adapter registry."""

from __future__ import annotations

from core.litigation.adapters.income_tax import IncomeTaxAdapter
from core.litigation.adapters.gst import GstAdapter
from core.litigation.adapters.itat import ITATAdapter
from core.litigation.adapters.gstat import GSTATAdapter
from core.litigation.adapters.cestat import CESTATAdapter

ADAPTERS = [
    IncomeTaxAdapter(),
    GstAdapter(),
    ITATAdapter(),
    GSTATAdapter(),
    CESTATAdapter(),
]

_BY_KEY = {adapter.key: adapter for adapter in ADAPTERS}


def adapter_for(module: str):
    return _BY_KEY.get(module)


def collect_all(root, assessees, store, today=None):
    """Run every adapter and return ``(cases, events)`` across all modules."""
    all_cases = []
    for adapter in ADAPTERS:
        all_cases.extend(adapter.collect_cases(root, assessees, store, today))

    all_events = []
    for adapter in ADAPTERS:
        all_events.extend(adapter.collect_events(all_cases, store, today))

    from dataclasses import replace
    doc_overrides = store.doc_overrides()
    overridden = []
    for event in all_events:
        # B-40 WS-2: doc overrides are module-agnostic — the hub writes
        # ``"<module>:<native doc id>"`` — so an event uid lookup falls back
        # to that prefixed key. The Income Tax path wrote ``it:<doc id>``,
        # which the fallback now resolves identically.
        ov = doc_overrides.get(event.eid)
        if not ov and event.native_doc_id:
            ov = doc_overrides.get(f"{event.module}:{event.native_doc_id}")
        if ov and ov.get("ignored") and event.state != "closed":
            event = replace(event, state="ignored")
        overridden.append(event)
    overridden.sort(key=lambda e: (e.date, e.case_uid, e.kind))
    return all_cases, overridden


__all__ = ["ADAPTERS", "adapter_for", "collect_all"]
