"""Finds and scores a player's highlight moments. Pure functions over MatchData (no I/O).

Run as a script to print the highlights of a demo:
    python -m app.highlights path/to/demo.dem --player NAME_OR_STEAMID
"""
from dataclasses import dataclass, field

from .camera import CamKey, follow_camera
from .config import TICKRATE
from .parser import CT, KNIFE_ROUND, T, Death, MatchData, Round, Shot, Throw, is_knife

POINTS_KILL = 1.0
POINTS_SPECIAL = {"headshot": 0.3, "wallbang": 0.8, "smoke": 0.6, "blind": 0.8, "airborne": 0.8, "noscope": 1.0}
POINTS_MELEE = 1.5
POINTS_MULTI = {3: 2.0, 4: 4.0, 5: 7.0}
POINTS_CLUTCH = {2: 2.0, 3: 4.0, 4: 6.0, 5: 9.0}
POINTS_FAST = 1.0  # two kills within FAST_GAP_S

FAST_GAP_S = 2
CLUTCH_LEAD_S = 1
CLUTCH_MAX_EXTRA_S = 8
MVP_MAX_GAP_S = 15  # keep the round-end music only if the round ended this soon after the last kill
MISS_GROUP_S = 5  # missed shots this close together (same round) share one clip
BURST_GAP_S = 0.4  # shots from one gun this close together are one burst (a spray, a double tap)

# Opening hook: the best moment, cut from its clip's recording and slowed down (compile.make_hook)
HOOK_PRE_S = 1.5  # the hook starts this long before the moment, at normal speed
HOOK_SLOW_LEAD_S = 0.35  # slow motion starts this long before the moment (the flick and the shot)
HOOK_TAIL_S = 0.5  # and the hook ends this long after it, still slowed down

# Victim's view (add_victim_views): after a kill the clip cuts to the victim's own view of their death
VICTIM_PRE_S = 1.5  # the victim's view starts this long before they die
VICTIM_POST_S = 0.5  # and ends this long after
VICTIM_MIN_S = 0.75  # but shows at least this much, even when kills come quickly
VICTIM_DEATH_MIN = TICKRATE // 4  # ticks a victim's view always runs past their death
VICTIM_CUT_S = 0.6  # the player's view cuts away this long after the kill
VICTIM_GROUP_S = 2.0  # kills this close together are shown first, then all their victims' views
VICTIM_MODES = ("best", "knife")  # modes whose clips are built around the player's kills

# Utility mode (detect_utility): one clip per grenade the player threw
UTILITY = {  # kind (parser.THROW_KINDS) -> (name in a clip's label, title when only this kind is picked)
    "smoke": ("SMOKE", "SMOKES"), "flash": ("FLASH", "FLASHES"), "he": ("HE GRENADE", "HE GRENADES"),
    "molotov": ("MOLOTOV", "MOLOTOVS"), "decoy": ("DECOY", "DECOYS"),
}
BLIND_MIN_S = 1.0  # a flash blinded someone only if it took their sight for at least this long
BURN_FULL = 300  # ticks; a fire that lasted less was put out (an incendiary burns 352, a molotov 449)
UTILITY_LEAD_S = 1.0  # a clip may start this close to its throw to keep clear of the clip before it

# Recording modes: "best" scores every round with a kill; the others collect one kind of moment.
MODES = {"best": "HIGHLIGHTS", "knife": "KNIFE KILLS", "misses": "MISSED SHOTS",  # mode -> title card text
         "deaths": "DEATHS", "utility": "UTILITY"}

