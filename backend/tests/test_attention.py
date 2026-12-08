"""Tests for the automatic attention strip outside each door, and the Attention number per shop."""

import pytest

import journeys
import places

W, H = 1000, 1000
FPS = 10.0


def place(**over):
    """Door line x = 0.5 from y = 0.4 to 0.7 (300 px long), inside on the right, no hand-drawn front area."""
    p = {"name": "Shop A", "door": [[0.5, 0.4], [0.5, 0.7]], "inside": [0.95, 0.55]}
    p.update(over)
    return p


def strip(raw, depth=0.5):
    return places.to_pixels(places.parse_places([raw], depth), W, H)[0]["front"]


def box(x, y):
    """A standing person whose feet are at (x, y)."""
    return (x - 20, y - 100, x + 20, y)


def stand(x, y, sec, start=0):
    return [(start + i,) + box(x, y) for i in range(int(sec * FPS))]


def walk(x0, x1, y, sec, start=0):
    n = int(sec * FPS)
    return [(start + i,) + box(x0 + (x1 - x0) * i / (n - 1), y) for i in range(n)]


def run(tracks, person_of=None, depth=0.5, stay=2.5, stop=3.0, raw=None):
    shops = places.parse_places([raw or place()], depth)
    out = places.analyze(tracks, person_of or {t: t for t in tracks}, shops, W, H, FPS, 200, stay, stop)
    return out, journeys.summarize(out["events"], out["front"], shops)["places"][0]


# ── the strip is built outside the door, whichever way the shop faces ──
def test_the_strip_is_outside_a_door_whose_shop_is_on_the_right():
    xs = sorted({round(x) for x, _ in strip(place())})
    assert xs == [350, 500]                                  # 0.5 door lengths (150 px) out to the left of the door
    ys = sorted({round(y) for _, y in strip(place())})
    assert ys == [400, 700]


def test_the_strip_is_outside_a_door_whose_shop_is_on_the_left():
    xs = sorted({round(x) for x, _ in strip(place(inside=[0.05, 0.55]))})
    assert xs == [500, 650]


@pytest.mark.parametrize("door,inside,outside_point", [
    ([[0.4, 0.5], [0.7, 0.5]], [0.55, 0.95], (550, 420)),      # horizontal door, shop below, strip above
    ([[0.4, 0.5], [0.7, 0.5]], [0.55, 0.05], (550, 580)),      # horizontal door, shop above, strip below
    ([[0.3, 0.3], [0.6, 0.6]], [0.7, 0.3], (400, 560)),        # diagonal door: the strip is on the side away from the pin
])
def test_the_outside_direction_comes_from_the_door_and_the_pin(door, inside, outside_point):
    shop = places.to_pixels(places.parse_places([place(door=door, inside=inside)], 0.5), W, H)[0]
    assert places.point_in_polygon(shop["front"], outside_point)
    pin = shop["pin"]
    assert not places.point_in_polygon(shop["front"], pin)


def test_the_depth_is_configurable():
    shallow = {round(x) for x, _ in strip(place(), 0.2)}
    deep = {round(x) for x, _ in strip(place(), 1.0)}
    assert min(shallow) == 440 and min(deep) == 200


def test_a_drawn_front_area_is_kept_and_without_a_depth_there_is_no_strip():
    drawn = [[0.2, 0.4], [0.5, 0.4], [0.5, 0.7], [0.2, 0.7]]
    shop = places.to_pixels(places.parse_places([place(front=drawn)], 0.5), W, H)[0]
    assert shop["front"][0] == (200.0, 400.0)
    assert "auto_front" not in places.parse_places([place(front=drawn)], 0.5)[0]
    assert places.to_pixels(places.parse_places([place()]), W, H)[0]["front"] == []        # the old behaviour


# ── attention: stopped in front, did not enter ──
def test_standing_outside_the_door_is_attention_and_not_an_entry():
    res, row = run({1: stand(400, 550, 5)})
    assert [e["event"] for e in res["events"]] == ["stop"]
    assert (row["entered"], row["attention"], row["has_front"]) == (0, 1, True)


def test_walking_past_the_shop_is_not_attention():
    _, row = run({1: walk(300, 480, 550, 3)})
    assert row["attention"] == 0


def test_standing_too_far_from_the_door_is_not_attention_until_the_zone_is_deeper():
    far = {1: stand(250, 550, 5)}                              # 250 px out, the strip reaches 150 px
    assert run(far)[1]["attention"] == 0
    assert run(far, depth=1.0)[1]["attention"] == 1


def test_stopping_and_then_entering_is_an_entry_and_not_attention():
    track = stand(400, 550, 4) + walk(400, 800, 550, 3, start=40) + stand(800, 550, 3, start=70)
    res, row = run({1: track})
    assert row["entered"] == 1 and row["attention"] == 0
    assert "enter" in [e["event"] for e in res["events"]]


