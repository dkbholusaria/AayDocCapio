"""F-133 — bulk close / reopen / mark-replied selection logic (synthetic data).

`ui/gst_bulk_actions.py` is pure: it holds no Qt and no vault. These tests pin
the behaviour the GST Proceedings table relies on, without importing `GstCase`
(a stand-in keeps the tests independent of the model's shape):

* a checkbox means the whole proceeding chain, not one row;
* an action only reaches rows where it would change something;
* button state, toolbar label and executed targets all come from the same
  module, so they cannot disagree.

Placeholder data only: `Sample Client`, `AA0000000001`, `GSTLOGIN01`.
"""

import os
import sys
from dataclasses import dataclass

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ui.gst_bulk_actions import (
    ACTION_CLOSE,
    ACTION_REOPEN,
    ACTION_REPLIED,
    action_enabled,
    action_targets,
    available_actions,
    chain_key,
    chain_members,
    chains,
    expand_selection,
    is_eligible,
    selection_label,
    summary_text,
)


@dataclass
class Row:
    """Stand-in for a GST case row; only the fields the helper reads."""

    id: str
    chain_key: str = ""
    case_open: bool = True
    responded: bool = False
    is_order: bool = False


# One proceeding: an open notice, a closed (already replied) notice and an
# open order — the order stays open per B-134.
CHAIN_1 = "AA0000000001"
NOTICE_OPEN = Row(f"{CHAIN_1}:1", CHAIN_1)
NOTICE_CLOSED = Row(f"{CHAIN_1}:2", CHAIN_1, case_open=False, responded=True)
ORDER_OPEN = Row(f"{CHAIN_1}:3", CHAIN_1, is_order=True)

# A second proceeding: a single closed order.
CHAIN_2 = "AA0000000002"
ORDER_CLOSED = Row(f"{CHAIN_2}:1", CHAIN_2, case_open=False, is_order=True)

# A third: an open notice that has already been replied to.
CHAIN_3 = "AA0000000003"
NOTICE_REPLIED = Row(f"{CHAIN_3}:1", CHAIN_3, responded=True)

# A row the model never chained (no usable key) — its own proceeding.
LONE = Row("GSTLOGIN01")

ALL_ROWS = [
    NOTICE_OPEN, NOTICE_CLOSED, ORDER_OPEN,
    ORDER_CLOSED, NOTICE_REPLIED, LONE,
]


# --------------------------------------------------------------------------
# chain_key / chain_members / chains
# --------------------------------------------------------------------------

def test_chain_key_prefers_chain_key_and_falls_back_to_id():
    assert chain_key(NOTICE_OPEN) == CHAIN_1
    assert chain_key(LONE) == "GSTLOGIN01"


def test_unchained_row_is_its_own_member():
    assert chain_members(ALL_ROWS, LONE) == [LONE]


def test_chain_members_returns_every_row_in_input_order():
    assert chain_members(ALL_ROWS, NOTICE_CLOSED) == [
        NOTICE_OPEN, NOTICE_CLOSED, ORDER_OPEN,
    ]


def test_chain_members_of_a_row_outside_the_list_is_still_that_row():
    stranger = Row("AA0000000009:9", "AA0000000009")
    assert chain_members(ALL_ROWS, stranger) == [stranger]


def test_chains_groups_rows_and_empty_input_is_empty_dict():
    assert chains([]) == {}
    assert chains(None) == {}

    grouped = chains(ALL_ROWS)
    assert list(grouped) == [CHAIN_1, CHAIN_2, CHAIN_3, "GSTLOGIN01"]
    assert grouped[CHAIN_1] == [NOTICE_OPEN, NOTICE_CLOSED, ORDER_OPEN]
    assert grouped[CHAIN_2] == [ORDER_CLOSED]
    assert grouped[CHAIN_3] == [NOTICE_REPLIED]
    assert grouped["GSTLOGIN01"] == [LONE]


# --------------------------------------------------------------------------
# expand_selection
# --------------------------------------------------------------------------

def test_selecting_one_row_expands_to_its_whole_chain():
    covered = expand_selection(ALL_ROWS, {NOTICE_OPEN.id})
    assert covered == {NOTICE_OPEN.id, NOTICE_CLOSED.id, ORDER_OPEN.id}
    assert ORDER_CLOSED.id not in covered


def test_selecting_a_chainless_row_covers_only_itself():
    assert expand_selection(ALL_ROWS, {LONE.id}) == {LONE.id}


def test_unknown_ids_are_ignored():
    covered = expand_selection(ALL_ROWS, {NOTICE_CLOSED.id, "does-not-exist"})
    assert covered == {NOTICE_OPEN.id, NOTICE_CLOSED.id, ORDER_OPEN.id}


def test_two_rows_of_one_chain_count_once():
    covered = expand_selection(ALL_ROWS, {NOTICE_OPEN.id, ORDER_OPEN.id})
    assert covered == {NOTICE_OPEN.id, NOTICE_CLOSED.id, ORDER_OPEN.id}
    assert len(covered) == 3


def test_empty_selection_expands_to_nothing():
    assert expand_selection(ALL_ROWS, set()) == set()
    assert expand_selection(ALL_ROWS, None) == set()


# --------------------------------------------------------------------------
# is_eligible
# --------------------------------------------------------------------------

@pytest.mark.parametrize("row, expected", [
    (NOTICE_OPEN, True),
    (NOTICE_CLOSED, False),
    (ORDER_OPEN, True),
])
def test_close_only_applies_to_open_rows(row, expected):
    assert is_eligible(row, ACTION_CLOSE) is expected


