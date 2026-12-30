import pandas as pd

from app.parser import FLIGHT_GAP, Throw, _flights


def rows(cls, eid, sid, ticks, x0=0.0):
    return [{"grenade_type": cls, "grenade_entity_id": eid, "x": x0 + i, "y": 0.0, "z": 0.0, "tick": t,
             "steamid": sid, "name": "p"} for i, t in enumerate(ticks)]


def test_flights_split_reused_entity_ids_and_skip_grenades_in_hand():
    df = pd.DataFrame(
        rows("CFlashbangProjectile", 67, 111, range(100, 110))
        + rows("CFlashbangProjectile", 67, 111, range(110 + FLIGHT_GAP + 1, 130))  # the same id, a later flash
        + rows("CSmokeGrenadeProjectile", 67, 222, range(500, 505), x0=50.0)  # and later still, someone's smoke
        + [{"grenade_type": "CFlashbang", "grenade_entity_id": 9, "x": None, "y": None, "z": None, "tick": 100,
            "steamid": 111, "name": "p"}]  # a grenade in someone's hand: no position
    )
    flights = sorted(_flights(df), key=lambda f: f[3][0][0])
    assert [(cls, eid, sid, f[0][0], f[-1][0]) for cls, eid, sid, f in flights] == [
        ("CFlashbangProjectile", 67, "111", 100, 109),
        ("CFlashbangProjectile", 67, "111", 110 + FLIGHT_GAP + 1, 129),
        ("CSmokeGrenadeProjectile", 67, "222", 500, 504),
    ]
    assert flights[2][3][0] == (500, 50.0, 0.0, 0.0)


def test_a_throw_ends_when_it_pops_or_when_it_was_last_seen():
    path = [(100, 0.0, 0.0, 0.0), (101, 1.0, 0.0, 0.0)]
    assert Throw(95, 1, "me", "flash", path, 140).end_tick == 140
    assert Throw(95, 1, "me", "molotov", path, None).end_tick == 101