WEAPON_NAMES = {  # weapon_fire name without "weapon_" -> display name; others are upper-cased
    "ak47": "AK-47", "m4a1": "M4A4", "m4a1_silencer": "M4A1-S", "awp": "AWP", "ssg08": "SSG 08",
    "deagle": "DESERT EAGLE", "usp_silencer": "USP-S", "hkp2000": "P2000", "glock": "GLOCK",
    "galilar": "GALIL AR", "famas": "FAMAS", "sg556": "SG 553", "aug": "AUG", "scar20": "SCAR-20",
    "g3sg1": "G3SG1", "mac10": "MAC-10", "mp9": "MP9", "mp7": "MP7", "mp5sd": "MP5-SD", "ump45": "UMP-45",
    "p90": "P90", "bizon": "PP-BIZON", "p250": "P250", "fiveseven": "FIVE-SEVEN", "tec9": "TEC-9",
    "cz75a": "CZ75-AUTO", "elite": "DUAL BERETTAS", "revolver": "R8 REVOLVER", "nova": "NOVA",
    "xm1014": "XM1014", "mag7": "MAG-7", "sawedoff": "SAWED-OFF", "m249": "M249", "negev": "NEGEV",
}


def weapon_name(weapon: str) -> str:
    w = weapon.removeprefix("weapon_")
    return WEAPON_NAMES.get(w, w.upper().replace("_", " "))


def title_for(mode: str, weapons=()) -> str:
    """Title card text: the mode's, or e.g. "AWP MISSES" / "SMOKES" when missed shots of one gun or
    one kind of grenade are recorded."""
    if mode == "misses" and len(weapons) == 1:
        return f"{weapon_name(next(iter(weapons)))} MISSES"
    if mode == "utility" and len(weapons) == 1 and next(iter(weapons)) in UTILITY:
        return UTILITY[next(iter(weapons))][1]
    return MODES[mode]

SPECIAL_TAGS = [  # (flag, label) in display order
    ("wallbang", "WALLBANG"), ("noscope", "NOSCOPE"), ("smoke", "THROUGH SMOKE"),
    ("blind", "BLIND"), ("airborne", "AIRBORNE"),
]
IGNORED_WEAPONS = {"world", "planted_c4", "trigger_hurt", ""}


@dataclass
class Segment:
    start_tick: int
    end_tick: int
    pov: str = ""  # steamid of the player the camera follows; "" = the selected player
    pov_name: str = ""
    view: str = ""  # "" = the player's own view, "killer" (deaths mode) or "victim" (add_victim_views)
    # Utility mode: from camera[0].tick on, the view leaves the player and flies along these keyframes
    camera: list[CamKey] | None = None


@dataclass
class Piece:
    """A stretch of one recorded segment. A clip with pieces plays them in order (hard cuts); without
    pieces it plays its segments whole."""
    segment: int  # index into Highlight.segments
    start_tick: int
    end_tick: int


@dataclass
class Highlight:
    id: str
    round: int
    kills: list[Death]
    score: float
    label: str
    tags: list[str]
    clutch: int | None  # number of enemies in a won 1vN
    segments: list[Segment]
    selected: bool = False
    death_tick: int | None = None  # when the player died this round; None if they survived
    until_death: bool = False  # clip runs on until the player's death
    until_round_end: bool = False  # clip runs on until the round ends
    misses: int = 0  # missed bursts in the clip (misses mode)
    moment_tick: int | None = None  # the clip's key moment, slowed down in the opening hook
    pieces: list[Piece] = field(default_factory=list)  # how the segments are cut together; [] = each whole

    @property
    def duration_s(self) -> float:
        return sum(s.end_tick - s.start_tick for s in self.segments) / TICKRATE


@dataclass
class Options:
    max_clips: int = 8
    min_score: float = 3.0
    pre_s: float = 4.0
    post_s: float = 2.0
    mvp_s: float = 10.0  # seconds after round end, for the MVP music; 0 = off


def is_melee(weapon: str) -> bool:
    return is_knife(weapon) or weapon == "taser"


def round_name(rnd: Round) -> str:
    return "KNIFE ROUND" if rnd.number == KNIFE_ROUND else f"ROUND {rnd.number}"


def kill_points(k: Death) -> float:
    """How flashy one kill is (noscope, wallbang, knife, …), for picking the hook's kill."""
    return sum(pts for flag, pts in POINTS_SPECIAL.items() if getattr(k, flag)) + \
        (POINTS_MELEE if is_melee(k.weapon) else 0.0)


