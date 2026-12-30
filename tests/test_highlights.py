import pytest

from app.config import TICKRATE as S
from app.highlights import (BURST_GAP_S, HOOK_PRE_S, HOOK_SLOW_LEAD_S, HOOK_TAIL_S, MISS_GROUP_S, UTILITY_LEAD_S,
                            VICTIM_CUT_S, VICTIM_MIN_S, VICTIM_POST_S, VICTIM_PRE_S, Highlight, Options, Segment,
                            add_victim_views, detect_highlights, find_clutch, hook_window, miss_weapons,
                            pick_hook, score_round, throw_result, title_for, utility_kinds)
from app.parser import CT, KNIFE_ROUND, T, Death, MatchData, Player, Round, Shot, Throw, find_knife_round

ME = "me"
MATES = ["m1", "m2", "m3", "m4"]
ENEMIES = ["e1", "e2", "e3", "e4", "e5"]


def make_round(number=1, start=1000, end=1000 + 100 * S, winner=T):
    roster = {ME: T, **{m: T for m in MATES}, **{e: CT for e in ENEMIES}}
    return Round(number, start, end, end + 10 * S, winner, roster)


def kill(tick, victim, attacker=ME, round=1, weapon="ak47", **flags):
    return Death(tick, round, attacker, attacker, victim, victim, weapon, **flags)


def test_ace_with_headshots_and_label():
    rnd = make_round()
    deaths = [kill(2000 + i * S, e, headshot=i < 2) for i, e in enumerate(ENEMIES)]
    h = score_round(deaths, rnd, ME, Options())
    assert len(h.kills) == 5
    assert "ACE (2 HS)" in h.label
    # 5 kills + 2*0.3 HS + ACE bonus 7 + fast-kill bonus 1
    assert h.score == 5 + 0.6 + 7 + 1
    # kills 1 s apart -> one continuous segment from first-4s to last+2s
    assert len(h.segments) == 1
    assert h.segments[0].start_tick == 2000 - 4 * S
    assert h.segments[0].end_tick == 2000 + 4 * S + 2 * S


def test_far_apart_kills_stay_in_one_uncut_segment():
    rnd = make_round()
    deaths = [kill(2000, "e1"), kill(2000 + 30 * S, "e2"), kill(2000 + 31 * S, "e3")]
    h = score_round(deaths, rnd, ME, Options())
    assert "3K" in h.label
    assert len(h.segments) == 1
    assert h.segments[0].start_tick == 2000 - 4 * S
    assert h.segments[0].end_tick == 2000 + 31 * S + 2 * S


def test_teamkills_and_bomb_kills_ignored():
    rnd = make_round()
    deaths = [kill(2000, "m1"), kill(2100, "e1", weapon="planted_c4")]
    assert score_round(deaths, rnd, ME, Options()) is None


def test_won_1v3_clutch():
    rnd = make_round(winner=T)
    deaths = [
        kill(1500, "m1", attacker="e1"),
        kill(1600, "m2", attacker="e1"),
        kill(1700, "e5"),  # my first kill: 4v4 -> still not a clutch
        kill(1800, "m3", attacker="e1"),
        kill(1900, "e4", attacker="m4"),
        kill(2000, "m4", attacker="e1"),  # now I'm alone vs e1, e2, e3
        kill(2500, "e1"),
        kill(2600, "e2"),
        kill(2700, "e3"),
    ]
    assert find_clutch(deaths, rnd, ME) == (2000, 3)
    h = score_round(deaths, rnd, ME, Options())
    assert h.clutch == 3
    assert "1v3 CLUTCH" in h.label
    assert "4K" in h.label
    # the moment I was left alone is on screen
    assert any(s.start_tick <= 2000 - S <= s.end_tick for s in h.segments)


def test_clutch_lead_in_added_when_kills_come_late():
    rnd = make_round(winner=T)
    deaths = [kill(1500 + i, m, attacker="e1") for i, m in enumerate(MATES)]  # alone 1v5 at 1503
    deaths += [kill(1503 + 20 * S + i * S, e) for i, e in enumerate(ENEMIES)]
    h = score_round(deaths, rnd, ME, Options())
    assert h.clutch == 5
    first_kill = deaths[4].tick
    # lead-in extends past the normal 4 s, but by at most 8 s more
    assert h.segments[0].start_tick == first_kill - 4 * S - 8 * S