def test_one_long_stop_is_counted_once():
    res, row = run({1: stand(400, 550, 12)}, stop=3.0)
    assert [e["event"] for e in res["events"]].count("stop") == 1
    assert row["attention"] == 1


def test_a_person_split_into_two_tracks_is_one_attention():
    tracks = {1: stand(400, 550, 5), 2: stand(410, 550, 5, start=60)}
    _, row = run(tracks, person_of={1: 9, 2: 9})
    assert row["attention"] == 1 and row["stopped"] == 1


def test_two_people_standing_together_are_two():
    _, row = run({1: stand(400, 550, 5), 2: stand(430, 600, 5)})
    assert row["attention"] == 2


def test_the_stop_time_is_the_threshold():
    assert run({1: stand(400, 550, 2)}, stop=3.0)[1]["attention"] == 0
    assert run({1: stand(400, 550, 4)}, stop=3.0)[1]["attention"] == 1


def test_entry_counting_is_the_same_with_or_without_the_strip():
    track = walk(300, 800, 550, 5) + stand(800, 550, 3, start=50)
    shops_plain = places.parse_places([place()])
    shops_auto = places.parse_places([place()], 0.5)
    a = places.analyze({1: track}, {1: 1}, shops_plain, W, H, FPS, 200)["events"]
    b = places.analyze({1: track}, {1: 1}, shops_auto, W, H, FPS, 200)["events"]
    assert [e for e in b if e["event"] != "stop"] == [e for e in a if e["event"] != "stop"]


def test_a_shop_without_a_strip_reports_no_attention():
    shops = places.parse_places([place()])                      # the old call: no depth
    res = places.analyze({1: stand(400, 550, 5)}, {1: 1}, shops, W, H, FPS, 200)
    row = journeys.summarize(res["events"], res["front"], shops)["places"][0]
    assert row["attention"] is None and row["has_front"] is False


def test_the_strip_and_marks_scale_with_the_resolution():
    shops = places.parse_places([place()], 0.5)
    hd = places.to_pixels(shops, 1920, 1080)[0]["front"]
    small = places.to_pixels(shops, 640, 360)[0]["front"]
    for (hx, hy), (sx, sy) in zip(hd, small):
        assert hx / 1920 == pytest.approx(sx / 640) and hy / 1080 == pytest.approx(sy / 360)


# ── standing still means steady: walking along the camera's depth is not a stop ──
def fs(points):
    """front_stats of a track given as (seconds, x, y, body height) rows, in the strip of the test shop."""
    shop = places.to_pixels(places.parse_places([place()], 0.5), W, H)[0]
    return places.front_stats([(int(t * FPS), x, y, False, b) for t, x, y, b in points], shop, FPS)


def depth_walk(sec, y0=700, y1=450, b0=160.0, b1=100.0, x=400):
    """Walking straight away from the camera inside the strip: barely moves sideways, shrinks about 4 % a second."""
    n = int(sec * FPS)
    return [(i / FPS, x, y0 + (y1 - y0) * i / (n - 1), b0 + (b1 - b0) * i / (n - 1)) for i in range(n)]


def stand_still(sec, t0=0.0, x=400, y=550, b=120.0):
    return [(t0 + i / FPS, x + (i % 3 - 1) * 0.5, y + (i % 2) * 0.5, b + (i % 4 - 1.5) * 0.3) for i in range(int(sec * FPS))]


def test_walking_straight_away_from_the_camera_is_not_standing_still():
    st = fs(depth_walk(12))
    assert st["front_sec"] > 5 and st["still_sec"] < 1.0


def test_walking_straight_toward_the_camera_is_not_standing_still():
    assert fs(depth_walk(12, 450, 700, 100.0, 160.0))["still_sec"] < 1.0


def test_really_standing_is_measured_as_the_whole_time_not_minus_the_window():
    st = fs(stand_still(5))
    assert 4.0 <= st["still_sec"] <= 5.1


def test_walking_in_standing_and_walking_off_measures_the_stand():
    out, t = [], 0.0
    for seg in (depth_walk(3, 700, 550, 150.0, 120.0), stand_still(4), depth_walk(3, 550, 420, 120.0, 90.0)):
        out += [(t + s, x, y, b) for s, x, y, b in seg]
        t = out[-1][0] + 1 / FPS
    st = fs(out)
    assert 3.3 <= st["still_sec"] <= 4.9          # the person stood for 4 s
    assert 2.4 <= st["stop_start_s"] <= 3.6          # it began when the walk-in ended, not at the start of the track


