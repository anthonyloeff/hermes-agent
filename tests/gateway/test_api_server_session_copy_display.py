"""Privacy-projected session copies keep only what a display shows (Anthony-local).

Codex review of anthony/v0.23.6: the conversation projection copied compaction carriers (the
handoff summary of earlier, compressed turns) and model-facing hidden rows as ordinary text.
"""

from gateway.platforms.api_server_session_copy import project_conversation
from session_rules.turns import SUMMARY_PREFIX, _SUMMARY_END_MARKER


def test_a_pure_compaction_handoff_is_never_copied():
    rows = [
        {"role": "user", "content": f"{SUMMARY_PREFIX}\nINTERNE_SAMENVATTING met toolresultaten\n{_SUMMARY_END_MARKER}"},
        {"role": "user", "content": "Wat staat er morgen op de agenda?"},
        {"role": "assistant", "content": "Twee afspraken."},
    ]
    copied = project_conversation(rows)
    assert "INTERNE_SAMENVATTING" not in repr(copied)
    assert [m["role"] for m in copied] == ["user", "assistant"]
    assert copied[0]["content"] == "Wat staat er morgen op de agenda?"


def test_a_carrier_keeps_only_the_live_ask_it_carries():
    rows = [{"role": "user", "content": f"{SUMMARY_PREFIX}\nINTERNE_SAMENVATTING\n{_SUMMARY_END_MARKER}\nEn wat daarna?"}]
    copied = project_conversation(rows)
    assert "INTERNE_SAMENVATTING" not in repr(copied)
    assert copied and "En wat daarna?" in copied[0]["content"]


def test_hidden_and_other_display_kinds_stay_out():
    rows = [
        {"role": "user", "content": "Zichtbare vraag"},
        {"role": "assistant", "content": "VERBORGEN_STEIGER", "display_kind": "hidden"},
        {"role": "user", "content": "MISLUKTE_BEURT", "display_kind": "failed_turn"},
        {"role": "assistant", "content": "Zichtbaar antwoord"},
    ]
    copied = project_conversation(rows)
    assert "VERBORGEN_STEIGER" not in repr(copied) and "MISLUKTE_BEURT" not in repr(copied)
    assert [m["content"] for m in copied] == ["Zichtbare vraag", "Zichtbaar antwoord"]