def test_lost_clutch_gets_no_bonus():
    rnd = make_round(winner=CT)
    deaths = [kill(1500 + i, m, attacker="e1") for i, m in enumerate(MATES)] + [kill(2000, "e1")]
    h = score_round(deaths, rnd, ME, Options())
    assert h.clutch is None
    assert "CLUTCH" not in h.label


def test_special_kills_tagged_and_scored():
    rnd = make_round()
    h = score_round([kill(2000, "e1", weapon="awp", noscope=True, wallbang=True)], rnd, ME, Options())
    assert h.tags == ["WALLBANG", "NOSCOPE"]
    assert h.score == 1 + 0.8 + 1.0


def test_segments_clamped_to_round():
    rnd = make_round(start=1000)
    h = score_round([kill(1000 + S, "e1", weapon="knife")], rnd, ME, Options())
    assert h.segments[0].start_tick == 1000
    assert "KNIFE" in h.tags


def test_selection_picks_top_scores_and_special_singles():
    rounds = [make_round(number=i, start=i * 10000, end=i * 10000 + 5000) for i in (1, 2, 3)]
    deaths = [
        kill(10500, "e1", round=1),  # plain single kill -> not picked
        *[kill(20500 + i * S, e, round=2) for i, e in enumerate(ENEMIES[:3])],  # 3K -> picked
        kill(30500, "e1", round=3, smoke=True),  # special -> picked
    ]
    match = MatchData("de_test", [Player(ME, "me", T)], rounds, deaths)
    hs = detect_highlights(match, ME, Options(max_clips=8))
    assert [h.round for h in hs] == [1, 2, 3]
    assert [h.selected for h in hs] == [False, True, True]

    hs = detect_highlights(match, ME, Options(max_clips=1))
    assert [h.round for h in hs if h.selected] == [2]


def test_mvp_music_plays_when_the_round_ends_soon_after_the_last_kill():
    rnd = make_round(end=2000 + 3 * S)  # round decided 3 s after my kill
    h = score_round([kill(2000, "e1")], rnd, ME, Options(mvp_s=6))
    assert h.segments[0].end_tick == rnd.end_tick + 6 * S
    h = score_round([kill(2000, "e1")], rnd, ME, Options(mvp_s=0))
    assert h.segments[0].end_tick == 2000 + 2 * S


def test_mvp_music_skipped_when_the_round_ends_long_after():
    rnd = make_round(end=2000 + 40 * S)
    h = score_round([kill(2000, "e1")], rnd, ME, Options(mvp_s=10))
    assert h.segments[0].end_tick == 2000 + 2 * S


def test_mvp_music_stops_at_the_next_round():
    rnd = make_round(end=2000 + S)  # next round starts 10 s after round end
    h = score_round([kill(2000, "e1")], rnd, ME, Options(mvp_s=20))
    assert h.segments[0].end_tick == rnd.limit_tick - 1


def test_until_death_records_until_the_player_dies():
    rnd = make_round()  # round ends long after, so no MVP music
    deaths = [kill(2000, "e1"), kill(2000 + 30 * S, ME, attacker="e2")]
    h = score_round(deaths, rnd, ME, Options(), until_death=True)
    assert h.until_death and h.death_tick == 2000 + 30 * S
    assert h.segments[0].end_tick == 2000 + 30 * S + 2 * S
    # off: stops after the last kill as before
    h = score_round(deaths, rnd, ME, Options())
    assert not h.until_death
    assert h.segments[0].end_tick == 2000 + 2 * S


def test_until_death_ignored_when_the_player_survived():
    rnd = make_round()
    h = score_round([kill(2000, "e1")], rnd, ME, Options(), until_death=True)
    assert h.death_tick is None and not h.until_death
    assert h.segments[0].end_tick == 2000 + 2 * S


def test_until_death_keeps_kills_made_after_dying():
    rnd = make_round()
    deaths = [kill(2000, ME, attacker="e2"), kill(2000 + 3 * S, "e1", weapon="hegrenade")]
    h = score_round(deaths, rnd, ME, Options(), until_death=True)
    assert h.segments[0].end_tick == 2000 + 3 * S + 2 * S


