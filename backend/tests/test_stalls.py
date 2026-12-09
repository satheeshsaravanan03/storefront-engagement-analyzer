"""Tests for stalls.py: open stalls with no door (browsed / glanced / passed by, staff, split tracks)."""
import pytest

import stalls

FPS, STRIDE = 12.0, 1
W, H = 1000, 1000
STALL = {"kind": "stall", "name": "Clothes", "area": [[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]]}
STAFF = {"kind": "staff", "name": "", "area": [[0.6, 0.6], [0.9, 0.6], [0.9, 0.9], [0.6, 0.9]]}
SIZE = 60   # box size in pixels (overhead view: max of width and height)


def box(fid, cx, cy):
    return (fid, cx - SIZE / 2, cy - SIZE / 2, cx + SIZE / 2, cy + SIZE / 2)


def stand(fid0, sec, cx, cy):
    return [box(fid0 + i, cx, cy) for i in range(int(sec * FPS))]


def walk(fid0, sec, p0, p1):
    n = int(sec * FPS)
    return [box(fid0 + i, p0[0] + (p1[0] - p0[0]) * i / n, p0[1] + (p1[1] - p0[1]) * i / n) for i in range(n)]


def run(tracks, zones=(STALL,), browse=2.0, last=None):
    last = last if last is not None else max(o[0] for obs in tracks.values() for o in obs)
    return stalls.analyze(tracks, stalls.parse_zones(list(zones)), W, H, FPS, STRIDE, last, browse, "above")


# ── marks ──
def test_zones_are_checked_and_named():
    z = stalls.parse_zones([STALL, STAFF, {"kind": "ignore", "area": STAFF["area"]}])
    assert [q["id"] for q in z] == ["S1", "T1", "I1"]
    assert z[1]["name"] == "Staff area 1" and z[2]["name"] == "Ignore area 1"


@pytest.mark.parametrize("bad", [
    [],                                                        # nothing
    [STAFF],                                                   # no stall
    [{**STALL, "area": [[0.1, 0.1], [0.2, 0.1]]}],             # two points
    [{**STALL, "area": [[0.1, 0.1], [0.4, 0.4], [0.4, 0.1], [0.1, 0.4]]}],   # crosses itself
    [STALL, {**STALL}],                                        # two stalls with one name
    [{**STALL, "kind": "door"}],                               # unknown kind
    [{**STALL, "area": [[0.1, 0.1], [1.4, 0.1], [0.4, 0.4]]}],  # outside the frame
])
def test_bad_zones_are_refused(bad):
    with pytest.raises(ValueError):
        stalls.parse_zones(bad)


# ── one person ──
def test_standing_at_the_stall_is_browsing():
    res = run({1: walk(0, 1, (50, 250), (250, 250)) + stand(12, 5, 250, 250) + walk(72, 1, (250, 250), (250, 600))})
    [e] = res["events"]
    assert e["event"] == "browse" and e["stall"] == "Clothes" and e["label"] == "V001"
    assert 4.5 <= e["still_s"] <= 6.5
    row = res["metrics"]["stalls"][0]
    assert (row["browsed"], row["glanced"], row["passed"]) == (1, 0, 0)
    assert row["stop_rate"] == 1.0


def test_walking_through_is_passing_by():
    res = run({1: walk(0, 2, (50, 250), (600, 250))})
    [e] = res["events"]
    assert e["event"] == "pass"
    assert res["metrics"]["stalls"][0]["passed"] == 1


def test_a_short_stop_is_a_glance():
    res = run({1: walk(0, 1, (50, 250), (200, 250)) + stand(12, 1.2, 200, 250) + walk(27, 1, (200, 250), (600, 250))})
    assert [e["event"] for e in res["events"]] == ["glance"]


def test_the_browse_setting_decides():
    tracks = {1: stand(0, 3, 250, 250) + walk(36, 1, (250, 250), (600, 600))}
    assert run(tracks, browse=2.0)["events"][0]["event"] == "browse"
    assert run(tracks, browse=5.0)["events"][0]["event"] == "glance"


