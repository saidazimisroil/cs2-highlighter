from app.config import TICKRATE as S
from app.voice import PACKET_TICKS, VOICE_GAP, assign_slots, talk_spans, talkers_in


def test_close_packets_are_one_span_and_a_pause_splits_them():
    ticks = {"a": [100, 102, 104, 104 + VOICE_GAP, 104 + VOICE_GAP + 1 + VOICE_GAP + 50]}
    last = ticks["a"][-1]
    assert talk_spans(ticks) == [("a", 100, 104 + VOICE_GAP + PACKET_TICKS), ("a", last, last + PACKET_TICKS)]


def test_spans_are_clipped_to_the_segment_in_seconds_from_its_start():
    spans = [("a", 900, 1100), ("a", 1500, 1564), ("b", 1900, 2500)]
    assert talkers_in(spans, 1000, 2000) == [
        ("a", [(0.0, 100 / S), (500 / S, 564 / S)]),
        ("b", [(900 / S, 1000 / S)]),
    ]


def test_talkers_come_in_the_order_they_first_speak():
    spans = talk_spans({"late": [3000, 3002], "early": [2000, 2002]})
    assert [sid for sid, _ in talkers_in(spans, 1000, 5000)] == ["early", "late"]


def test_many_talkers_share_a_few_rows():
    # 8 people talk one after another (as in a real FACEIT round): nobody is left out
    times = [[(i * 2.0, i * 2.0 + 1.5)] for i in range(8)]
    placed = assign_slots(times, 2)
    assert sorted(i for i, *_ in placed) == list(range(8))
    assert {row for _, row, *_ in placed} == {0}  # one at a time: always the top row


def test_overlapping_talkers_get_separate_rows_and_keep_them():
    times = [[(0, 5), (6, 8)], [(1, 7)], [(2, 3)]]
    placed = assign_slots(times, 2)
    assert placed == [(0, 0, 0, 5), (1, 1, 1, 7), (0, 0, 6, 8)]  # talker 2 found no free row


def test_nobody_talking_in_the_segment():
    assert talkers_in(talk_spans({"a": [100, 102]}), 1000, 2000) == []
    assert talk_spans({}) == []