def test_a_stop_after_a_long_walk_away_is_not_stretched_over_the_walk():
    out, t = [], 0.0
    for seg in (depth_walk(10, 700, 500, 160.0, 105.0), stand_still(4, x=400, y=500, b=105.0)):
        out += [(t + s, x, y, b) for s, x, y, b in seg]
        t = out[-1][0] + 1 / FPS
    assert fs(out)["still_sec"] < 5.0                  # the old test measured the walk and the stand as one 14 s stop


def test_the_attention_count_ignores_someone_walking_away_but_counts_someone_standing():
    walker = [(i, 400 - 20, 700 - i * 1.2 - (160 - i * 0.5), 400 + 20, 700 - i * 1.2) for i in range(120)]
    stander = stand(400, 550, 6)
    _, row = run({1: walker, 2: stander})
    assert row["attention"] == 1 and row["attention_ids"] == [2]


# ── someone walking in front must not take over a person's track for a moment ──
def test_a_box_that_jumps_to_a_passer_by_and_back_is_dropped():
    import places
    still = [(i, 100, 80, 120, 130) for i in range(0, 20, 2)]
    hijack = [(i, 100, 100, 130, 160) for i in range(20, 26, 2)]      # box jumps 30 px down and grows, 6 samples-worth
    back = [(i, 101, 80, 121, 130) for i in range(26, 40, 2)]
    got = places.drop_hijacks(still + hijack + back, 25.0)
    assert got == still + back


def test_a_jump_that_never_returns_is_kept():
    import places
    obs = [(i, 100, 80, 120, 130) for i in range(0, 20, 2)] + [(i, 100, 120, 130, 180) for i in range(20, 60, 2)]
    assert places.drop_hijacks(obs, 25.0) == obs


def test_ordinary_walking_is_untouched():
    import places
    obs = [(i, 100 + i * 2, 80, 120 + i * 2, 130) for i in range(0, 60, 2)]
    assert places.drop_hijacks(obs, 25.0) == obs


# ── people already inside, and people who leave without a seen entry ──
SHOP = {"name": "S", "door": [[0.2, 0.5], [0.6, 0.5]], "inside": [0.4, 0.2],
        "interior": [[0.2, 0.1], [0.6, 0.1], [0.6, 0.5], [0.2, 0.5]]}


def _events(tracks, fps=10.0, last=200):
    shops = places.parse_places([SHOP], 0.5)
    res = places.analyze(tracks, {}, shops, 1000, 1000, fps, last, 0.5, 3.0)
    return res["events"], journeys.summarize(res["events"], res["front"], shops)["places"][0]


def test_someone_already_inside_is_counted_once_and_not_as_entered():
    still = [(i, 380, 300, 420, 380) for i in range(0, 100, 2)]
    evs, row = _events({1: still})
    assert [e["event"] for e in evs] == ["inside"]
    assert row["already_inside"] == 1 and row["entered"] == 0 and row["exits"] == 0


def test_someone_who_walks_out_without_an_entry_is_a_departure_not_an_exit():
    walk = [(i, 400, 380 + 4 * i, 440, 470 + 4 * i) for i in range(0, 30)]     # inside, then down through the door
    walk = [(i, 400, 330 + 6 * i, 440, 410 + 6 * i) for i in range(0, 30)]
    evs, row = _events({1: walk})
    kinds = [e["event"] for e in evs]
    assert "inside" in kinds and "left" in kinds and "exit" not in kinds
    assert row["already_inside"] == 1 and row["left_no_entry"] == 1 and row["exits"] == 0


def test_someone_first_seen_at_the_door_is_not_already_inside():
    door = [(i, 400, 420 + i // 4, 440, 495 + i // 4) for i in range(0, 40, 2)]
    evs, row = _events({1: door})
    assert row["already_inside"] == 0


def test_someone_coming_out_between_two_doors_is_counted_at_one_shop_only():
    left = {"name": "L", "door": [[0.1, 0.5], [0.5, 0.5]], "inside": [0.3, 0.2]}
    right = {"name": "R", "door": [[0.52, 0.5], [0.9, 0.5]], "inside": [0.7, 0.2]}
    shops = places.to_pixels(places.parse_places([left, right], 0.5), 1000, 1000)
    pts = [(0, 540.0, 480.0, False, 80.0)]            # first seen just right of where the doors meet
    ev = lambda kind, place: {"event": kind, "place": place, "reason": "came out of the door", "person_id": 1}
    other = {"event": "enter", "place": "L", "reason": "stay", "person_id": 1}
    mine = [ev("inside", "L"), ev("inside", "R"), ev("left", "L"), ev("left", "R"), other]
    kept = places._one_shop_for_who_came_out(mine, pts, shops)
    assert [(e["event"], e["place"]) for e in kept] == [("inside", "R"), ("left", "R"), ("enter", "L")]