def test_until_round_end_records_to_the_round_end_and_mvp():
    rnd = make_round(end=2000 + 60 * S)
    h = score_round([kill(2000, "e1")], rnd, ME, Options(mvp_s=6), until_round_end=True)
    assert h.until_round_end
    assert h.segments[0].end_tick == rnd.end_tick + 6 * S
    h = score_round([kill(2000, "e1")], rnd, ME, Options(mvp_s=0), until_round_end=True)
    assert h.segments[0].end_tick == rnd.end_tick + 2 * S


def test_both_options_use_whichever_is_later():
    rnd = make_round(end=2000 + 60 * S)
    died_after_round = [kill(2000, "e1"), kill(rnd.end_tick + 3 * S, ME, attacker="e2")]  # killed while saving
    h = score_round(died_after_round, rnd, ME, Options(mvp_s=0), until_death=True, until_round_end=True)
    assert h.segments[0].end_tick == rnd.end_tick + 3 * S + 2 * S
    died_first = [kill(2000, "e1"), kill(2000 + 10 * S, ME, attacker="e2")]
    h = score_round(died_first, rnd, ME, Options(mvp_s=0), until_death=True, until_round_end=True)
    assert h.segments[0].end_tick == rnd.end_tick + 2 * S


def test_detect_highlights_applies_options_per_round():
    rounds = [make_round(number=i, start=i * 10000, end=i * 10000 + 5000) for i in (1, 2)]
    deaths = [kill(10500, "e1", round=1), kill(20500, "e1", round=2)]
    match = MatchData("de_test", [Player(ME, "me", T)], rounds, deaths)
    hs = detect_highlights(match, ME, Options(mvp_s=0), until_round_end={"r2"})
    assert [h.until_round_end for h in hs] == [False, True]
    assert hs[0].segments[0].end_tick == 10500 + 2 * S
    assert hs[1].segments[0].end_tick == 25000 + 2 * S


# ---- knife and missed-shot modes -------------------------------------------------------------------

def shot(tick, round=1, shooter=ME, hit=False, weapon="weapon_awp"):
    return Shot(tick, round, shooter, weapon, hit)


def two_rounds(deaths=(), shots=()):
    rounds = [make_round(number=i, start=i * 10000, end=i * 10000 + 5000) for i in (1, 2)]
    return MatchData("de_test", [Player(ME, "me", T)], rounds, list(deaths), shots=list(shots))


def test_knife_mode_keeps_only_knife_kills():
    match = two_rounds([
        kill(10500, "e1", round=1, weapon="ak47"),
        kill(10600, "e2", round=1, weapon="knife_t"),
        kill(10700, "e3", round=1, weapon="taser"),
        kill(10800, "e4", round=1, weapon="bayonet"),
        kill(20500, "e1", round=2, weapon="ak47"),  # no knife kill: no clip
    ])
    hs = detect_highlights(match, ME, Options(mvp_s=0), mode="knife")
    assert [h.id for h in hs] == ["r1"]
    h = hs[0]
    assert [k.victim for k in h.kills] == ["e2", "e4"]
    assert h.label == "ROUND 1 · 2 KNIFE KILLS" and h.selected
    assert (h.segments[0].start_tick, h.segments[0].end_tick) == (10600 - 4 * S, 10800 + 2 * S)


def test_knife_mode_single_kill_label():
    hs = detect_highlights(two_rounds([kill(10600, "e2", weapon="knife")]), ME, Options(), mode="knife")
    assert hs[0].label == "ROUND 1 · KNIFE KILL"


# ---- the knife round before the match ----------------------------------------------------------------

def with_knife_round(knife_deaths, deaths=()):
    match = two_rounds(deaths)
    match.knife_round = make_round(number=KNIFE_ROUND, start=1280, end=3000)
    match.knife_deaths = [kill(t, v, round=KNIFE_ROUND, weapon="knife_karambit", **kw) for t, v, kw in knife_deaths]
    return match


def test_knife_round_is_a_highlight_without_the_knife_bonus():
    match = with_knife_round([(2000, "e1", {}), (2500, "e2", {}), (2900, "e3", {})], [kill(10500, "e1")])
    hs = detect_highlights(match, ME, Options(mvp_s=0))
    assert [h.id for h in hs] == ["r0", "r1"]
    assert hs[0].label == "KNIFE ROUND · 3K" and hs[0].selected
    assert hs[0].score == 3 + 2  # 3 kills + the 3K bonus
    assert (hs[0].segments[0].start_tick, hs[0].segments[0].end_tick) == (2000 - 4 * S, 2900 + 2 * S)


