"""The camera that follows a thrown grenade (utility mode). Pure math over a flight path: no I/O.

The camera trails the grenade along the grenade's own path, like a wagon behind an engine. The path
is the only place known to be free of walls (the demo has no map geometry), so the camera never has
to guess where it can go. After the grenade pops, the camera backs off along the same path to watch
what it did. hlae.py turns the keyframes into an HLAE camera path.
"""
from bisect import bisect_right
from dataclasses import dataclass
from math import atan2, degrees, dist, hypot

from .config import TICKRATE

FOLLOW_DIST = 110.0  # units the camera stays behind the grenade, measured along the path
FOLLOW_UP = 20.0  # and above the path, so it looks slightly down on the grenade
LOOK_AHEAD = 60.0  # the camera aims this far ahead of the grenade, in its direction of travel
WATCH_DIST = 330.0  # after the pop the camera backs off to this far from it (a smoke is 144 units wide)…
WATCH_S = 1.0  # …over this long…
WATCH_UP = 30.0  # …and rises this much more, towards eye level
WATCH_BACK = 700.0  # it goes back along at most this much of the path to find its watching spot
# The watching spot must see the pop. The straight line between the two is taken to be clear when the
# grenade's path stays this close to it: a bounce off a wall keeps both on the wall's open side, a
# trip round a corner doesn't.
WATCH_CLEAR = 80.0
KEY_STEP = 4  # ticks between keyframes; HLAE interpolates the frames in between
SMOOTH = 6  # camera positions are averaged over this many ticks each way, to round off bounces
LOOK_SMOOTH = 10  # and the aim over this many: a grenade bouncing back past the camera is a pan, not a snap
MAX_TURN = 420.0  # degrees per second the camera turns at most, so a bounce straight back is a half-second pan
MAX_TILT = 240.0  # and tilts up or down at most
MAX_PITCH = 68.0  # it never looks steeper than this: straight up or down, the picture spins round its centre
STEEP = 0.3  # an aim with less than this much of it level is too steep to take a compass direction from
TAIL = 16  # keyframes go on this many ticks past the end, so the path never runs out mid-recording
MIN_FLIGHT = 8.0  # units; a grenade that moved less (dropped at the feet) isn't followed

Point = tuple[float, float, float]


@dataclass
class CamKey:
    """One keyframe: where the camera is and where it looks (Source angles: pitch down is positive)."""
    tick: int
    x: float
    y: float
    z: float
    pitch: float
    yaw: float


def _lerp(a: Point, b: Point, f: float) -> Point:
    return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f


def _off_line(p: Point, a: Point, b: Point) -> float:
    """Distance from p to the line segment a-b."""
    ab = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    n = ab[0] ** 2 + ab[1] ** 2 + ab[2] ** 2
    f = max(0.0, min(1.0, sum((p[k] - a[k]) * ab[k] for k in range(3)) / n)) if n else 0.0
    return dist(p, _lerp(a, b, f))


def _watch_behind(pos: list[Point], arc: list[float]) -> float:
    """How far back along the path the camera goes after the pop, to watch what the grenade does: the
    point nearest to WATCH_DIST away from the pop, in a straight line, that still sees it (WATCH_CLEAR).
    Never closer than it already is."""
    total, end = arc[-1], pos[-1]
    best, best_far = min(FOLLOW_DIST, total), 0.0
    far_off = 0.0  # how far the path from pos[i] to the end strays from the straight line, at least
    for i in range(len(pos) - 2, -1, -1):
        behind = total - arc[i]
        if behind > WATCH_BACK:
            break
        far = dist(pos[i], end)
        # checking every 4th point of the stretch is plenty: they're a few units apart
        far_off = max((_off_line(pos[j], pos[i], end) for j in range(i + 1, len(pos) - 1, 4)), default=0.0)
        if far_off <= WATCH_CLEAR and behind >= best and min(far, WATCH_DIST) > best_far:
            best, best_far = behind, min(far, WATCH_DIST)
    return best