def best_kill_tick(kills: list[Death]) -> int | None:
    """The flashiest kill; on a tie the later one (e.g. the kill that finishes an ace or a clutch)."""
    return max(kills, key=lambda k: (kill_points(k), k.tick)).tick if kills else None


def pick_hook(highlights: list[Highlight], override_id: str = "") -> Highlight | None:
    """The clip whose moment opens the video: override_id if it's a selected clip with a moment,
    otherwise the selected clip with the best score (the earliest on a tie)."""
    usable = [h for h in highlights if h.selected and h.moment_tick is not None]
    chosen = next((h for h in usable if h.id == override_id), None)
    return chosen or max(usable, key=lambda h: h.score, default=None)


def hook_window(seg: Segment, moment_tick: int) -> tuple[float, float, float] | None:
    """(start_s, slow_s, end_s) of the hook, in seconds from the start of seg's recording: normal speed
    from HOOK_PRE_S before the moment, slow motion from HOOK_SLOW_LEAD_S before it to HOOK_TAIL_S
    after it. Clamped to the recording; None if the moment isn't in it."""
    if not seg.start_tick <= moment_tick < seg.end_tick:
        return None
    m = (moment_tick - seg.start_tick) / TICKRATE
    length = (seg.end_tick - seg.start_tick) / TICKRATE
    start = max(0.0, m - HOOK_PRE_S)
    slow = max(start, m - HOOK_SLOW_LEAD_S)
    end = min(length, m + HOOK_TAIL_S)
    return (round(start, 3), round(slow, 3), round(end, 3)) if end - slow >= 0.2 else None


def add_victim_views(h: Highlight) -> Highlight:
    """Cuts from the player's view to each victim's view of their own death, then back. The player's
    view (segment 0) stays one recording; the victims' views are extra segments that replay moments
    already recorded, so they go into a second CS2 pass (hlae.plan_passes). Kills close together
    (VICTIM_GROUP_S) are shown first, then their victims' views one after another."""
    if not h.kills or not h.segments:
        return h
    own = h.segments[0]
    kills = sorted((k for k in h.kills if k.victim and own.start_tick <= k.tick < own.end_tick), key=lambda k: k.tick)
    groups: list[list[Death]] = []
    for k in kills:
        if groups and k.tick - groups[-1][-1].tick <= VICTIM_GROUP_S * TICKRATE:
            groups[-1].append(k)
        else:
            groups.append([k])
    segments, pieces, pos = list(h.segments), [], own.start_tick
    for group in groups:
        cut = min(group[-1].tick + int(VICTIM_CUT_S * TICKRATE), own.end_tick)
        if cut > pos:
            pieces.append(Piece(0, pos, cut))
            pos = cut
        views: list[list] = []  # [start, end, kill]
        for k in group:
            start, end = k.tick - int(VICTIM_PRE_S * TICKRATE), k.tick + int(VICTIM_POST_S * TICKRATE)
            if views:
                # Don't replay the previous victim's last moments, but keep this one's view at least
                # VICTIM_MIN_S long. Views must not overlap (they're from different players, so each
                # would need its own CS2 pass): trim the previous one, keeping its death on screen.
                prev = views[-1]
                start = max(start, min(prev[1], k.tick - int(VICTIM_MIN_S * TICKRATE)))
                prev[1] = min(prev[1], max(start, prev[2].tick + VICTIM_DEATH_MIN))
                start = max(start, prev[1])
            views.append([start, end, k])
        for start, end, k in views:
            segments.append(Segment(start, end, k.victim, k.victim_name, "victim"))
            pieces.append(Piece(len(segments) - 1, start, end))
    if pos < own.end_tick:
        pieces.append(Piece(0, pos, own.end_tick))
    h.segments, h.pieces = segments, pieces
    return h


def player_kills(deaths: list[Death], rnd: Round, steamid: str) -> list[Death]:
    my_team = rnd.roster.get(steamid)
    out = []
    for d in deaths:
        if d.attacker != steamid or d.victim == steamid or d.weapon in IGNORED_WEAPONS:
            continue
        if my_team is not None and rnd.roster.get(d.victim) == my_team:
            continue  # teamkill
        out.append(d)
    return out