def test_knife_round_single_kill_label_and_until_round_end():
    match = with_knife_round([(2000, "e1", {})])
    h = detect_highlights(match, ME, Options(post_s=0, mvp_s=0), until_round_end={"r0"})[0]
    assert h.label == "KNIFE ROUND · 1 KILL"
    assert h.segments[0].end_tick == 3000


def test_knife_mode_includes_the_knife_round():
    match = with_knife_round([(2000, "e1", {}), (2500, "e2", {})], [kill(20600, "e2", round=2, weapon="knife")])
    hs = detect_highlights(match, ME, Options(), mode="knife")
    assert [h.label for h in hs] == ["KNIFE ROUND · 2 KNIFE KILLS", "ROUND 2 · KNIFE KILL"]


def test_knife_round_stays_out_of_the_match_stats():
    match = with_knife_round([(2000, "e1", {}), (2500, ME, {"attacker": "e2"})])
    assert match.kd_for(ME) == (0, 0)
    assert match.score_for(ME) == (2, 0)
    assert detect_highlights(match, ME, Options(), mode="deaths") == []
    assert match.roster_of(KNIFE_ROUND)[ME] == T and match.roster_of(2)[ME] == T and match.roster_of(9) == {}


# ticks as in a FACEIT demo: knife round 1280-2984, warmup from 3124, match from 5957
FACEIT = dict(freeze_ends=[1280, 5957], round_starts=[1, 3124, 4179, 4261], round_ends=[(1, ""), (2984, "CT")],
              match_start=5957)


def test_find_knife_round():
    knives = [kill(2265, "e1", weapon="knife_t"), kill(2400, "e2", attacker="", weapon="world"),
              kill(2984, "e3", weapon="bayonet")]
    rnd, deaths = find_knife_round(**FACEIT, deaths=[*knives, kill(4104, "m1", weapon="usp_silencer")])
    assert (rnd.number, rnd.start_tick, rnd.end_tick, rnd.limit_tick, rnd.winner) == (0, 1280, 2984, 3124, CT)
    assert deaths == knives


@pytest.mark.parametrize("deaths", [
    [],
    [kill(2265, "e1", weapon="knife"), kill(2300, "e2", weapon="ak47")],  # a normal round with a knife kill
    [kill(2265, "e1", attacker="", weapon="world")],
])
def test_no_knife_round_without_only_knife_kills(deaths):
    assert find_knife_round(**FACEIT, deaths=deaths) is None


def test_no_knife_round_when_the_match_starts_right_away():
    assert find_knife_round([1761], [65], [(5000, "T")], [kill(4000, "e1", weapon="knife")], 1761) is None


def test_awp_misses_grouped_per_round_and_hits_ignored():
    # AWP shots are each their own burst, so this behaves as when the mode was AWP-only
    gap = MISS_GROUP_S * S
    match = two_rounds(shots=[
        shot(10500), shot(10500 + gap), shot(10500 + gap + 2 * S, hit=True),  # 2 misses, then a hit after the re-bolt
        shot(10500 + 3 * gap),  # too long after: own clip
        shot(10600, shooter="e1"),  # someone else's miss
        shot(14990), shot(20100, round=2),  # close in time, but different rounds
        shot(20200, weapon="weapon_ssg08"),  # another gun: left out by the weapons filter
    ])
    hs = detect_highlights(match, ME, Options(mvp_s=0), mode="misses", weapons={"weapon_awp"})
    assert [(h.id, h.misses) for h in hs] == [
        ("m10500", 2), (f"m{10500 + 3 * gap}", 1), ("m14990", 1), ("m20100", 1)]
    assert hs[0].label == "ROUND 1 · 2 AWP MISSES" and hs[2].label == "ROUND 1 · AWP MISS"
    assert all(h.selected and h.kills == [] for h in hs)
    assert (hs[0].segments[0].start_tick, hs[0].segments[0].end_tick) == (10500 - 4 * S, 10500 + gap + 2 * S)


