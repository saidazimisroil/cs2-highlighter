from math import atan2, degrees, dist

from app.camera import (FOLLOW_DIST, FOLLOW_UP, KEY_STEP, MAX_PITCH, MAX_TURN, TAIL, WATCH_CLEAR, WATCH_DIST, WATCH_UP,
                        _off_line, _watch_behind, follow_camera)
from app.config import TICKRATE as S


def flight(points, start=1000):
    """A flight path through the given points, one per tick."""
    return [(start + i, *p) for i, p in enumerate(points)]


def straight(n=200, step=10.0):
    """n ticks along +x at step units a tick, at height 100."""
    return flight([(i * step, 0.0, 100.0) for i in range(n)])


def test_trails_the_grenade_along_its_path_and_looks_at_it():
    path = straight()
    keys = follow_camera(path, path[-1][0] + 2 * S)
    assert [k.tick for k in keys[:3]] == [1000, 1000 + KEY_STEP, 1000 + 2 * KEY_STEP]
    assert keys[-1].tick == path[-1][0] + 2 * S + TAIL  # the path outlasts the recording
    mid = next(k for k in keys if k.tick == 1100)  # the grenade is at x = 1000 here
    assert abs((1000 - mid.x) - FOLLOW_DIST) < 1 and mid.y == 0 and abs(mid.z - 100 - FOLLOW_UP) < 0.01
    assert abs(mid.yaw) < 0.01 and 0 < mid.pitch < 15  # facing +x, slightly down on the grenade


def test_starts_where_the_grenade_starts_facing_the_way_it_flies():
    path = flight([(0.0, i * 12.0, 64.0) for i in range(120)])  # thrown along +y
    first = follow_camera(path, path[-1][0])[0]
    assert (first.tick, first.x) == (1000, 0) and first.y < 12 * 7  # still at the hand (smoothed a little)
    assert abs(first.yaw - 90) < 1


def test_backs_off_after_the_pop_and_keeps_looking_at_it():
    path = straight()
    pop = path[-1]
    keys = follow_camera(path, pop[0] + 2 * S)
    last = keys[-1]
    assert abs((pop[1] - last.x) - WATCH_DIST) < 1  # a straight flight: all the way back
    assert abs(last.z - (100 + FOLLOW_UP + WATCH_UP)) < 0.01
    want_pitch = -degrees(atan2(pop[3] - last.z, pop[1] - last.x))
    assert abs(last.yaw) < 0.01 and abs(last.pitch - want_pitch) < 0.5
    before = [k for k in keys if k.tick <= pop[0]][-1]  # the last keyframe of the flight
    grenade_x = (before.tick - path[0][0]) * 10.0
    assert grenade_x - before.x < FOLLOW_DIST + 10  # it only backs off once the grenade has popped


def test_watching_spot_stays_where_it_can_see_the_pop():
    # 600 units along +x, then round a corner and 300 along +y
    corner = [(i * 10.0, 0.0, 0.0) for i in range(60)] + [(600.0, i * 10.0, 0.0) for i in range(31)]
    pos = corner
    arc = [0.0]
    for a, b in zip(pos, pos[1:]):
        arc.append(arc[-1] + dist(a, b))
    behind = _watch_behind(pos, arc)
    spot = next(p for p, a in zip(pos, arc) if arc[-1] - a <= behind)
    assert spot[0] > 600 - 200  # not back down the first leg, where the corner would hide the pop
    assert all(_off_line(p, spot, pos[-1]) <= WATCH_CLEAR for p, a in zip(pos, arc) if arc[-1] - a <= behind)
    # a grenade that bounces straight back off a wall can be watched from far down its way in
    bounce = [(i * 10.0, 0.0, 0.0) for i in range(60)] + [(600.0 - i * 10.0, 0.0, 0.0) for i in range(1, 6)]
    arc = [0.0]
    for a, b in zip(bounce, bounce[1:]):
        arc.append(arc[-1] + dist(a, b))
    assert _watch_behind(bounce, arc) > 300


def test_never_snaps_round_or_looks_straight_down():
    # thrown at a wall 300 units away, bounces straight back past the camera and drops
    path = flight([(i * 15.0, 0.0, 100.0) for i in range(20)] + [(300.0 - i * 15.0, 0.0, 100.0 - i * 4.0) for i in range(1, 25)])
    keys = follow_camera(path, path[-1][0] + S)
    for a, b in zip(keys, keys[1:]):
        turn = abs((b.yaw - a.yaw + 180) % 360 - 180)
        assert turn <= MAX_TURN * (b.tick - a.tick) / S + 0.02
        assert abs(b.pitch) <= MAX_PITCH + 0.01
    assert abs(abs(keys[-1].yaw) - 180) < 1  # it did turn round to follow the grenade back


def test_nothing_to_follow():
    assert follow_camera([], 0) is None
    assert follow_camera([(1000, 0.0, 0.0, 0.0)], 1000) is None
    assert follow_camera(flight([(0.0, 0.0, i * 0.01) for i in range(50)]), 1100) is None  # dropped at the feet
