"""Turns a CS2 .dem file into plain match data (players, rounds, deaths) using demoparser2."""
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from pathlib import Path

import pandas as pd
from demoparser2 import DemoParser

T, CT = 2, 3
END_MARGIN = 64  # ticks (1 s) kept free at the end of the demo
NOT_GUNS = ("knife", "bayonet", "grenade", "flashbang", "molotov", "decoy", "c4", "taser")  # weapon_fire names
KNIFE_ROUND = 0  # Round.number of the knife round; the match's rounds count from 1
HIT_WINDOW = 2  # ticks after a shot in which its player_hurt may land
_WINNER = {"T": T, "TERRORIST": T, "2": T, "CT": CT, "3": CT}


@dataclass
class Player:
    steamid: str
    name: str
    team: int  # team at the end of the demo


@dataclass
class Death:
    tick: int
    round: int
    attacker: str  # "" for world / bomb / fall damage
    attacker_name: str
    victim: str
    victim_name: str
    weapon: str
    headshot: bool = False
    wallbang: bool = False
    noscope: bool = False
    smoke: bool = False
    blind: bool = False
    airborne: bool = False


@dataclass
class Shot:
    tick: int
    round: int
    shooter: str
    weapon: str  # as in weapon_fire, e.g. "weapon_awp"
    hit: bool  # damaged a player (player_hurt from the shooter on the same tick)


@dataclass
class Throw:
    """One grenade thrown in the match, with its flight and what it did."""
    tick: int  # when it left the hand (weapon_fire)
    round: int
    thrower: str
    kind: str  # THROW_KINDS: "smoke", "flash", "he", "molotov" (also the incendiary) or "decoy"
    path: list[tuple[int, float, float, float]]  # (tick, x, y, z) on every tick of the flight, until it pops
    pop_tick: int | None  # when it went off (the smoke blooms, the fire starts); None = it never did
    blinded: list[tuple[str, float]] = field(default_factory=list)  # flash: (steamid, seconds blind)
    damage: list[tuple[str, int]] = field(default_factory=list)  # HE, fire: (victim steamid, health lost)
    burn_ticks: int | None = None  # molotov: how long the fire lasted

    @property
    def end_tick(self) -> int:
        """When the flight is over: the pop, or the last tick it was seen."""
        return self.pop_tick if self.pop_tick is not None else self.path[-1][0]


@dataclass
class Round:
    number: int
    start_tick: int  # freeze time ended
    end_tick: int  # round_end event (or the limit if the demo was cut)
    limit_tick: int  # next round's start; nothing after this belongs to the round
    winner: int | None  # T, CT or None
    roster: dict[str, int] = field(default_factory=dict)  # steamid -> team, alive at start


@dataclass
class MatchData:
    map_name: str
    players: list[Player]
    rounds: list[Round]
    deaths: list[Death]
    demo_version: int | None = None  # CS2 version the demo was recorded on, e.g. 14193
    shots: list[Shot] = field(default_factory=list)  # gun shots (is_gun), in tick order
    # The knife round for sides (FACEIT, xPlay), numbered KNIFE_ROUND. Kept apart from rounds and deaths
    # because it isn't part of the match: it doesn't count for the score, K-D or round numbers.
    knife_round: Round | None = None
    knife_deaths: list[Death] = field(default_factory=list)
    # Grenade throws, in tick order. Read only when the utility mode asks (parse_throws, a few more
    # seconds), so None = not read yet.
    throws: list[Throw] | None = None

    def player(self, steamid: str) -> Player | None:
        return next((p for p in self.players if p.steamid == steamid), None)

    def roster_of(self, number: int) -> dict[str, int]:
        """steamid -> team in the given round (KNIFE_ROUND for the knife round); {} if there's no such round."""
        rounds = [*self.rounds, self.knife_round] if self.knife_round else self.rounds
        return next((r.roster for r in rounds if r.number == number), {})

    def score_for(self, steamid: str) -> tuple[int, int]:
        """(rounds won, rounds lost) from this player's side of the match."""
        won = lost = 0
        for r in self.rounds:
            team = r.roster.get(steamid)
            if team is None or r.winner is None:
                continue
            if r.winner == team:
                won += 1
            else:
                lost += 1
        return won, lost

    def kd_for(self, steamid: str) -> tuple[int, int]:
        """(kills, deaths) as on the scoreboard: kills leave out suicides and teamkills."""
        rosters = {r.number: r.roster for r in self.rounds}
        kills = deaths = 0
        for d in self.deaths:
            if d.victim == steamid:
                deaths += 1
            elif d.attacker == steamid:
                roster = rosters.get(d.round, {})
                if steamid not in roster or roster.get(d.victim) != roster[steamid]:
                    kills += 1
        return kills, deaths