def test_shuffling_through_slowly_in_a_crowd_is_not_browsing():
    # stop-start walking across the whole area: lots of slow moments, but never staying in one place
    obs, fid, x = [], 0, 110
    for _ in range(6):
        obs += stand(fid, 0.8, x, 250); fid += int(0.8 * FPS)
        obs += walk(fid, 0.4, (x, 250), (x + 35, 250)); fid += int(0.4 * FPS); x += 35
    res = run({1: obs})
    assert [e["event"] for e in res["events"]] != ["browse"]
    assert res["metrics"]["stalls"][0]["browsed"] == 0


def test_never_near_the_stall_is_not_counted():
    res = run({1: walk(0, 3, (700, 100), (700, 500))})
    assert res["events"] == []
    assert res["metrics"]["summary"]["people"] == 1


# ── roles ──
def test_staff_are_never_customers():
    res = run({1: stand(0, 10, 750, 750), 2: stand(0, 3, 250, 250)}, zones=(STALL, STAFF))
    assert res["metrics"]["summary"]["staff"] == 1
    assert res["metrics"]["summary"]["people"] == 1
    assert [e["label"] for e in res["events"]] == ["V001"]


def test_a_mannequin_is_ignored():
    res = run({1: stand(0, 20, 250, 250), 2: walk(0, 20, (50, 600), (900, 600))})
    assert res["metrics"]["summary"]["fixtures"] == 1
    assert res["events"] == []


# ── joining a lost track ──
def test_a_lost_and_found_person_is_one_browser():
    a = stand(0, 3, 250, 250)
    b = stand(48, 3, 255, 250)            # picked up again 1 s later, a few pixels away, with a new track id
    res = run({1: a, 2: b})
    assert len(res["events"]) == 1 and res["events"][0]["event"] == "browse"
    assert res["metrics"]["summary"]["people"] == 1


def test_a_hand_over_with_overlap_is_one_browser():
    a = stand(0, 4, 250, 250)
    b = stand(42, 4, 252, 250)            # new id starts 0.25 s before the old one ends, on the same spot
    res = run({1: a, 2: b})
    assert len(res["events"]) == 1 and res["metrics"]["summary"]["people"] == 1


def test_two_people_standing_together_stay_two():
    res = run({1: stand(0, 5, 200, 250), 2: stand(6, 5, 300, 250)})   # side by side, overlapping for seconds
    assert res["metrics"]["stalls"][0]["browsed"] == 2


def test_far_apart_tracks_stay_two_people():
    res = run({1: stand(0, 3, 250, 250), 2: walk(40, 2, (900, 900), (900, 600))})
    assert res["metrics"]["summary"]["people"] == 2


# ── whole video ──
def test_most_at_once_and_still_there_at_the_end():
    tracks = {1: stand(0, 6, 200, 200), 2: stand(24, 4, 300, 300), 3: walk(0, 2, (50, 350), (600, 350))}
    res = run(tracks, last=71)
    row = res["metrics"]["stalls"][0]
    assert row["browsed"] == 2 and row["most_at_once"] == 2
    assert row["still_there_at_end"] == 2 and row["there_at_start"] == 1


def test_browsing_two_stalls_is_listed():
    other = {"kind": "stall", "name": "Jewellery", "area": [[0.6, 0.1], [0.9, 0.1], [0.9, 0.4], [0.6, 0.4]]}
    obs = stand(0, 3, 250, 250) + walk(36, 1, (250, 250), (750, 250)) + stand(48, 3, 750, 250)
    res = run({1: obs}, zones=(STALL, other))
    assert res["metrics"]["summary"]["multi_stall"] == [{"label": "V001", "stalls": ["Clothes", "Jewellery"]}]
    assert res["metrics"]["summary"]["browsers"] == 1
