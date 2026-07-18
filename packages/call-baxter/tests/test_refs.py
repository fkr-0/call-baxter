from __future__ import annotations

from call_baxter.refs import make_action_ref, make_event_ref


def test_make_event_ref_uses_evt_prefix() -> None:
    assert make_event_ref(42) == 'evt:42'


def test_make_action_ref_uses_act_prefix() -> None:
    assert make_action_ref(17) == 'act:17'