def find_clutch(deaths: list[Death], rnd: Round, steamid: str) -> tuple[int, int] | None:
    """(tick the player became last alive, enemies alive then) if they ended up 1vN with N >= 2."""
    team = rnd.roster.get(steamid)
    if team is None:
        return None
    enemy = CT if team == T else T
    alive = {T: set(), CT: set()}
    for sid, t in rnd.roster.items():
        alive[t].add(sid)

    def check(tick):
        if alive[team] == {steamid} and len(alive[enemy]) >= 2:
            return tick, len(alive[enemy])
        return None

    found = check(rnd.start_tick)
    for d in deaths:
        if found or d.tick > rnd.end_tick:
            break
        alive[T].discard(d.victim)
        alive[CT].discard(d.victim)
        found = check(d.tick)
    return found


def _segment(ticks: list[int], rnd: Round, clutch_tick: int | None, opts: Options,
             anchor_tick: int | None = None) -> Segment:
    """One uncut clip: from before the first moment (kill, missed shot) until after the anchor (by
    default the last moment; later for the until-death / until-round-end options), plus the MVP music."""
    anchor = max(ticks[-1], anchor_tick or 0)
    start = ticks[0] - int(opts.pre_s * TICKRATE)
    end = anchor + int(opts.post_s * TICKRATE)
    if opts.mvp_s > 0 and rnd.end_tick - anchor <= MVP_MAX_GAP_S * TICKRATE:
        end = max(end, rnd.end_tick + int(opts.mvp_s * TICKRATE))  # let the MVP music play
    if clutch_tick is not None:
        # show the moment they were left alone, but not a long walk before it
        lead = max(clutch_tick - CLUTCH_LEAD_S * TICKRATE, start - CLUTCH_MAX_EXTRA_S * TICKRATE)
        start = min(start, lead)
    return Segment(max(start, rnd.start_tick), min(end, rnd.limit_tick - 1))


def _run_on(round_deaths: list[Death], rnd: Round, steamid: str, until_death: bool,
            until_round_end: bool) -> tuple[int | None, bool, int | None]:
    """(the player's death tick this round, whether until-death applies, the tick the clip must run
    on to, or None) for the per-round until-death / until-round-end options."""
    death_tick = next((d.tick for d in round_deaths if d.victim == steamid), None)
    until_death = until_death and death_tick is not None  # can't record until a death that never happened
    anchors = [t for t, on in ((death_tick, until_death), (rnd.end_tick, until_round_end)) if on]
    return death_tick, until_death, max(anchors, default=None)