def test_miss_until_death():
    match = two_rounds([kill(12000, ME, attacker="e1")], [shot(10500)])
    h = detect_highlights(match, ME, Options(mvp_s=0), until_death={"m10500"}, mode="misses")[0]
    assert h.until_death and h.segments[0].end_tick == 12000 + 2 * S
    h = detect_highlights(match, ME, Options(mvp_s=0), mode="misses")[0]
    assert not h.until_death and h.segments[0].end_tick == 10500 + 2 * S


def test_spray_with_a_hit_is_not_a_miss():
    burst = int(BURST_GAP_S * S)
    match = two_rounds(shots=[
        *(shot(10500 + i * 6, weapon="weapon_ak47") for i in range(8)),  # a whiffed spray: one miss
        *(shot(12000 + i * 6, weapon="weapon_ak47", hit=i == 5) for i in range(8)),  # one bullet hit
        shot(13000, weapon="weapon_deagle"), shot(13000 + burst + 1, weapon="weapon_deagle"),  # 2 taps
    ])
    hs = detect_highlights(match, ME, Options(mvp_s=0), mode="misses")
    assert [(h.id, h.misses, h.label) for h in hs] == [
        ("m10500", 1, "ROUND 1 · AK-47 MISS"), ("m13000", 2, "ROUND 1 · 2 DESERT EAGLE MISSES")]
    assert hs[0].segments[0].end_tick == 10500 + 7 * 6 + 2 * S  # the clip covers the whole spray


def test_misses_of_different_guns_share_a_clip():
    match = two_rounds(shots=[shot(10500), shot(10600, weapon="weapon_usp_silencer")])
    h, = detect_highlights(match, ME, Options(mvp_s=0), mode="misses")
    assert h.label == "ROUND 1 · 2 MISSES" and h.misses == 2


def test_miss_weapons_counts_bursts_most_used_first():
    match = two_rounds(shots=[
        shot(10500, weapon="weapon_ak47"), shot(10506, weapon="weapon_ak47", hit=True),  # 1 burst, hit
        shot(11500, weapon="weapon_ak47"),  # 1 burst, missed
        shot(12000, hit=True), shot(20500, shooter="e1"),
    ])
    assert miss_weapons(match, ME) == [
        {"weapon": "weapon_ak47", "name": "AK-47", "bursts": 2, "misses": 1},
        {"weapon": "weapon_awp", "name": "AWP", "bursts": 1, "misses": 0},
    ]


def test_title_names_the_gun_when_only_one_is_picked():
    assert title_for("misses", {"weapon_awp"}) == "AWP MISSES"
    assert title_for("misses", set()) == "MISSED SHOTS"
    assert title_for("misses", {"weapon_awp", "weapon_ssg08"}) == "MISSED SHOTS"
    assert title_for("knife") == "KNIFE KILLS"


def test_unknown_mode_rejected():
    import pytest
    with pytest.raises(ValueError):
        detect_highlights(two_rounds(), ME, mode="nope")


# ---- deaths mode --------------------------------------------------------------------------------

def deaths_of(deaths):
    return detect_highlights(two_rounds(deaths), ME, Options(), mode="deaths")


def test_death_is_recorded_from_my_view_then_the_killers():
    h, = deaths_of([kill(10500, "e1", round=1), kill(11000, ME, attacker="e2", round=1, weapon="awp", headshot=True)])
    assert h.id == "d11000" and h.selected and h.death_tick == 11000
    assert h.label == "ROUND 1 · KILLED BY e2 (AWP · HS)"
    mine, theirs = h.segments
    assert (mine.start_tick, mine.end_tick) == (11000 - 4 * S, 11000 + 2 * S)
    assert (theirs.start_tick, theirs.end_tick) == (mine.start_tick, mine.end_tick)
    assert (mine.pov, theirs.pov, theirs.pov_name) == ("", "e2", "e2")


def test_death_label_lists_special_flags_and_silencer_names():
    h, = deaths_of([kill(11000, ME, attacker="e2", weapon="m4a1_silencer", wallbang=True)])
    assert h.label == "ROUND 1 · KILLED BY e2 (M4A1-S) · WALLBANG"


def test_deaths_without_a_killer_have_only_my_view():
    hs = deaths_of([kill(11000, ME, attacker="", weapon="planted_c4"),
                    kill(21000, ME, attacker="", round=2, weapon="world")])
    assert [h.label for h in hs] == ["ROUND 1 · BOMB", "ROUND 2 · FALL"]
    assert all(len(h.segments) == 1 for h in hs)
    h, = deaths_of([kill(11000, ME, attacker=ME, weapon="hegrenade")])
    assert h.label == "ROUND 1 · SUICIDE" and len(h.segments) == 1