def _sid(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)) or v is pd.NA:
        return ""
    s = str(v)
    return "" if s in ("0", "nan", "<NA>") else s


def _str(v) -> str:
    return "" if v is None or v is pd.NA or (isinstance(v, float) and pd.isna(v)) else str(v)


def _bool(v) -> bool:
    try:
        return bool(v) and not pd.isna(v)
    except (TypeError, ValueError):
        return bool(v)


def _match_start_tick(parser: DemoParser, events: set[str]) -> int:
    # FACEIT/ESEA demos include knife rounds and warmup before the real match;
    # the last "match start" announcement marks the real first round.
    for name in ("round_announce_match_start", "begin_new_match"):
        if name in events:
            ticks = parser.parse_event(name)["tick"].tolist()
            if ticks:
                return int(max(ticks))
    return 0


def _last_tick(parser: DemoParser) -> int:
    """Last tick with player data, i.e. where playback ends (the header doesn't say)."""
    try:
        ticks = parser.parse_ticks(["game_time"])["tick"]
    except Exception:
        return 0
    return int(ticks.max()) if len(ticks) else 0


def is_gun(weapon: str) -> bool:
    return weapon.startswith("weapon_") and not any(w in weapon for w in NOT_GUNS)


def is_knife(weapon: str) -> bool:
    """player_death weapon names: "knife", "knife_t", "knife_karambit", "bayonet"…"""
    return weapon.startswith("knife") or weapon == "bayonet"


def _death(r, number: int) -> Death:
    """A player_death row as a Death in the given round."""
    return Death(
        tick=int(r.tick),
        round=number,
        attacker=_sid(getattr(r, "attacker_steamid", None)),
        attacker_name=_str(getattr(r, "attacker_name", "")),
        victim=_sid(getattr(r, "user_steamid", None)),
        victim_name=_str(getattr(r, "user_name", "")),
        weapon=_str(getattr(r, "weapon", "")),
        headshot=_bool(getattr(r, "headshot", False)),
        wallbang=int(getattr(r, "penetrated", 0) or 0) > 0,
        noscope=_bool(getattr(r, "noscope", False)),
        smoke=_bool(getattr(r, "thrusmoke", False)),
        blind=_bool(getattr(r, "attackerblind", False)),
        airborne=_bool(getattr(r, "attackerinair", False)),
    )


def find_knife_round(freeze_ends: list[int], round_starts: list[int], round_ends: list[tuple[int, str]],
                     deaths: list[Death], match_start: int) -> tuple[Round, list[Death]] | None:
    """The knife round played for sides before the match, with its deaths, or None. It's the last round
    before match_start that was played to its end with knife kills and nothing else (falls aside), which
    leaves out warmup. freeze_ends are those outside warmup; every list is in tick order."""
    for start in reversed([t for t in freeze_ends if t < match_start]):
        end, winner = next(((t, w) for t, w in round_ends if start < t < match_start), (None, None))
        if end is None:
            continue
        died = [d for d in deaths if start < d.tick <= end]
        kills = [d for d in died if d.attacker and d.weapon != "world"]
        if kills and all(is_knife(d.weapon) for d in kills):
            # the warmup or restart after it begins with a round_start
            limit = next((t for t in round_starts if t > end), match_start)
            return Round(KNIFE_ROUND, start, end, min(limit, match_start), _WINNER.get(winner)), died
    return None