def score_round(deaths: list[Death], rnd: Round, steamid: str, opts: Options,
                until_death: bool = False, until_round_end: bool = False) -> Highlight | None:
    round_deaths = [d for d in deaths if d.round == rnd.number]
    kills = player_kills(round_deaths, rnd, steamid)
    if not kills:
        return None

    knife_round = rnd.number == KNIFE_ROUND
    score = POINTS_KILL * len(kills)
    specials: list[str] = []
    for k in kills:
        for flag, pts in POINTS_SPECIAL.items():
            if getattr(k, flag):
                score += pts
        if is_melee(k.weapon) and not knife_round:  # there, every kill is a knife kill
            score += POINTS_MELEE
    for flag, tag in SPECIAL_TAGS:
        if any(getattr(k, flag) for k in kills):
            specials.append(tag)
    if any(k.weapon == "taser" for k in kills):
        specials.append("ZEUS")
    if any(is_melee(k.weapon) and k.weapon != "taser" for k in kills):
        specials.append("KNIFE")

    n = len(kills)
    score += POINTS_MULTI.get(min(n, 5), 0.0)
    if any(b.tick - a.tick <= FAST_GAP_S * TICKRATE for a, b in zip(kills, kills[1:])):
        score += POINTS_FAST

    clutch = find_clutch(round_deaths, rnd, steamid)
    won_clutch = None
    if clutch and rnd.winner is not None and rnd.winner == rnd.roster.get(steamid):
        won_clutch = clutch[1]
        score += POINTS_CLUTCH.get(min(won_clutch, 5), 0.0)

    parts = [round_name(rnd)]
    if won_clutch:
        parts.append(f"1v{won_clutch} CLUTCH")
    if n >= 2:
        hs = sum(k.headshot for k in kills)
        mk = "ACE" if n >= 5 else f"{n}K"
        parts.append(f"{mk} ({hs} HS)" if hs else mk)
    parts.extend([s for s in specials if not (knife_round and s == "KNIFE")][:2])
    if len(parts) == 1 and knife_round:
        parts.append("1 KILL")
    elif len(parts) == 1:
        parts.append(f"{kills[0].weapon.upper()} KILL" + (" (HS)" if kills[0].headshot else ""))

    death_tick, until_death, anchor = _run_on(round_deaths, rnd, steamid, until_death, until_round_end)
    seg = _segment([k.tick for k in kills], rnd, clutch[0] if won_clutch else None, opts, anchor)
    return Highlight(
        id=f"r{rnd.number}",
        round=rnd.number,
        kills=kills,
        score=round(score, 1),
        label=" · ".join(parts),
        tags=specials,
        clutch=won_clutch,
        segments=[seg],
        death_tick=death_tick,
        until_death=until_death,
        until_round_end=until_round_end,
        moment_tick=best_kill_tick(kills),
    )


def _count(n: int, one: str, many: str) -> str:
    return one if n == 1 else f"{n} {many}"


def _rounds(match: MatchData) -> list[tuple[Round, list[Death]]]:
    """The rounds to look for kills in, each with the deaths to search: the knife round, then the match."""
    knife = [(match.knife_round, match.knife_deaths)] if match.knife_round else []
    return knife + [(r, match.deaths) for r in match.rounds]


def detect_knife(match: MatchData, steamid: str, opts: Options, until_death=frozenset(),
                 until_round_end=frozenset()) -> list[Highlight]:
    """One clip per round in which the player got knife kills (the zeus doesn't count)."""
    out = []
    for rnd, deaths in _rounds(match):
        round_deaths = [d for d in deaths if d.round == rnd.number]
        kills = [k for k in player_kills(round_deaths, rnd, steamid) if is_knife(k.weapon)]
        if not kills:
            continue
        hid = f"r{rnd.number}"
        death_tick, ud, anchor = _run_on(round_deaths, rnd, steamid, hid in until_death, hid in until_round_end)
        out.append(Highlight(
            id=hid, round=rnd.number, kills=kills, score=float(len(kills)),
            label=f"{round_name(rnd)} · {_count(len(kills), 'KNIFE KILL', 'KNIFE KILLS')}",
            tags=["KNIFE"], clutch=None, segments=[_segment([k.tick for k in kills], rnd, None, opts, anchor)],
            selected=True, death_tick=death_tick, until_death=ud, until_round_end=hid in until_round_end,
            moment_tick=best_kill_tick(kills),
        ))
    return out


def _bursts(match: MatchData, steamid: str) -> list[list[Shot]]:
    """The player's shots, split into bursts: shots from one gun less than BURST_GAP_S apart."""
    bursts: list[list[Shot]] = []
    for s in match.shots:
        if s.shooter != steamid:
            continue
        last = bursts[-1][-1] if bursts else None
        if last and last.weapon == s.weapon and s.tick - last.tick <= BURST_GAP_S * TICKRATE:
            bursts[-1].append(s)
        else:
            bursts.append([s])
    return bursts


def miss_weapons(match: MatchData, steamid: str) -> list[dict]:
    """The player's guns, most used first: {weapon, name, bursts, misses} for the weapon picker."""
    counts: dict[str, list[int]] = {}
    for b in _bursts(match, steamid):
        c = counts.setdefault(b[0].weapon, [0, 0])
        c[0] += 1
        c[1] += not any(s.hit for s in b)
    return [{"weapon": w, "name": weapon_name(w), "bursts": n, "misses": m}
            for w, (n, m) in sorted(counts.items(), key=lambda x: -x[1][0])]