def test_teamkill_label():
    h, = deaths_of([kill(11000, ME, attacker="m1", weapon="ak47")])
    assert h.label == "ROUND 1 · TEAMKILLED BY m1 (AK47)" and h.segments[1].pov == "m1"


def test_no_killer_view_when_the_killer_was_already_dead():
    h, = deaths_of([kill(10900, "e2", attacker="m1"), kill(11000, ME, attacker="e2", weapon="molotov")])
    assert len(h.segments) == 1


def test_other_players_deaths_and_mvp_are_ignored():
    match = two_rounds([kill(10500, "e1"), kill(11000, "m1", attacker="e1")])
    assert detect_highlights(match, ME, Options(), mode="deaths") == []
    rnd_end = make_round(end=11000 + 2 * S)
    m = MatchData("de_test", [Player(ME, "me", T)], [rnd_end], [kill(11000, ME, attacker="e1")])
    h, = detect_highlights(m, ME, Options(mvp_s=10), mode="deaths")
    assert h.segments[0].end_tick == 11000 + 2 * S  # no MVP music after a death


def test_kd_counts_enemy_kills_and_every_death():
    rnd = make_round()
    deaths = [kill(1100, "e1"), kill(1200, "e2", headshot=True),
              kill(1300, "m1"),  # teamkill: not a kill
              kill(1400, ME, attacker=ME, weapon="world"),  # suicide: a death, not a kill
              kill(1500, ME, attacker="e3")]
    m = MatchData("de_test", [], [rnd], deaths)
    assert m.kd_for(ME) == (2, 2)
    assert m.kd_for("e3") == (1, 0)
    assert m.kd_for("e1") == (0, 1)


# ---- opening hook -------------------------------------------------------------------------------

def test_hook_moment_is_the_flashiest_kill():
    deaths = [kill(2000, "e1", headshot=True), kill(2100, "e2", noscope=True), kill(2200, "e3", headshot=True)]
    assert score_round(deaths, make_round(), ME, Options()).moment_tick == 2100


def test_hook_moment_tie_goes_to_the_later_kill():
    # plain 3K: the last kill (the one that finishes it) opens the video
    deaths = [kill(2000, "e1"), kill(2100, "e2"), kill(2200, "e3")]
    assert score_round(deaths, make_round(), ME, Options()).moment_tick == 2200


def test_hook_moment_in_other_modes():
    match = two_rounds([kill(10600, "e2", weapon="knife"), kill(11000, ME, attacker="e1")],
                       shots=[shot(10300), shot(10300 + S)])
    assert detect_highlights(match, ME, Options(), mode="knife")[0].moment_tick == 10600
    assert detect_highlights(match, ME, Options(), mode="deaths")[0].moment_tick == 11000
    assert detect_highlights(match, ME, Options(), mode="misses")[0].moment_tick == 10300


def _hl(hid, score, selected=True, moment=5000):
    return Highlight(hid, 1, [], score, hid, [], None, [Segment(4000, 6000)], selected, moment_tick=moment)


def test_pick_hook_takes_the_best_picked_clip_unless_another_is_chosen():
    hs = [_hl("r1", 3), _hl("r2", 9, selected=False), _hl("r3", 5), _hl("r4", 5)]
    assert pick_hook(hs).id == "r3"  # r2 isn't in the video; r3 and r4 tie, the earlier wins
    assert pick_hook(hs, "r1").id == "r1"
    assert pick_hook(hs, "r2").id == "r3"  # a clip that isn't in the video can't be the hook
    assert pick_hook([_hl("r1", 3, moment=None)]) is None