def _parse_shots(parser: DemoParser, starts: list[int]) -> list[Shot]:
    """Gun shots in the real match, each marked hit or miss. A hit's player_hurt lands on the shot's
    tick; HIT_WINDOW allows for a tick or two of slack. Any damage by the shooter counts, because
    player_hurt names some guns differently from weapon_fire (e.g. hkp2000 vs usp_silencer)."""
    try:
        fire = parser.parse_event("weapon_fire")
        hurt = parser.parse_event("player_hurt")
    except Exception:
        return []
    if not len(fire):
        return []
    hits = {(_sid(r.attacker_steamid), int(r.tick)) for r in hurt.itertuples()} if len(hurt) else set()
    shots = []
    for r in fire[fire["weapon"].map(lambda w: is_gun(_str(w)))].itertuples():
        tick, shooter = int(r.tick), _sid(r.user_steamid)
        idx = bisect_right(starts, tick) - 1
        if idx < 0 or not shooter:
            continue  # before the real match (warmup, knife round)
        hit = any((shooter, t) in hits for t in range(tick, tick + HIT_WINDOW + 1))
        shots.append(Shot(tick, idx + 1, shooter, r.weapon, hit))
    shots.sort(key=lambda s: s.tick)
    return shots


THROW_KINDS = {  # projectile class in parse_grenades -> (kind, the event that says it went off)
    "CSmokeGrenadeProjectile": ("smoke", "smokegrenade_detonate"),
    "CFlashbangProjectile": ("flash", "flashbang_detonate"),
    "CHEGrenadeProjectile": ("he", "hegrenade_detonate"),
    "CMolotovProjectile": ("molotov", "inferno_startburn"),
    "CDecoyProjectile": ("decoy", "decoy_started"),
}
FLIGHT_GAP = 8  # ticks without data that end a flight (entity ids are used again by later grenades)
THROW_LEAD = 64  # a flight starts at most this many ticks after its weapon_fire
BURN_MATCH = 6  # a molotov's fire starts within this many ticks of its flight ending
FIRE_WEAPONS = ("inferno", "molotov", "incgrenade")  # player_hurt weapon names for fire damage


def _events(parser: DemoParser, names: list[str]) -> dict[str, list]:
    """name -> rows of that event, read in one pass over the demo. Events the demo doesn't have give []."""
    try:
        found = dict(parser.parse_events(names))
    except Exception:
        found = {}
    return {n: list(found[n].itertuples()) if isinstance(found.get(n), pd.DataFrame) else [] for n in names}


def _flights(grenades: pd.DataFrame) -> list[tuple[str, int, str, list[tuple[int, float, float, float]]]]:
    """(projectile class, entity id, thrower, [(tick, x, y, z)]) for every grenade in the air, from
    parse_grenades(). An entity id is used again by later grenades, so a gap in the ticks, another
    thrower or another class starts a new flight."""
    df = grenades[grenades["grenade_type"].isin(list(THROW_KINDS)) & grenades["x"].notna()]
    df = df.sort_values(["grenade_entity_id", "tick"])
    out, cur, key, last = [], [], None, 0
    for cls, eid, x, y, z, tick, sid in zip(df["grenade_type"], df["grenade_entity_id"], df["x"], df["y"],
                                            df["z"], df["tick"], df["steamid"]):
        k = (cls, int(eid), _sid(sid))
        if k != key or tick - last > FLIGHT_GAP:
            if cur:
                out.append((*key, cur))
            cur, key = [], k
        if not cur or tick > last:
            cur.append((int(tick), float(x), float(y), float(z)))
        last = int(tick)
    if cur:
        out.append((*key, cur))
    return out