def detect_misses(match: MatchData, steamid: str, opts: Options, until_death=frozenset(),
                  until_round_end=frozenset(), weapons=frozenset()) -> list[Highlight]:
    """The player's missed shots with the given guns (all guns if none given). A burst (a spray, a
    double tap) is one miss when none of its shots hit; one hit makes the whole burst a hit. Missed
    bursts in the same round less than MISS_GROUP_S apart share one clip."""
    groups: list[list[list[Shot]]] = []
    for b in _bursts(match, steamid):
        if (weapons and b[0].weapon not in weapons) or any(s.hit for s in b):
            continue
        last = groups[-1][-1][-1] if groups else None
        if last and last.round == b[0].round and b[0].tick - last.tick <= MISS_GROUP_S * TICKRATE:
            groups[-1].append(b)
        else:
            groups.append([b])
    rounds = {r.number: r for r in match.rounds}
    out = []
    for g in groups:
        rnd = rounds.get(g[0][0].round)
        if rnd is None or g[0][0].tick >= rnd.limit_tick:
            continue
        hid = f"m{g[0][0].tick}"
        guns = {b[0].weapon for b in g}
        what = f"{weapon_name(next(iter(guns)))} MISS" if len(guns) == 1 else "MISS"
        round_deaths = [d for d in match.deaths if d.round == rnd.number]
        death_tick, ud, anchor = _run_on(round_deaths, rnd, steamid, hid in until_death, hid in until_round_end)
        out.append(Highlight(
            id=hid, round=rnd.number, kills=[], score=float(len(g)),
            label=f"ROUND {rnd.number} · {_count(len(g), what, what + 'ES')}",
            tags=["MISS"], clutch=None,
            segments=[_segment([s.tick for b in g for s in b], rnd, None, opts, anchor)],
            selected=True, death_tick=death_tick, until_death=ud, until_round_end=hid in until_round_end,
            misses=len(g), moment_tick=g[0][0].tick,
        ))
    return out


def _death_label(d: Death, rnd: Round, steamid: str) -> str:
    killer = d.attacker and d.attacker != steamid
    if not killer:
        cause = {"planted_c4": "BOMB", "world": "FALL", "trigger_hurt": "WORLD"}.get(d.weapon, "SUICIDE")
        return f"ROUND {rnd.number} · {cause}"
    teamkill = rnd.roster.get(steamid) is not None and rnd.roster.get(d.attacker) == rnd.roster.get(steamid)
    how = [d.weapon.upper().replace("_SILENCER", "-S")] + (["HS"] if d.headshot else [])
    extra = [tag for flag, tag in SPECIAL_TAGS if getattr(d, flag)]
    who = "TEAMKILLED BY" if teamkill else "KILLED BY"
    return " · ".join([f"ROUND {rnd.number}", f"{who} {d.attacker_name} ({' · '.join(how)})", *extra])


def detect_deaths(match: MatchData, steamid: str, opts: Options) -> list[Highlight]:
    """One clip per death of the player: their own view, then the same moment from the killer's view
    (when another player, still alive, killed them). The two views overlap in time, so they're
    recorded in separate passes (see hlae.plan_passes)."""
    rounds = {r.number: r for r in match.rounds}
    no_mvp = Options(pre_s=opts.pre_s, post_s=opts.post_s, mvp_s=0)
    out = []
    for d in match.deaths:
        rnd = rounds.get(d.round)
        if d.victim != steamid or rnd is None or d.tick >= rnd.limit_tick:
            continue
        own = _segment([d.tick], rnd, None, no_mvp)
        segments = [own]
        killer_dead = any(x.victim == d.attacker and x.tick < d.tick for x in match.deaths if x.round == d.round)
        if d.attacker and d.attacker != steamid and not killer_dead:
            segments.append(Segment(own.start_tick, own.end_tick, d.attacker, d.attacker_name, "killer"))
        out.append(Highlight(
            id=f"d{d.tick}", round=rnd.number, kills=[], score=1.0, label=_death_label(d, rnd, steamid),
            tags=["DEATH"], clutch=None, segments=segments, selected=True, death_tick=d.tick,
            moment_tick=d.tick,
        ))
    return out