def test_hook_window():
    seg = Segment(1000, 1000 + 10 * S)
    assert hook_window(seg, 1000 + 4 * S) == pytest.approx((4 - HOOK_PRE_S, 4 - HOOK_SLOW_LEAD_S, 4 + HOOK_TAIL_S))
    # the clip starts only 1 s before the kill: the hook starts with it
    assert hook_window(seg, 1000 + S)[0] == 0
    # the clip ends 0.25 s after the kill: so does the hook
    assert hook_window(seg, 1000 + 10 * S - S // 4)[2] == 10
    assert hook_window(seg, 900) is None  # not in this recording


def _views(h):
    """[(pov, start, end)] of the clip's pieces in play order."""
    return [(h.segments[p.segment].pov, p.start_tick, p.end_tick) for p in h.pieces]


def test_victim_view_follows_each_kill():
    rnd = make_round()
    h = add_victim_views(score_round([kill(2000, "e1"), kill(2000 + 10 * S, "e2")], rnd, ME, Options()))
    own = h.segments[0]
    cut1, cut2 = 2000 + int(VICTIM_CUT_S * S), 2000 + 10 * S + int(VICTIM_CUT_S * S)
    assert _views(h) == [
        ("", own.start_tick, cut1),
        ("e1", 2000 - int(VICTIM_PRE_S * S), 2000 + int(VICTIM_POST_S * S)),
        ("", cut1, cut2),
        ("e2", 2000 + 10 * S - int(VICTIM_PRE_S * S), 2000 + 10 * S + int(VICTIM_POST_S * S)),
        ("", cut2, own.end_tick),
    ]
    assert [s.view for s in h.segments] == ["", "victim", "victim"]
    assert h.segments[1].pov_name == "e1"
    # the player's view is still recorded whole, so the hook can use it
    assert len([s for s in h.segments if not s.pov]) == 1


def test_quick_kills_show_both_victims_after_the_second_kill():
    rnd = make_round()
    k1, k2 = 2000, 2000 + S // 2  # two kills half a second apart
    h = add_victim_views(score_round([kill(k1, "e1"), kill(k2, "e2")], rnd, ME, Options()))
    views = _views(h)
    assert [v[0] for v in views] == ["", "e1", "e2", ""]
    (_, s1, e1), (_, s2, e2) = views[1], views[2]
    assert s1 < k1 < e1 and e1 <= s2 < k2 < e2  # each death on screen, no overlap
    assert e2 - s2 >= int(VICTIM_MIN_S * S)


def test_victim_views_go_in_a_second_pass_without_overlapping():
    from app.hlae import plan_passes
    rnd = make_round()
    h = add_victim_views(score_round([kill(2000 + i * S // 3, e) for i, e in enumerate(ENEMIES[:3])],
                                     rnd, ME, Options()))
    segs = [(s.start_tick, s.end_tick, s.pov_name, h.id, i) for i, s in enumerate(h.segments)]
    passes = plan_passes(segs)
    assert len(passes) == 2
    assert [s[2] for s in passes[1]] == ["e1", "e2", "e3"]


def test_no_kills_no_victim_views():
    h = Highlight("x", 1, [], 1.0, "", [], None, [Segment(100, 500)])
    assert add_victim_views(h).pieces == [] and len(h.segments) == 1


# ---- utility mode ----------------------------------------------------------------------------

def throw(tick, kind="smoke", flight_s=2.0, thrower=ME, round=1, popped=True, **what):
    """A grenade let go at tick that flies along +x for flight_s seconds, then pops."""
    first = tick + 6  # the projectile shows up a few ticks after weapon_fire
    path = [(first + i, i * 10.0, 0.0, 64.0) for i in range(int(flight_s * S))]
    return Throw(tick, round, thrower, kind, path, path[-1][0] + 1 if popped else None, **what)


def utility_match(throws, rounds=None):
    return MatchData("de_test", [Player(ME, "me", T)], rounds or [make_round()], [], throws=throws)


def test_utility_makes_one_clip_per_throw_with_a_camera_from_the_flight_on():
    t = throw(3000, "smoke", flight_s=3)
    hs = detect_highlights(utility_match([t, throw(4000, "flash", thrower="e1")]), ME, mode="utility")
    assert [h.id for h in hs] == ["u3000"]  # other players' grenades aren't the player's clips
    h = hs[0]
    assert h.label == "ROUND 1 · SMOKE" and h.selected and h.moment_tick is None  # no slow-motion hook
    seg = h.segments[0]
    assert (seg.start_tick, seg.end_tick) == (3000 - 4 * S, t.pop_tick + 2 * S)
    assert seg.camera[0].tick == t.path[0][0]  # the player's view until it leaves the hand
    assert seg.camera[-1].tick > seg.end_tick  # and the camera path outlasts the recording


def test_utility_kinds_filter_picker_and_title():
    m = utility_match([throw(3000, "smoke"), throw(5000, "flash"), throw(6000, "flash"), throw(7000, "he", thrower="e1")])
    assert utility_kinds(m, ME) == [{"kind": "smoke", "name": "SMOKES", "count": 1},
                                    {"kind": "flash", "name": "FLASHES", "count": 2}]
    hs = detect_highlights(m, ME, mode="utility", weapons={"flash"})
    assert [h.label for h in hs] == ["ROUND 1 · FLASH · NOBODY BLINDED"] * 2
    assert title_for("utility") == "UTILITY" and title_for("utility", ["flash"]) == "FLASHES"
    assert title_for("utility", ["flash", "smoke"]) == "UTILITY"
    assert detect_highlights(utility_match(None), ME, mode="utility") == []  # throws not read yet


def test_flash_result_counts_only_real_blinds():
    roster = make_round().roster
    good = throw(3000, "flash", blinded=[("e1", 3.5), ("e2", 1.2), ("e3", 0.4), ("m1", 2.0), (ME, 1.5)])
    assert throw_result(good, roster) == ("2 ENEMIES BLINDED (3.5 S) + 1 TEAMMATE + SELF", False, 1.0 + 3.5 + 1.2)
    team = throw(3000, "flash", blinded=[("m1", 2.0), ("m2", 1.1), ("e1", 0.6)])
    assert throw_result(team, roster)[:2] == ("BLINDED 2 TEAMMATES", True)
    assert throw_result(throw(3000, "flash", blinded=[("e1", 0.3)]), roster)[:2] == ("NOBODY BLINDED", True)


def test_he_and_molotov_results():
    roster = make_round().roster
    he = throw(3000, "he", damage=[("e1", 40), ("e2", 17), ("m1", 12)])
    assert throw_result(he, roster) == ("57 DAMAGE · 12 TO TEAM", False, 1.0 + 57 / 20)
    assert throw_result(throw(3000, "he"), roster)[:2] == ("NO DAMAGE", True)
    put_out = throw(3000, "molotov", damage=[("e1", 8)], burn_ticks=3 * S)
    assert throw_result(put_out, roster)[:2] == ("8 DAMAGE · PUT OUT AFTER 3.0 S", False)
    assert throw_result(throw(3000, "molotov", burn_ticks=449), roster)[0] == "NO DAMAGE"
    assert throw_result(throw(3000, "molotov", popped=False), roster)[:2] == ("DIDN'T BURN", True)
    assert throw_result(throw(3000, "smoke"), roster) == ("", False, 1.0)


def test_wasted_throws_are_tagged():
    m = utility_match([throw(3000, "flash"), throw(6000, "he", damage=[("e1", 30)])])
    assert [h.tags for h in detect_highlights(m, ME, mode="utility")] == [["FLASH", "WASTED"], ["HE GRENADE"]]


def test_utility_clips_dont_overlap_unless_two_grenades_fly_at_once():
    first = throw(3000, "smoke", flight_s=2)
    soon = throw(first.pop_tick + 3 * S, "flash", flight_s=1)  # thrown 1 s after the first clip ends
    a, b = [h.segments[0] for h in detect_highlights(utility_match([first, soon]), ME, mode="utility")]
    assert b.start_tick == a.end_tick  # its 4 s of run-up would have overlapped: it starts later instead
    assert soon.tick - b.start_tick >= UTILITY_LEAD_S * S

    during = throw(3000 + S, "flash", flight_s=1)  # thrown while the smoke is still in the air
    a, b = [h.segments[0] for h in detect_highlights(utility_match([first, during]), ME, mode="utility")]
    assert b.start_tick < a.end_tick  # both flights are shown whole: recorded in separate passes


def test_utility_skips_what_cant_be_shown():
    rnd = make_round()
    late = throw(rnd.limit_tick - S, "smoke", flight_s=3)  # still flying when the next round starts
    dud = throw(3000, "flash", popped=False)  # never went off (the round ended on it)
    burst = throw(5000, "molotov", popped=False)  # a molotov that didn't burn is worth seeing
    hs = detect_highlights(utility_match([dud, burst, late, throw(7000, round=9)]), ME, mode="utility")
    assert [h.label for h in hs] == ["ROUND 1 · MOLOTOV · DIDN'T BURN"]
    assert hs[0].segments[0].end_tick == burst.path[-1][0] + 2 * S