def parse_throws(path: str | Path, rounds: list[Round]) -> list[Throw]:
    """Every grenade thrown while a round was live: its flight path tick by tick, when it went off,
    and what it did (who a flash blinded and for how long, the damage of an HE or a fire). [] if the
    demo's grenade data can't be read."""
    parser = DemoParser(str(path))
    try:
        flights = _flights(parser.parse_grenades())
    except Exception:
        return []
    pop_events = [ev for _, ev in THROW_KINDS.values()]
    ev = _events(parser, ["weapon_fire", "inferno_expire", "player_blind", "player_hurt", *pop_events])
    fires: dict[str, list[int]] = {}  # thrower -> ticks they let go of a grenade
    for r in ev["weapon_fire"]:
        if any(w in _str(r.weapon) for w in ("grenade", "flashbang", "molotov", "decoy")):
            fires.setdefault(_sid(r.user_steamid), []).append(int(r.tick))
    pops = {name: ev[name] for name in pop_events}
    burn_ends = {int(r.entityid): int(r.tick) for r in ev["inferno_expire"]}
    blinds = ev["player_blind"]
    hurts = [r for r in ev["player_hurt"] if _str(r.weapon) in ("hegrenade", *FIRE_WEAPONS)]
    starts = [r.start_tick for r in rounds]

    throws = []
    for cls, eid, thrower, pts in sorted(flights, key=lambda f: f[3][0][0]):
        kind, event = THROW_KINDS[cls]
        first, last = pts[0][0], pts[-1][0]
        idx = bisect_right(starts, first) - 1
        if idx < 0 or first > rounds[idx].end_tick or not thrower:
            continue  # warmup, the knife round, or thrown around after the round ended
        fired = [t for t in fires.get(thrower, []) if first - THROW_LEAD <= t <= first]
        throw = Throw(max(fired, default=first), rounds[idx].number, thrower, kind, pts, None)
        if kind == "molotov":  # the fire is another entity: it starts where and when the bottle breaks
            burn = min((r for r in pops[event] if _sid(r.user_steamid) == thrower
                        and abs(int(r.tick) - last - 1) <= BURN_MATCH), key=lambda r: abs(int(r.tick) - last), default=None)
            if burn is not None:
                throw.pop_tick = int(burn.tick)
                end = burn_ends.get(int(burn.entityid), 0)
                throw.burn_ticks = end - throw.pop_tick if end > throw.pop_tick else None
                until = end if end > throw.pop_tick else rounds[idx].limit_tick
                throw.damage = _damage(hurts, thrower, FIRE_WEAPONS, throw.pop_tick, until)
        else:
            throw.pop_tick = next((int(r.tick) for r in pops[event]
                                   if int(r.entityid) == eid and first <= int(r.tick) <= last + FLIGHT_GAP), None)
            if throw.pop_tick is not None:
                throw.path = [p for p in pts if p[0] <= throw.pop_tick]  # smokes and HEs stay around after the pop
                if kind == "flash":
                    throw.blinded = [(_sid(r.user_steamid), float(r.blind_duration)) for r in blinds
                                     if int(r.entityid) == eid and abs(int(r.tick) - throw.pop_tick) <= HIT_WINDOW]
                elif kind == "he":
                    throw.damage = _damage(hurts, thrower, ("hegrenade",), throw.pop_tick, throw.pop_tick + HIT_WINDOW)
        throws.append(throw)
    throws.sort(key=lambda t: t.tick)
    return throws


def _damage(hurts: list, attacker: str, weapons: tuple, start: int, end: int) -> list[tuple[str, int]]:
    """(victim, health lost) per victim, for the attacker's player_hurt rows with these weapons in [start, end]."""
    total: dict[str, int] = {}
    for r in hurts:
        if _sid(r.attacker_steamid) == attacker and _str(r.weapon) in weapons and start <= int(r.tick) <= end:
            victim = _sid(r.user_steamid)
            total[victim] = total.get(victim, 0) + int(r.dmg_health)
    return list(total.items())


SOURCES = (("faceit", "FACEIT"), ("xplay", "xPlay"), ("valve", "Valve MM"))  # server_name part -> label


def source_of(server_name: str | None) -> str:
    s = (server_name or "").lower()
    return next((label for key, label in SOURCES if key in s), "Other")


def demo_summary(path: str | Path) -> dict:
    """What the demo list shows, in about a second (parse_demo takes several):
    {map, score: [T rounds, CT rounds] at the end or None, source, patch}."""
    parser = DemoParser(str(path))
    header = parser.parse_header()
    score = None
    try:
        df = parser.parse_ticks(["team_rounds_total", "team_num"])
        last = df[df["tick"] == df["tick"].max()]
        teams = {int(r.team_num): int(r.team_rounds_total) for r in last.itertuples()
                 if pd.notna(r.team_num) and pd.notna(r.team_rounds_total) and int(r.team_num) in (T, CT)}
        if len(teams) == 2:
            score = [teams[T], teams[CT]]
    except Exception:
        pass
    version = str(header.get("patch_version", ""))
    return {"map": header.get("map_name", "unknown"), "score": score,
            "source": source_of(header.get("server_name")), "patch": int(version) if version.isdigit() else None}