def utility_kinds(match: MatchData, steamid: str) -> list[dict]:
    """The kinds of grenade the player threw: {kind, name, count} for the picker, in UTILITY's order."""
    counts: dict[str, int] = {}
    for t in match.throws or []:
        if t.thrower == steamid and _throw_round(match, t):
            counts[t.kind] = counts.get(t.kind, 0) + 1
    return [{"kind": k, "name": UTILITY[k][1], "count": counts[k]} for k in UTILITY if k in counts]


def _throw_round(match: MatchData, t: Throw) -> Round | None:
    """The round a throw is recorded in, or None for one that can't be shown: the round is missing, the
    flight runs past it, or the grenade never went off (a molotov may: it burst in the air or
    landed in a smoke, and that is worth seeing)."""
    rnd = next((r for r in match.rounds if r.number == t.round), None)
    if rnd is None or not t.path or t.end_tick >= rnd.limit_tick - 1:
        return None
    return rnd if t.pop_tick is not None or t.kind == "molotov" else None


def throw_result(t: Throw, roster: dict[str, int]) -> tuple[str, bool, float]:
    """(what the grenade did, for the label; whether it was wasted; a score for the list's bar).
    Smokes and decoys have no result to measure."""
    team = roster.get(t.thrower)
    foe = lambda sid: team is not None and roster.get(sid) not in (None, team)  # noqa: E731
    if t.kind == "flash":
        blind = [(sid, s) for sid, s in t.blinded if s >= BLIND_MIN_S]
        foes = [s for sid, s in blind if foe(sid)]
        mates = sum(1 for sid, _ in blind if not foe(sid) and sid != t.thrower)
        own = any(sid == t.thrower for sid, _ in blind)
        side = [_count(mates, "1 TEAMMATE", "TEAMMATES")] * bool(mates) + ["SELF"] * own
        if foes:
            text = f"{_count(len(foes), '1 ENEMY', 'ENEMIES')} BLINDED ({max(foes):.1f} S)"
            return " + ".join([text, *side]), False, 1.0 + sum(foes)
        return ("BLINDED " + " + ".join(side) if side else "NOBODY BLINDED"), True, 0.5
    if t.kind in ("he", "molotov"):
        if t.pop_tick is None:
            return "DIDN'T BURN", True, 0.5
        dealt = sum(d for sid, d in t.damage if foe(sid))
        own = sum(d for sid, d in t.damage if not foe(sid))
        parts = [f"{dealt} DAMAGE" if dealt else "NO DAMAGE"] + [f"{own} TO TEAM"] * bool(own)
        if t.kind == "molotov" and t.burn_ticks is not None and t.burn_ticks < BURN_FULL:
            parts.append(f"PUT OUT AFTER {t.burn_ticks / TICKRATE:.1f} S")
        return " · ".join(parts), not dealt, 1.0 + dealt / 20
    return "", False, 1.0


def detect_utility(match: MatchData, steamid: str, opts: Options, kinds=frozenset()) -> list[Highlight]:
    """One clip per grenade the player threw (of the given kinds, or all): their own view until it
    leaves the hand, then a camera that follows it until it pops (camera.follow_camera) and watches
    what it did. Needs match.throws (parser.parse_throws). A clip starts later rather than overlap
    the one before it; when two grenades are in the air at once the clips do overlap, and hlae.plan_passes
    records them in separate passes."""
    out: list[Highlight] = []
    for t in match.throws or []:
        rnd = _throw_round(match, t)
        if t.thrower != steamid or rnd is None or (kinds and t.kind not in kinds):
            continue
        end = min(t.end_tick + int(opts.post_s * TICKRATE), rnd.limit_tick - 1)
        start = max(t.tick - int(opts.pre_s * TICKRATE), rnd.start_tick)
        prev = out[-1].segments[0] if out else None
        if prev and start < prev.end_tick <= t.tick - int(UTILITY_LEAD_S * TICKRATE):
            start = prev.end_tick
        result, wasted, score = throw_result(t, rnd.roster)
        name = UTILITY[t.kind][0]
        out.append(Highlight(
            id=f"u{t.tick}", round=rnd.number, kills=[], score=round(score, 1),
            label=" · ".join([f"ROUND {rnd.number}", name, *([result] if result else [])]),
            tags=[name] + ["WASTED"] * wasted, clutch=None,
            segments=[Segment(start, end, camera=follow_camera(t.path, end))], selected=True,
        ))
    return out


