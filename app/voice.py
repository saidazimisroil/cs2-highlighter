"""Who is talking when: voice packet ticks (parser.parse_voice_ticks) -> talk spans -> per-segment
timings for the "who's talking" boxes that compile.py draws. Pure functions, no I/O."""
from .config import TICKRATE

VOICE_GAP = TICKRATE // 2  # packets closer than this are one stretch of talking
PACKET_TICKS = 2  # one packet is 20 ms of speech; a span lasts until its last packet has played


def talk_spans(ticks_by_player: dict[str, list[int]]) -> list[tuple[str, int, int]]:
    """(steamid, start_tick, end_tick) for each stretch of talking, sorted by start."""
    spans = []
    for sid, ticks in ticks_by_player.items():
        ticks = sorted(ticks)
        if not ticks:
            continue
        start = prev = ticks[0]
        for t in ticks[1:]:
            if t - prev > VOICE_GAP:
                spans.append((sid, start, prev + PACKET_TICKS))
                start = t
            prev = t
        spans.append((sid, start, prev + PACKET_TICKS))
    return sorted(spans, key=lambda s: (s[1], s[0]))


def assign_slots(times: list[list[tuple[float, float]]], max_slots: int) -> list[tuple[int, int, float, float]]:
    """Stacks the talk boxes: times[i] are talker i's (from_s, to_s). Each stretch takes the lowest
    row that's free, preferring the row that talker used last, so a lot of talkers in one segment
    still fit in a few rows. Returns (talker index, row, from_s, to_s); a stretch with every row
    busy is left out."""
    free_at = [0.0] * max_slots  # when each row's current box ends
    last: dict[int, int] = {}
    out = []
    for a, b, i in sorted((a, b, i) for i, ts in enumerate(times) for a, b in ts):
        rows = [r for r in range(max_slots) if free_at[r] <= a]
        if not rows:
            continue
        row = last[i] if last.get(i) in rows else rows[0]
        free_at[row], last[i] = b, row
        out.append((i, row, a, b))
    return out


def talkers_in(spans: list[tuple[str, int, int]], start_tick: int, end_tick: int
               ) -> list[tuple[str, list[tuple[float, float]]]]:
    """Who talks during a segment: (steamid, [(from_s, to_s), ...]) with seconds counted from the
    segment's start, in the order they first speak."""
    out: dict[str, list[tuple[float, float]]] = {}
    for sid, a, b in spans:
        a, b = max(a, start_tick), min(b, end_tick)
        if b > a:
            out.setdefault(sid, []).append(((a - start_tick) / TICKRATE, (b - start_tick) / TICKRATE))
    return list(out.items())