@pytest.mark.parametrize("row, expected", [
    (NOTICE_OPEN, False),
    (NOTICE_CLOSED, True),
    (ORDER_CLOSED, True),
])
def test_reopen_only_applies_to_closed_rows(row, expected):
    assert is_eligible(row, ACTION_REOPEN) is expected


@pytest.mark.parametrize("row, expected", [
    (NOTICE_OPEN, True),
    (NOTICE_CLOSED, False),     # closed and already replied
    (ORDER_OPEN, False),        # an order is not a notice to reply to
    (ORDER_CLOSED, False),
    (NOTICE_REPLIED, False),    # already replied
    (LONE, True),
])
def test_replied_only_applies_to_open_unreplied_notices(row, expected):
    assert is_eligible(row, ACTION_REPLIED) is expected


def test_unknown_action_is_never_eligible():
    for row in ALL_ROWS:
        assert is_eligible(row, "archive") is False


# --------------------------------------------------------------------------
# action_targets
# --------------------------------------------------------------------------

def test_close_reaches_every_open_row_of_a_chain_but_not_the_closed_one():
    targets = action_targets(ALL_ROWS, {NOTICE_CLOSED.id}, ACTION_CLOSE)
    assert sorted(targets) == sorted([NOTICE_OPEN.id, ORDER_OPEN.id])


def test_reopen_reaches_only_the_closed_rows_of_a_chain():
    targets = action_targets(ALL_ROWS, {NOTICE_OPEN.id}, ACTION_REOPEN)
    assert targets == [NOTICE_CLOSED.id]


def test_replied_skips_orders_and_already_replied_rows():
    whole_chain = {NOTICE_OPEN.id, NOTICE_CLOSED.id, ORDER_OPEN.id}
    assert action_targets(ALL_ROWS, whole_chain, ACTION_REPLIED) == [
        NOTICE_OPEN.id,
    ]


def test_targets_span_several_chains_in_one_call():
    targets = action_targets(
        ALL_ROWS, {NOTICE_CLOSED.id, ORDER_CLOSED.id}, ACTION_REOPEN,
    )
    assert sorted(targets) == sorted([NOTICE_CLOSED.id, ORDER_CLOSED.id])


def test_targets_are_empty_when_nothing_is_eligible():
    assert action_targets(ALL_ROWS, {NOTICE_REPLIED.id}, ACTION_REPLIED) == []
    assert action_targets(ALL_ROWS, {ORDER_CLOSED.id}, ACTION_CLOSE) == []
    assert action_targets(ALL_ROWS, set(), ACTION_CLOSE) == []


def test_unknown_action_targets_nothing():
    assert action_targets(ALL_ROWS, {NOTICE_OPEN.id}, "archive") == []


def test_targets_ignore_unknown_selected_ids():
    assert action_targets(ALL_ROWS, {"does-not-exist"}, ACTION_CLOSE) == []


# --------------------------------------------------------------------------
# action_enabled / available_actions
# --------------------------------------------------------------------------

def test_empty_selection_enables_nothing():
    assert action_enabled(ALL_ROWS, set(), ACTION_CLOSE) is False
    assert available_actions(ALL_ROWS, set()) == []


def test_mixed_selection_offers_every_action_that_applies():
    selected = {NOTICE_OPEN.id, ORDER_CLOSED.id}
    # close: the open notice; reopen: the closed order; replied: the notice.
    assert available_actions(ALL_ROWS, selected) == [
        ACTION_CLOSE, ACTION_REOPEN, ACTION_REPLIED,
    ]


def test_closed_order_only_offers_reopen():
    assert available_actions(ALL_ROWS, {ORDER_CLOSED.id}) == [ACTION_REOPEN]


def test_enabled_tracks_the_targets_that_would_run():
    selected = {NOTICE_CLOSED.id}
    for action in (ACTION_CLOSE, ACTION_REOPEN, ACTION_REPLIED):
        assert action_enabled(ALL_ROWS, selected, action) is bool(
            action_targets(ALL_ROWS, selected, action)
        )


# --------------------------------------------------------------------------
# selection_label
# --------------------------------------------------------------------------

def test_no_selection_label():
    assert selection_label(ALL_ROWS, set()) == "No cases selected"


def test_one_chain_one_record_label():
    assert selection_label(ALL_ROWS, {LONE.id}) == \
        "1 chain · 1 record selected"


def test_one_chain_several_records_label():
    assert selection_label(ALL_ROWS, {NOTICE_OPEN.id}) == \
        "1 chain · 3 records selected"


def test_several_chains_label():
    assert selection_label(ALL_ROWS, {ORDER_OPEN.id, ORDER_CLOSED.id}) == \
        "2 chains · 4 records selected"


# --------------------------------------------------------------------------
# summary_text
# --------------------------------------------------------------------------

@pytest.mark.parametrize("action, done, expected", [
    (ACTION_CLOSE, 1, "1 case closed"),
    (ACTION_CLOSE, 3, "3 cases closed"),
    (ACTION_REOPEN, 1, "1 case reopened"),
    (ACTION_REOPEN, 2, "2 cases reopened"),
    (ACTION_REPLIED, 1, "1 case marked replied"),
    (ACTION_REPLIED, 4, "4 cases marked replied"),
])
def test_summary_text_counts_and_wording(action, done, expected):
    assert summary_text(action, done) == expected


@pytest.mark.parametrize("action", [ACTION_CLOSE, ACTION_REOPEN, ACTION_REPLIED])
def test_summary_text_zero_claims_no_count(action):
    text = summary_text(action, 0)
    assert text.startswith("No ")
    assert "0" not in text


def test_summary_text_zero_reads_as_english():
    assert summary_text(ACTION_CLOSE, 0) == "No cases to close"
    assert summary_text(ACTION_REPLIED, 0) == "No cases to mark replied"
