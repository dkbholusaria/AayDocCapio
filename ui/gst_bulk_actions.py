"""ui/gst_bulk_actions.py — bulk close / reopen / replied for GST cases.

Pure selection logic for the GST Proceedings cases table, kept free of Qt and
of the vault so it can be tested directly:

* a checkbox on a case row stands for its **whole proceeding chain** — acting
  on a chain's notice must not leave its order behind;
* an action only offers to change rows where the change is meaningful (close
  an open case, reopen a closed one, mark an unreplied notice as replied);
* the table, the toolbar and the tests all read their eligibility from here,
  so the button state and the rows acted on can never disagree.
"""

from __future__ import annotations

ACTION_CLOSE = "close"
ACTION_REOPEN = "reopen"
ACTION_REPLIED = "replied"

ACTIONS = (ACTION_CLOSE, ACTION_REOPEN, ACTION_REPLIED)

ACTION_LABELS = {
    ACTION_CLOSE: "Close selected",
    ACTION_REOPEN: "Reopen selected",
    ACTION_REPLIED: "Mark replied",
}

ACTION_DONE = {
    ACTION_CLOSE: "closed",
    ACTION_REOPEN: "reopened",
    ACTION_REPLIED: "marked replied",
}

# Infinitive form, for the "nothing to do" message.
ACTION_VERB = {
    ACTION_CLOSE: "close",
    ACTION_REOPEN: "reopen",
    ACTION_REPLIED: "mark replied",
}


def chain_key(case) -> str:
    """Group key of a row's proceeding chain (never empty)."""
    return (getattr(case, "chain_key", "") or getattr(case, "id", "") or "").strip()


def chain_members(cases, case) -> list:
    """Every row in ``case``'s chain, itself included when it has no chain."""
    key = chain_key(case)
    if not key:
        return [case]
    members = [row for row in cases or [] if chain_key(row) == key]
    return members or [case]


def chains(cases) -> dict:
    """``{chain key: [rows]}`` in the order the rows were given."""
    buckets: dict = {}
    for case in cases or []:
        buckets.setdefault(chain_key(case), []).append(case)
    for key, rows in list(buckets.items()):
        if not key:
            buckets.pop(key, None)
    return buckets


def expand_selection(cases, selected_ids) -> set:
    """Row ids covered by the selected rows, expanded to whole chains."""
    wanted = set(selected_ids or ())
    if not wanted:
        return set()
    by_id = {}
    for case in cases or []:
        by_id[getattr(case, "id", "")] = case
    out: set = set()
    seen_chains: set = set()
    for case_id in wanted:
        case = by_id.get(case_id)
        if case is None:
            continue
        key = chain_key(case)
        if key in seen_chains:
            continue
        seen_chains.add(key)
        for member in chain_members(cases, case):
            out.add(getattr(member, "id", ""))
    return out


def is_eligible(case, action: str) -> bool:
    """Whether ``action`` would change anything for this row."""
    open_now = bool(getattr(case, "case_open", True))
    if action == ACTION_CLOSE:
        return open_now
    if action == ACTION_REOPEN:
        return not open_now
    if action == ACTION_REPLIED:
        return bool(open_now) and not bool(getattr(case, "responded", False)) \
            and not bool(getattr(case, "is_order", False))
    return False


def action_targets(cases, selected_ids, action: str) -> list:
    """Row ids to act on, chain-expanded and filtered by eligibility."""
    if action not in ACTIONS:
        return []
    covered = expand_selection(cases, selected_ids)
    by_id = {getattr(case, "id", ""): case for case in cases or []}
    return [case_id for case_id in covered
            if case_id in by_id and is_eligible(by_id[case_id], action)]


def action_enabled(cases, selected_ids, action: str) -> bool:
    """True when the toolbar button for ``action`` should be clickable."""
    return bool(action_targets(cases, selected_ids, action))


def available_actions(cases, selected_ids) -> list:
    """Actions worth showing for the current selection, in toolbar order."""
    return [action for action in ACTIONS
            if action_enabled(cases, selected_ids, action)]


def selection_label(cases, selected_ids) -> str:
    """Short text for the toolbar, e.g. ``3 chains · 7 records selected``."""
    covered = expand_selection(cases, selected_ids)
    if not covered:
        return "No cases selected"
    by_id = {getattr(case, "id", ""): case for case in cases or []}
    keys = {chain_key(by_id[case_id]) for case_id in covered if case_id in by_id}
    rows = len(covered)
    chain_word = "chain" if len(keys) == 1 else "chains"
    row_word = "record" if rows == 1 else "records"
    return f"{len(keys)} {chain_word} · {rows} {row_word} selected"


def summary_text(action: str, done: int) -> str:
    """Outcome text after a bulk action ran (for the toast)."""
    word = "case" if done == 1 else "cases"
    if done:
        return f"{done} {word} {ACTION_DONE.get(action, action)}"
    return f"No {word} to {ACTION_VERB.get(action, action)}"


__all__ = [
    "ACTION_CLOSE",
    "ACTION_REOPEN",
    "ACTION_REPLIED",
    "ACTIONS",
    "ACTION_LABELS",
    "ACTION_DONE",
    "ACTION_VERB",
    "chain_key",
    "chain_members",
    "chains",
    "expand_selection",
    "is_eligible",
    "action_targets",
    "action_enabled",
    "available_actions",
    "selection_label",
    "summary_text",
]