def detect_highlights(match: MatchData, steamid: str, opts: Options | None = None,
                      until_death: set[str] | frozenset = frozenset(),
                      until_round_end: set[str] | frozenset = frozenset(), mode: str = "best",
                      weapons: set[str] | frozenset = frozenset()) -> list[Highlight]:
    """Clips for the given mode, in match order. mode "best": every round where the player got a kill;
    the best ones have selected=True. "knife" / "misses" / "deaths" / "utility": every knife-kill round /
    missed shot (with the given guns, or all) / death / grenade thrown (of the given kinds, or all;
    weapons holds the kinds), all selected. "best" and "knife" include the knife round before the match
    ("r0"). until_death / until_round_end are highlight ids ("r3") whose clips should run on longer."""
    opts = opts or Options()
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}")
    if mode == "knife":
        return detect_knife(match, steamid, opts, until_death, until_round_end)
    if mode == "misses":
        return detect_misses(match, steamid, opts, until_death, until_round_end, weapons)
    if mode == "deaths":
        return detect_deaths(match, steamid, opts)
    if mode == "utility":
        return detect_utility(match, steamid, opts, weapons)
    candidates = [h for r, deaths in _rounds(match)
                  if (h := score_round(deaths, r, steamid, opts,
                                       f"r{r.number}" in until_death, f"r{r.number}" in until_round_end))]
    qualifying = [h for h in candidates if h.score >= opts.min_score or h.tags]
    for h in sorted(qualifying, key=lambda h: -h.score)[: opts.max_clips]:
        h.selected = True
    return candidates


def _main():
    import argparse
    import sys
    from .parser import parse_demo, parse_throws

    ap = argparse.ArgumentParser(description="Print a player's highlights from a CS2 demo.")
    ap.add_argument("demo")
    ap.add_argument("--player", help="player name or SteamID64 (omit to list players)")
    ap.add_argument("--max-clips", type=int, default=8)
    ap.add_argument("--mode", choices=list(MODES), default="best")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    match = parse_demo(args.demo)
    print(f"Map: {match.map_name}  Rounds: {len(match.rounds)}")
    if not args.player:
        for p in match.players:
            print(f"  {p.steamid}  {'T ' if p.team == T else 'CT'}  {p.name}")
        return
    q = args.player.lower()
    player = next((p for p in match.players if p.steamid == args.player or p.name.lower() == q), None)
    if not player:
        raise SystemExit(f"No player matching {args.player!r}. Run without --player to list them.")
    won, lost = match.score_for(player.steamid)
    print(f"Player: {player.name}  Score from their side: {won}-{lost}\n")
    if args.mode == "utility":
        match.throws = parse_throws(args.demo, match.rounds)
    for h in detect_highlights(match, player.steamid, Options(max_clips=args.max_clips), mode=args.mode):
        mark = "*" if h.selected else " "
        segs = ", ".join(f"{s.start_tick}-{s.end_tick}" + (f" ({s.pov_name}'s view)" if s.pov else "")
                         + (f" (camera from {s.camera[0].tick})" if s.camera else "") for s in h.segments)
        print(f" {mark} {h.score:5.1f}  {h.duration_s:5.1f}s  {h.label:<45} ticks {segs}")
    print("\n* = picked for the video")


if __name__ == "__main__":
    _main()