def parse_voice_ticks(path: str | Path) -> dict[str, list[int]]:
    """steamid -> sorted ticks of that player's voice packets (one Opus packet per 20 ms of speech).
    {} when the demo has no voice data or it can't be read."""
    try:
        packets = DemoParser(str(path)).parse_voice()
    except Exception:
        return {}
    out: dict[str, list[int]] = {}
    for p in packets:
        sid = _sid(p.get("steamid"))
        if sid:
            out.setdefault(sid, []).append(int(p["tick"]))
    for ticks in out.values():
        ticks.sort()
    return out


def parse_demo(path: str | Path) -> MatchData:
    parser = DemoParser(str(path))
    header = parser.parse_header()
    events = set(parser.list_game_events())
    match_start = _match_start_tick(parser, events)

    freeze = parser.parse_event("round_freeze_end", other=["is_warmup_period"])
    freeze = freeze[~freeze["is_warmup_period"].fillna(False).astype(bool)]
    freeze_ends = sorted(set(int(t) for t in freeze["tick"]))
    starts = [t for t in freeze_ends if t >= match_start]

    # round_end is not always in list_game_events() but parses fine
    try:
        ends = parser.parse_event("round_end")
    except Exception:
        ends = pd.DataFrame(columns=["tick", "winner"])
    end_rows = sorted((int(r.tick), _str(r.winner).upper()) for r in ends.itertuples() if int(r.tick) > 0)

    deaths_df = parser.parse_event("player_death")
    last_tick = _last_tick(parser) or (int(deaths_df["tick"].max()) if len(deaths_df) else 0)

    all_deaths = sorted((_death(r, KNIFE_ROUND) for r in deaths_df.itertuples()), key=lambda d: d.tick)

    # like round_end, round_start parses even when list_game_events() leaves it out
    try:
        round_starts = sorted(int(t) for t in parser.parse_event("round_start")["tick"])
    except Exception:
        round_starts = []
    knife_round, knife_deaths = find_knife_round(freeze_ends, round_starts, end_rows, all_deaths,
                                                 match_start) or (None, [])

    roster_ticks = ([knife_round.start_tick] if knife_round else []) + starts
    rosters: dict[int, dict[str, int]] = {t: {} for t in roster_ticks}
    if roster_ticks:
        alive = parser.parse_ticks(["is_alive", "team_num"], ticks=roster_ticks)
        for r in alive.itertuples():
            if _bool(r.is_alive) and int(r.team_num) in (T, CT):
                rosters.setdefault(int(r.tick), {})[_sid(r.steamid)] = int(r.team_num)

    if knife_round:
        knife_round.roster = rosters[knife_round.start_tick]

    rounds: list[Round] = []
    for i, start in enumerate(starts):
        # The last round ends with the demo, which often stops a few seconds after round end. Leave a
        # second of margin: commands scheduled after the demo's last tick never run, so the
        # recording wouldn't stop and CS2 wouldn't quit.
        limit = starts[i + 1] if i + 1 < len(starts) else max(last_tick - END_MARGIN, start + 1)
        end_tick, winner = limit, None
        for tick, w in end_rows:
            if start < tick <= limit:
                end_tick, winner = tick, _WINNER.get(w)
                break
        rounds.append(Round(i + 1, start, end_tick, limit, winner, rosters.get(start, {})))

    deaths: list[Death] = []
    for d in all_deaths:
        idx = bisect_right(starts, d.tick) - 1
        if idx >= 0:  # not before the real match (warmup, knife round)
            deaths.append(replace(d, round=idx + 1))

    players = []
    for r in parser.parse_player_info().itertuples():
        sid = _sid(r.steamid)
        if sid:
            players.append(Player(sid, _str(r.name), int(r.team_number) if not pd.isna(r.team_number) else 0))
    players.sort(key=lambda p: (p.team, p.name.lower()))

    version = str(header.get("patch_version", ""))
    return MatchData(header.get("map_name", "unknown"), players, rounds, deaths,
                     int(version) if version.isdigit() else None, _parse_shots(parser, starts),
                     knife_round, knife_deaths)