def follow_camera(path: list[tuple[int, float, float, float]], end_tick: int) -> list[CamKey] | None:
    """Keyframes from the first tick of path (the grenade's flight, one (tick, x, y, z) per tick, ending
    when it pops) until TAIL ticks after end_tick. None if there's no flight to follow."""
    if len(path) < 2:
        return None
    ticks = [p[0] for p in path]
    pos: list[Point] = [(p[1], p[2], p[3]) for p in path]
    arc = [0.0]  # distance flown up to each point
    for a, b in zip(pos, pos[1:]):
        arc.append(arc[-1] + dist(a, b))
    total = arc[-1]
    if total < MIN_FLIGHT:
        return None

    def at(s: float) -> Point:
        """The point of the path after flying s units."""
        s = min(max(s, 0.0), total)
        i = min(bisect_right(arc, s) - 1, len(pos) - 2)
        step = arc[i + 1] - arc[i]
        return _lerp(pos[i], pos[i + 1], (s - arc[i]) / step if step > 0 else 0.0)

    first, popped, last = ticks[0], ticks[-1], max(end_tick, ticks[-1]) + TAIL
    back = _watch_behind(pos, arc)
    cams: list[Point] = []
    nades: list[Point] = []
    for tick in range(first, last + 1):
        if tick <= popped:
            i = bisect_right(ticks, tick) - 1
            flown, behind, up = arc[i], FOLLOW_DIST, FOLLOW_UP
        else:  # ease back (and up) to the watching spot
            f = min(1.0, (tick - popped) / (WATCH_S * TICKRATE))
            f = f * f * (3 - 2 * f)
            i, flown, behind, up = len(pos) - 1, total, FOLLOW_DIST + (back - FOLLOW_DIST) * f, FOLLOW_UP + WATCH_UP * f
        c = at(flown - behind)
        cams.append((c[0], c[1], c[2] + up))
        nades.append(pos[i])

    def mean(points: list[Point], k: int, n: int) -> Point:
        part = points[max(0, k - n): k + n + 1]
        return (sum(p[0] for p in part) / len(part), sum(p[1] for p in part) / len(part),
                sum(p[2] for p in part) / len(part))

    cams = [mean(cams, k, SMOOTH) for k in range(len(cams))]
    aims: list[Point] = []  # unit vectors: where the camera would look on each tick
    for k, (cam, nade) in enumerate(zip(cams, nades)):
        ahead = nades[min(k + 4, len(nades) - 1)]
        dx, dy, dz = ahead[0] - nade[0], ahead[1] - nade[1], ahead[2] - nade[2]
        speed = hypot(dx, dy, dz)
        lead = LOOK_AHEAD / speed if speed > 1.0 else 0.0  # nothing to lead once it has stopped
        look = (nade[0] + dx * lead - cam[0], nade[1] + dy * lead - cam[1], nade[2] + dz * lead - cam[2])
        n = hypot(*look)
        aims.append((look[0] / n, look[1] / n, look[2] / n) if n > 1.0 else (aims[-1] if aims else (1.0, 0.0, 0.0)))

    # Aim to angles, tick by tick, turning no faster than MAX_TURN / MAX_TILT.
    angles: list[tuple[float, float]] = []
    pitch = yaw = None
    for k in range(len(cams)):
        lx, ly, lz = mean(aims, k, LOOK_SMOOTH)
        level = hypot(lx, ly)
        want_pitch = max(-MAX_PITCH, min(MAX_PITCH, -degrees(atan2(lz, level)))) if hypot(level, lz) > 1e-6 else pitch or 0.0
        steep = level < STEEP * hypot(level, lz) or level < 1e-6
        want_yaw = yaw if steep and yaw is not None else degrees(atan2(ly, lx)) if level > 1e-6 else 0.0
        if yaw is None:
            pitch, yaw = want_pitch, want_yaw
        else:
            turn = (want_yaw - yaw + 180.0) % 360.0 - 180.0  # the short way round
            yaw += max(-MAX_TURN / TICKRATE, min(MAX_TURN / TICKRATE, turn))
            pitch += max(-MAX_TILT / TICKRATE, min(MAX_TILT / TICKRATE, want_pitch - pitch))
        angles.append((pitch, (yaw + 180.0) % 360.0 - 180.0))

    return [CamKey(first + k, round(cams[k][0], 2), round(cams[k][1], 2), round(cams[k][2], 2),
                   round(angles[k][0], 2), round(angles[k][1], 2))
            for k in sorted({*range(0, len(cams), KEY_STEP), len(cams) - 1})]
