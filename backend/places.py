"""
places.py
=========
Shop-level movement from the tracked position of every person in a fixed mall camera.

The user marks each shop on the floor of one frame:

  * a door line (two points) plus one "inside" pin. The pin says which side is in, which way people
    walk into the shop (door middle to pin) and how deep the shop area is (that far from the line)
  * optionally a polygon on the floor in front of the shop
  * optionally a polygon of the shop floor. When it is drawn, a stay is measured inside it and an
    exit is recorded only after a confirmed entry. With none, the door-depth area is used as before.

Only the FEET of a person are tested against these marks. A body standing in front of a
shop covers the shop's pixels without being in it; the feet are on the floor and say where
the person really is. When the feet are hidden (a crowd, the frame edge) they are estimated
from the head and from how tall a standing person looks at that row of the picture.

Everything the browser sends is in fractions of the frame (0..1), so it holds at any
resolution. The functions here are pure (no video, no model) so they can be tested alone.

Events, per person and shop:
  enter  the feet cross the door line heading toward the pin and then stay in the shop area for
         `stay_sec`, or the track ends at the door or in the shop area (the person walked in and
         is out of view). Walking on past the shop area, or out of the picture, is not an entry.
         When a shop polygon is drawn, a stay of `stay_sec` inside it is an entry even if the
         crossing heads along the door rather than toward the pin.
  peek   crossed in and straight back out within `stay_sec`: shown, but not counted. With a
         polygon, two samples inside it are enough; the direction check is not.
  short  with a polygon only: inside it for at least `SHORT_SEC` and under `stay_sec`, then left
         it, with no return through the door. Shown, and not an entry, an exit, or a journey step.
  exit   the feet cross the door line heading away from the pin. With a polygon, only after an entry.
         The time is the doorway crossing. `left_s` on the entry is when the feet last stood in the polygon.
  stop   at least `stop_sec` standing (nearly) still in one stretch in the front area
"""

import math
from typing import Dict, List, Optional, Tuple

import numpy as np

MAX_PLACES = 8
MAX_FRONT_POINTS = 32
MAX_INTERIOR_POINTS = 32
MIN_DOOR_LEN = 0.02       # a door line shorter than this share of the frame is a misclick
MIN_INSIDE_DIST = 0.01    # the inside point must not sit on the door line
MIN_FRONT_AREA = 1e-4     # share of the frame
MIN_INTERIOR_AREA = MIN_FRONT_AREA
# The automatic attention strip outside every door that has no hand-drawn front area: as wide as the door line and
# `front_depth` door lengths deep (default, lowest, highest). A share of the door length, so it scales with the frame.
FRONT_DEPTH = (0.5, 0.1, 2.0)
INTERIOR_LEAVE_OBS = 2    # samples on one side of a shop polygon before a stay is cut, or presence counts
SHORT_SEC = 1.0           # polygon time, under stay_sec and with no return through the door, that is a short visit

BAND_BODY = 0.1           # dead band either side of the door line, as a share of the person's height there
MIN_BUFFER_PX = 2.0
END_MARGIN = 0.5          # a track that ends this share of the band past the line counts as having crossed
CONFIRM_OBS = 2           # a new side must hold for this many observations to count as a crossing
ENDS_BODY = 0.5           # a point may be this many body heights beyond either end of the door line...
ENDS_MAX = 0.25           # ...but never more than this share of the door line's length (a door seen end-on is short on screen)
ENTRY_COS = 0.2           # a crossing must head at least this far toward (or away from) the pin: cosine of the angle
DOOR_ZONE_BODY = 1.0      # a track that vanishes counts as going in only within this many body heights of the door...
EDGE_BODY = 0.25          # ...and not within this many body heights of the frame edge (they left the picture)
APPROACH_BANDS = 2.0      # a track that ends heading at the door counts as going in if it ends this many bands short of the line
APPROACH_MOVE = 0.15      # ...having walked at least this share of its height in its last observations
APPROACH_COS = 0.8        # ...and straight toward the pin
APPROACH_LONG_OBS = 25    # a person who slows at the door is judged over this many observations as well
VANISH_GAP_SEC = 0.5      # a track that ends this long before the video does has vanished
SLOW_SPEED = 0.3          # body heights per second; below this a person is standing, not walking
# Someone walking straight toward or away from the camera barely moves in the picture, so the test above takes them
# for standing still. They do change size, though (about 2 to 4 % a second), and a person who stands does not. A
# stop therefore also needs the position and the apparent size to be steady across a window around each sample.
STEADY_HALF_SEC = 1.0     # the window reaches this far before and after a sample...
STEADY_MIN_SPAN = 1.5     # ...and a window that the start or end of the track cuts shorter than this is not trusted
STEADY_CREDIT_SEC = 0.75  # time given back at each end of a stretch the steady test cut (a 4 s stand reads ~4.6 s, a 1.5 s pause ~1.05 s)
STEADY_DRIFT = 0.10       # net movement across the window, in body heights per second, at most
STEADY_SIZE = 0.012       # net change of apparent size across the window, as a share per second, at most
SPEED_WINDOW_SEC = 0.5
HIJACK_JUMP = 0.2         # a box that jumps this many body heights between two samples (walking moves ~0.03)...
HIJACK_MAX_SEC = 1.5      # ...and is back where it was within this long was someone passing in front, not this person
MAX_GAP_SEC = 1.0         # one observation never stands for more than this much time
MIN_PASS_SEC = 0.5        # time in the front area before someone counts as passing by

STATIC_MIN_SEC = 10.0     # a fixture (mannequin, poster) is seen at least this long...
STATIC_SHARE = 0.9        # ...for this share of the video...
STATIC_MOVE = 0.3         # ...and its feet never move more than this share of its height

MIN_HEIGHT_SAMPLES = 40
MAX_FIT_NOISE = 0.3       # the height fit is dropped when its spread is more than this share of a person's height
UPRIGHT_RATIO = 1.6       # box height / width of a standing, whole person
HIDDEN_RATIO = 0.8        # a box this much shorter than expected has its feet hidden
EDGE_PX = 3


# ── Zones sent by the browser ─────────────────────────────────
def _number(v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("Zone coordinates must be numbers")
    try:
        x = float(v)
    except OverflowError:   # an integer too big for a float
        raise ValueError("Zone coordinates must be numbers") from None
    if not math.isfinite(x):
        raise ValueError("Zone coordinates must be numbers")
    return x


def _point(v) -> List[float]:
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise ValueError("A zone point must be [x, y]")
    x, y = _number(v[0]), _number(v[1])
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        raise ValueError("Zone points must lie inside the frame")
    return [x, y]


def polygon_area(poly) -> float:
    n = len(poly)
    s = sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))
    return abs(s) / 2.0


def _ring_duplicate(poly) -> bool:
    """A corner repeated on the next edge, including the edge that closes the ring."""
    n = len(poly)
    return any(poly[i] == poly[(i + 1) % n] for i in range(n))


def _orient(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_cross(a, b, c, d) -> bool:
    """True when segments ab and cd cross or overlap. Shared endpoints of adjacent edges are not passed here."""
    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    if o1 * o2 < 0 and o3 * o4 < 0:
        return True

    def between(p, q, r) -> bool:
        if abs(_orient(p, q, r)) > 1e-12:
            return False
        return (min(p[0], q[0]) - 1e-12 <= r[0] <= max(p[0], q[0]) + 1e-12
                and min(p[1], q[1]) - 1e-12 <= r[1] <= max(p[1], q[1]) + 1e-12)

    return ((o1 == 0 and between(a, b, c)) or (o2 == 0 and between(a, b, d))
            or (o3 == 0 and between(c, d, a)) or (o4 == 0 and between(c, d, b)))


def _self_intersects(poly) -> bool:
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            c, d = poly[j], poly[(j + 1) % n]
            if _segments_cross(a, b, c, d):
                return True
    return False


def _parse_interior(raw, name: str) -> List[List[float]]:
    """The optional shop-floor polygon. Missing or empty means the door-depth area is used."""
    if raw is None:
        raw = []
    if not isinstance(raw, list) or len(raw) > MAX_INTERIOR_POINTS or 0 < len(raw) < 3:
        raise ValueError(f"'{name}': the shop area needs 3 to {MAX_INTERIOR_POINTS} points")
    interior = [_point(q) for q in raw]
    if not interior:
        return []
    if polygon_area(interior) < MIN_INTERIOR_AREA:
        raise ValueError(f"'{name}': the shop area is too small")
    if _ring_duplicate(interior):
        raise ValueError(f"'{name}': the shop area has repeated corners")
    if _self_intersects(interior):
        raise ValueError(f"'{name}': the shop area crosses itself")
    return interior


def parse_places(raw, front_depth: Optional[float] = None) -> List[dict]:
    """
    Check the shops sent by the browser and return them in a clean form. Raises ValueError.
    front_depth: when given, a shop without a drawn front area gets an automatic attention strip outside its
    door that deep (in door lengths); it is recorded as `auto_front`. None keeps the old behaviour (no strip).
    """
    if not isinstance(raw, list) or not raw:
        raise ValueError("Mark at least one shop")
    if len(raw) > MAX_PLACES:
        raise ValueError(f"Mark at most {MAX_PLACES} shops")
    places, names = [], set()
    for i, p in enumerate(raw):
        if not isinstance(p, dict):
            raise ValueError("Each shop must be an object")
        name = p.get("name", "")
        if not isinstance(name, str):
            raise ValueError("A shop name must be text")
        name = name.strip()[:40] or f"Shop {i + 1}"
        if name.lower() in names:
            raise ValueError(f"Two shops are called '{name}'")
        names.add(name.lower())

        door = p.get("door")
        if not isinstance(door, (list, tuple)) or len(door) != 2:
            raise ValueError(f"'{name}': draw the door line with two points")
        a, b = _point(door[0]), _point(door[1])
        if math.hypot(b[0] - a[0], b[1] - a[1]) < MIN_DOOR_LEN:
            raise ValueError(f"'{name}': the door line is too short")

        if p.get("inside") is None:
            raise ValueError(f"'{name}': click the inside of the shop")
        inside = _point(p["inside"])
        if abs(line_side(a, b, inside)) < MIN_INSIDE_DIST:
            raise ValueError(f"'{name}': the inside point sits on the door line")

        raw_front = p.get("front") or []
        if not isinstance(raw_front, list) or len(raw_front) > MAX_FRONT_POINTS or 0 < len(raw_front) < 3:
            raise ValueError(f"'{name}': the front area needs 3 to {MAX_FRONT_POINTS} points")
        front = [_point(q) for q in raw_front]
        if front and polygon_area(front) < MIN_FRONT_AREA:
            raise ValueError(f"'{name}': the front area is too small")

        interior = _parse_interior(p.get("interior"), name)
        shop = {"id": f"S{i + 1}", "name": name, "door": [a, b], "inside": inside,
                "front": front, "interior": interior}
        if front_depth is not None and not front:
            shop["auto_front"] = float(front_depth)
        places.append(shop)
    return places


# ── Geometry ──────────────────────────────────────────────────
def line_side(a, b, p) -> float:
    """Signed distance of p from the line a-b: one sign on each side of it."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    return (dx * (p[1] - a[1]) - dy * (p[0] - a[0])) / math.hypot(dx, dy)


def line_position(a, b, p) -> float:
    """Where p projects onto the segment a-b: 0 at a, 1 at b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    return ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)


def point_in_polygon(poly, p) -> bool:
    x, y = p
    inside, j = False, len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def auto_front_strip(a, b, sign: float, depth: float) -> List[tuple]:
    """
    The attention strip outside a door: the door line pushed away from the shop by `depth` times its length.
    Outside is found from the door line and the side the inside pin is on (`sign` of line_side), never assumed:
    the gradient of line_side is (-dy, dx) / length, so the way out is -sign times that. a and b are pixels.
    """
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    ox, oy = sign * dy / length * depth * length, -sign * dx / length * depth * length
    return [a, b, (b[0] + ox, b[1] + oy), (a[0] + ox, a[1] + oy)]


def to_pixels(places: List[dict], w: int, h: int) -> List[dict]:
    """
    Shops in pixel coordinates: the door line and its length, which sign of line_side is inside, the unit
    vector from the middle of the door toward the pin ("inward"), and the shop area: the door line pushed
    toward the pin by as far as the pin is from the door (a parallelogram the editor shades).
    """
    out = []
    for p in places:
        a = (p["door"][0][0] * w, p["door"][0][1] * h)
        b = (p["door"][1][0] * w, p["door"][1][1] * h)
        pin = (p["inside"][0] * w, p["inside"][1] * h)
        mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        vx, vy = pin[0] - mid[0], pin[1] - mid[1]
        depth = math.hypot(vx, vy)
        sign = 1.0 if line_side(a, b, pin) > 0 else -1.0
        front = [(x * w, y * h) for x, y in p["front"]]
        if not front and p.get("auto_front"):
            front = auto_front_strip(a, b, sign, p["auto_front"])
        out.append({
            "id": p["id"], "name": p["name"], "a": a, "b": b,
            "len": math.hypot(b[0] - a[0], b[1] - a[1]),
            "sign": sign,
            "pin": pin, "inward": (vx / depth, vy / depth),
            "region": [a, b, (b[0] + vx, b[1] + vy), (a[0] + vx, a[1] + vy)],
            "front": front,
            "interior": [(x * w, y * h) for x, y in p.get("interior") or []],
        })
    return out


# ── Feet ──────────────────────────────────────────────────────
def _robust_line(ys: np.ndarray, hs: np.ndarray) -> Tuple[float, float]:
    """Theil-Sen line h = slope * y + offset: the median of the slopes between pairs of points, so up to
    about a quarter of the points can be wrong. A spread-out subsample keeps the pairing cheap."""
    pick = np.linspace(0, len(ys) - 1, min(len(ys), 300)).astype(int)
    y, h = ys[pick], hs[pick]
    dy = y[:, None] - y[None, :]
    dh = h[:, None] - h[None, :]
    far = dy > 1.0
    slope = float(np.median(dh[far] / dy[far])) if far.any() else 0.0
    return slope, float(np.median(h - slope * y))


class HeightModel:
    """How tall a standing person looks at each row of the picture: height = slope * feet_row + offset."""

    def __init__(self, slope: float, offset: float):
        self.slope = slope
        self.offset = offset

    def height_at(self, feet_y: float) -> float:
        return self.slope * feet_y + self.offset

    def feet_from_head(self, head_y: float, scale: float = 1.0) -> float:
        """The row where the feet must be, given the head top: the row that is one body height below it."""
        return (head_y + scale * self.offset) / max(1.0 - scale * self.slope, 0.1)

    @classmethod
    def fit(cls, samples: List[Tuple[float, float]], frame_h: float) -> Optional["HeightModel"]:
        """
        Fit from (feet_row, box_height) of whole standing people. Returns None when the perspective cannot be
        learned from this video (too few people, rows too alike while heights differ, or a noisy fit): a wrong
        model would mark people whose feet are in plain view as hidden, so it is better to estimate nothing.
        """
        if len(samples) < MIN_HEIGHT_SAMPLES:
            return None
        ys = np.array([s[0] for s in samples], dtype=float)
        hs = np.array([s[1] for s in samples], dtype=float)
        flat = cls(0.0, float(np.median(hs)))
        if np.percentile(ys, 90) - np.percentile(ys, 10) < 0.08 * frame_h:
            # everyone stands on about the same rows: one height fits, but only if their heights agree
            # (an overhead camera). In a corridor view this is far and near people squeezed into a few rows.
            return flat if np.percentile(hs, 90) <= 1.4 * np.percentile(hs, 10) else None
        # start from a line that outliers cannot drag (boxes with hidden legs are short), then refit on the good boxes
        slope, offset = _robust_line(ys, hs)
        for _ in range(2):
            res = hs - (slope * ys + offset)
            sigma = max(1.4826 * float(np.median(np.abs(res - np.median(res)))), 1.0)
            # hidden legs make a box shorter than the line, so the low side is trimmed harder
            keep = (res >= -1.5 * sigma) & (res <= 2.5 * sigma)
            if keep.sum() < MIN_HEIGHT_SAMPLES:
                return None
            slope, offset = (float(v) for v in np.polyfit(ys[keep], hs[keep], 1))
        res = hs[keep] - (slope * ys[keep] + offset)
        sigma = 1.4826 * float(np.median(np.abs(res - np.median(res))))
        if not 0.0 <= slope < 0.9 or sigma > MAX_FIT_NOISE * float(np.median(hs[keep])):
            return None
        return cls(slope, offset)


def height_samples(tracks: Dict[int, list], frame_h: float) -> List[Tuple[float, float]]:
    """(feet_row, box_height) of boxes that look like a whole standing person."""
    out = []
    for obs in tracks.values():
        for _, x1, y1, x2, y2 in obs:
            w, h = x2 - x1, y2 - y1
            if w > 0 and h / w >= UPRIGHT_RATIO and y1 >= EDGE_PX and y2 <= frame_h - EDGE_PX and h >= 0.03 * frame_h:
                out.append((float(y2), float(h)))
    return out


def drop_hijacks(obs: list, fps: float) -> list:
    """
    A tracker can hand a person's id to someone who walks in front for a moment and give it back afterwards:
    the box jumps to the other person and, a few samples later, jumps back. Those samples belong to the other
    person (who has a track of their own), so they are dropped. obs: [(fid, x1, y1, x2, y2)] in time order.
    A jump that is not followed by a return is left alone.
    """
    def at(o):
        return (o[1] + o[3]) / 2.0, float(o[4]), max(o[4] - o[2], 1.0)

    max_frames = HIJACK_MAX_SEC * max(fps, 1.0)
    out, i, n = [], 0, len(obs)
    while i < n:
        out.append(obs[i])
        if i + 1 < n:
            x0, y0, h0 = at(obs[i])
            x1, y1, _ = at(obs[i + 1])
            if math.hypot(x1 - x0, y1 - y0) > HIJACK_JUMP * h0:
                k = i + 2
                while k < n and obs[k][0] - obs[i][0] <= max_frames:
                    xk, yk, _ = at(obs[k])
                    if math.hypot(xk - x0, yk - y0) <= HIJACK_JUMP * h0:
                        i = k - 1            # samples i+1 .. k-1 were someone else
                        break
                    k += 1
        i += 1
    return out


def track_feet(obs: list, model: Optional[HeightModel], frame_h: float) -> list:
    """
    Feet of one track as (fid, x, feet_row, estimated, body_height) per observation.
    obs: [(fid, x1, y1, x2, y2)] in time order. The box bottom is used when it can be trusted;
    when it is cut by the frame edge or much shorter than a person at that row should be, the
    feet are placed one body height below the head instead.
    """
    scale = 1.0
    if model is not None:
        ratios = []
        for _, x1, y1, x2, y2 in obs:
            expected = model.height_at(y2)
            if expected > 1 and x2 > x1 and (y2 - y1) / (x2 - x1) >= UPRIGHT_RATIO and y2 < frame_h - EDGE_PX:
                ratios.append((y2 - y1) / expected)
        if len(ratios) >= 5:
            # this person is taller or shorter than usual (a child). Hidden legs make a box short, so the taller
            # boxes of the track show the person's own height
            scale = min(max(float(np.percentile(ratios, 75)), 0.6), 1.25)

    out = []
    for fid, x1, y1, x2, y2 in obs:
        feet, estimated = float(y2), False
        if model is not None:
            expected = model.height_at(y2)
            hidden = y2 >= frame_h - EDGE_PX or (expected > 1 and (y2 - y1) < HIDDEN_RATIO * scale * expected)
            if hidden:
                guess = min(model.feet_from_head(y1, scale), y2 + (y2 - y1))   # never more than one body below the box
                if guess > y2:
                    feet, estimated = float(guess), True
        out.append((fid, (x1 + x2) / 2.0, feet, estimated, max(feet - y1, 1.0)))
    return out


# ── Door line ─────────────────────────────────────────────────
def door_crossings(pts: list, shop: dict, vanished: bool = False) -> List[dict]:
    """
    Times the feet of one track cross a shop's door line:
    [{"dir": "in"|"out", "fid", "i0", "i1", "estimated", "weak"}] (i0: last observation on the old side,
    i1: first on the new side). A band around the line, a tenth of the person's height each side, absorbs
    jitter, a new side has to hold for CONFIRM_OBS observations, and a point well beyond the ends of the
    line (someone walking round it) says nothing about the door.

    People often appear at, or vanish into, a doorway where the shop hides them, so three cases count on less
    evidence. A track that starts on the door line is taken as coming out of the shop. A track that ends with
    its feet clearly past the line, or that ends close to the line after walking straight at it, is taken as
    having crossed; that crossing is marked weak (a lower confidence). `vanished` says the track ended well before
    the video did: only then does a track that ends on the line, or just past it, count as having crossed (someone
    who stops at the threshold and stays in view has not gone through).
    """
    a, b, sign = shop["a"], shop["b"], shop["sign"]
    bufs = [max(BAND_BODY * p[4], MIN_BUFFER_PX) for p in pts]
    ds = [sign * line_side(a, b, (p[1], p[2])) for p in pts]
    margins = [min(ENDS_BODY * p[4] / shop["len"], ENDS_MAX) for p in pts]
    on_door = [-m <= line_position(a, b, (p[1], p[2])) <= 1.0 + m for p, m in zip(pts, margins)]

    def crossing(old: int, new: int, side: str, last: int, weak: bool = False) -> dict:
        """The crossing between the last observation on the old side and the first on the new one."""
        p0, p1 = pts[old], pts[new]
        # between the two the person may have been in the band, off the ends of the line or unseen; only
        # when every point between is in the band does the distance say when the line was crossed
        clean = all(on_door[j] and abs(ds[j]) < bufs[j] for j in range(old + 1, new))
        gap = ds[old] - ds[new]
        s = min(max(ds[old] / gap, 0.0), 1.0) if clean and gap else 1.0
        return {"dir": side, "fid": p0[0] + s * (p1[0] - p0[0]), "i0": old, "i1": new, "weak": weak,
                "estimated": bool(p0[3] or p1[3] or pts[last][3])}

    out = []
    state = last_old = cand = cand_first = None
    cand_n = 0
    on_line = bool(on_door[0] and abs(ds[0]) < bufs[0])   # first seen on the door line: no side is known yet
    if on_line:
        state, last_old = "in", 0
    for i, d in enumerate(ds):
        side = "in" if d >= bufs[i] else "out" if d <= -bufs[i] else None
        if side is None or not on_door[i]:
            continue
        if on_line and side == "out" and d > -2 * bufs[i]:
            continue   # a first step off the line could be a wobble: it has to be a clear one
        if state is None or side == state:
            state, last_old, cand, cand_n = side, i, None, 0
            on_line = on_line and side != "in"   # seen well inside: the side is known now
            continue
        if side != cand:
            cand, cand_n, cand_first = side, 1, i
        else:
            cand_n += 1
        if cand_n < CONFIRM_OBS:
            continue
        out.append(crossing(last_old, cand_first, side, i))
        state, last_old, cand, cand_n, on_line = side, i, None, 0, False

    reach = (2 if on_line else END_MARGIN) * bufs[-1]
    end = "in" if ds[-1] >= reach else "out" if ds[-1] <= -reach else None
    if state is not None and on_door[-1] and end is not None and end != state:
        # a clear step to the new side that never held for CONFIRM_OBS dates the crossing, not the end of the track
        out.append(crossing(last_old, cand_first if cand == end else len(pts) - 1, end, len(pts) - 1, weak=True))
    elif state == "out" and _approaching(pts, ds, bufs, shop, on_door, vanished):
        out.append(crossing(last_old, len(pts) - 1, "in", len(pts) - 1, weak=True))
    elif state == "in" and not on_line and vanished and _leaving(pts, ds, bufs, shop, on_door):
        out.append(crossing(last_old, len(pts) - 1, "out", len(pts) - 1, weak=True))
    return out


def _leaving(pts: list, ds: list, bufs: list, shop: dict, on_door: list) -> bool:
    """A track seen inside that walks straight out and ends on the line, or not yet clearly past it."""
    n = len(pts)
    if n < 3 or not on_door[-1] or not -END_MARGIN * bufs[-1] < ds[-1] <= APPROACH_BANDS * bufs[-1]:
        return False
    first = pts[max(0, n - 8)]
    dx, dy = pts[-1][1] - first[1], pts[-1][2] - first[2]
    moved = math.hypot(dx, dy)
    return moved >= APPROACH_MOVE * pts[-1][4] and (dx * shop["inward"][0] + dy * shop["inward"][1]) / moved <= -APPROACH_COS


def _approaching(pts: list, ds: list, bufs: list, shop: dict, on_door: list, vanished: bool = False) -> bool:
    """A track that ends a little short of the line, on it, or not yet clearly past it, after walking straight at
    it: the door hides the person before the feet are clearly across."""
    n = len(pts)
    if n < 3 or not on_door[-1] or not -APPROACH_BANDS * bufs[-1] <= ds[-1] < (END_MARGIN * bufs[-1] if vanished else 0):
        return False
    # over the last few observations, or over the last second or two for someone who slows at the door as it opens
    for back in (8, APPROACH_LONG_OBS):
        first = pts[max(0, n - back)]
        dx, dy = pts[-1][1] - first[1], pts[-1][2] - first[2]
        moved = math.hypot(dx, dy)
        if moved >= APPROACH_MOVE * pts[-1][4] and (dx * shop["inward"][0] + dy * shop["inward"][1]) / moved >= APPROACH_COS:
            return True
    return False


def _confidence(estimated: bool, reason: str, age_sec: float, weak: bool = False) -> float:
    conf = 1.0
    if estimated:
        conf *= 0.75        # the crossing relied on feet worked out from the head
    if weak:
        conf *= 0.85        # the track ended just after the door line, with little to confirm it
    if reason == "end_of_video":
        conf *= 0.6         # the video ended before we could see them stay or vanish
    if age_sec < 1.0:
        conf *= 0.8         # a track that began just before the door may be a re-labelled person
    return round(conf, 2)


def _heading(pts: list, i0: int, i1: int, inward: tuple) -> float:
    """Cosine of the angle between the way a person walks around a crossing and the way into the shop."""
    lo, hi = pts[max(i0 - 2, 0)], pts[min(i1 + 2, len(pts) - 1)]
    dx, dy = hi[1] - lo[1], hi[2] - lo[2]
    moved = math.hypot(dx, dy)
    return (dx * inward[0] + dy * inward[1]) / moved if moved > 0 else 0.0


def _distance_to_segment(a, b, p) -> float:
    t = min(max(line_position(a, b, p), 0.0), 1.0)
    return math.hypot(p[0] - (a[0] + t * (b[0] - a[0])), p[1] - (a[1] + t * (b[1] - a[1])))


def _seconds_in_region(pts: list, start: int, stop: int, region: list, fps: float, since: float,
                       until: Optional[float]) -> float:
    """
    How long after frame `since` (the crossing) the feet stay in the shop area, from observation `start` to
    observation `stop`. If they leave it, that is up to the last observation inside. If they are in it all the
    way, it is up to frame `until` (the crossing back out) or, with none, the last observation: the same
    clock the peek test uses, so a visit is always a peek or a stay and never neither.
    """
    for k in range(start, stop):
        if not point_in_polygon(region, (pts[k][1], pts[k][2])):
            return 0.0 if k == start else (pts[k - 1][0] - since) / fps
    end = pts[stop - 1][0] if until is None else until
    return (end - since) / fps


def _confirmed_inside(pts: list, start: int, stop: int, poly: list) -> bool:
    """True once the feet have been inside the polygon for INTERIOR_LEAVE_OBS samples in a row."""
    run = 0
    for k in range(start, min(stop, len(pts))):
        if point_in_polygon(poly, (pts[k][1], pts[k][2])):
            run += 1
            if run >= INTERIOR_LEAVE_OBS:
                return True
        else:
            run = 0
    return False


def _interior_occupancy(pts: list, start: int, stop: int, poly: list, fps: float, since: float,
                        until: Optional[float]):
    """
    Time in the shop polygon after a crossing, the frame of the last sample inside it, and whether two
    samples outside it ended the stay. One sample outside does not end the stay. A gap counts for at most
    MAX_GAP_SEC. The sample on the door line does not have to fall inside the polygon: the clock starts
    when the feet are inside.
    """
    if start >= stop:
        return 0.0, None, False
    first = last = None
    outs = 0
    left = False
    for k in range(start, stop):
        if point_in_polygon(poly, (pts[k][1], pts[k][2])):
            if first is None:
                first = k
            last = k
            outs = 0
        else:
            outs += 1
            if first is not None and outs >= INTERIOR_LEAVE_OBS:
                left = True
                break
    if first is None:
        return 0.0, None, False
    prev = since if first == start else pts[first][0]
    total = 0.0
    for k in range(first, last + 1):
        t = pts[k][0]
        if t > prev:
            total += min((t - prev) / fps, MAX_GAP_SEC)
            prev = t
    if not left:
        end_t = pts[stop - 1][0] if until is None else until
        if end_t > prev:
            total += min((end_t - prev) / fps, MAX_GAP_SEC)
    return total, pts[last][0], left


def _seconds_in_interior(pts: list, start: int, stop: int, poly: list, fps: float, since: float,
                         until: Optional[float]) -> float:
    """How long the feet stay in the shop polygon after a crossing. See `_interior_occupancy`."""
    return _interior_occupancy(pts, start, stop, poly, fps, since, until)[0]


def _vanished_at_door(pts: list, shop: dict, frame: tuple) -> bool:
    """Whether a track ended where a person would go into the shop: at the door or in the shop area, and not
    at the edge of the picture (someone who walks out of the frame has not gone into a shop)."""
    _, x, y, _, body = pts[-1]
    margin = max(EDGE_PX, EDGE_BODY * body)
    if x <= margin or x >= frame[0] - margin or y >= frame[1] - margin:
        return False
    return (point_in_polygon(shop["region"], (x, y))
            or _distance_to_segment(shop["a"], shop["b"], (x, y)) <= DOOR_ZONE_BODY * body)


def _vanished_in_shop(pts: list, shop: dict, frame: tuple) -> bool:
    """Door-zone vanish, and, when a shop polygon is drawn, vanishing inside that polygon too."""
    if _vanished_at_door(pts, shop, frame):
        return True
    interior = shop.get("interior") or []
    if not interior:
        return False
    _, x, y, _, body = pts[-1]
    margin = max(EDGE_PX, EDGE_BODY * body)
    if x <= margin or x >= frame[0] - margin or y >= frame[1] - margin:
        return False
    return point_in_polygon(interior, (x, y))


def events_while_running(events: List[dict], tracks: dict, fps: float, now_fid: float) -> List[dict]:
    """
    The events from `analyze` that are already confirmed while frames are still being read.

    `analyze` is told the picture has ended, so a person still at a door becomes an entry with reason
    `end_of_video`, and a track seen a moment ago can become a `vanish` entry. Neither has happened yet
    while the video is open. A stay, an exit, a peek, a short visit and a stop do not depend on that,
    so they pass through unchanged. This does not re-decide a crossing.
    """
    gap = VANISH_GAP_SEC * fps
    fresh = {tid for tid, obs in tracks.items() if obs and now_fid - obs[-1][0] < gap}
    kept = []
    for e in events:
        if e.get("event") == "enter" and e.get("reason") == "end_of_video":
            continue
        if e.get("event") == "enter" and e.get("reason") == "vanish" and e.get("track_id") in fresh:
            continue
        kept.append(e)
    return kept


def _seen_inside(pts: list, shop: dict, crossings: list, fps: float, stay_sec: float):
    """
    A track that begins inside the shop polygon, away from the door, and stays there for `stay_sec`: someone who
    was already in the shop and was not seen coming in. None when the track does not look like that. Needs a
    shop polygon, and the track must not go in through the door before it is first seen inside.
    """
    interior = shop.get("interior") or []
    if not interior or len(pts) < INTERIOR_LEAVE_OBS or (crossings and crossings[0]["dir"] != "out"):
        return None
    head = pts[:INTERIOR_LEAVE_OBS]
    if not all(point_in_polygon(interior, (p[1], p[2])) for p in head):
        return None
    fid, x, y, _, body = pts[0]
    if _distance_to_segment(shop["a"], shop["b"], (x, y)) < DOOR_ZONE_BODY * 0.5 * body:
        return None            # first seen at the door: that is someone coming in, not someone already inside
    stop = crossings[0]["i0"] + 1 if crossings else len(pts)
    until = crossings[0]["fid"] if crossings else None
    seconds, _, _ = _interior_occupancy(pts, 0, stop, interior, fps, fid, until)
    if seconds < stay_sec:
        return None
    return {"time_s": round(fid / fps, 2), "frame": int(round(fid)), "duration_s": None, "feet_estimated": False}


def shop_events(pts: list, shop: dict, fps: float, stay_sec: float, last_fid: float, frame: tuple) -> List[dict]:
    """
    Enter, peek, short and exit events of one track at one shop. frame is (width, height) in pixels.
    With no shop polygon this is the door line, the direction check and the door-depth area, as before.
    With one, sustained time inside the polygon is an entry without the direction check, a return through
    the door before `stay_sec` after two samples inside is a peek, and leaving the polygon after at least
    SHORT_SEC with no return through the door is a short visit. Anything else still needs the direction
    check. Being inside the polygon, with no inward crossing, is not an entry. Vanishing in the door zone
    after an inward crossing still is. An exit is kept only after an entry, and its time is the doorway
    crossing; `left_s` on the entry is the last sample inside the polygon.
    """
    out = []
    first_fid, end_fid = pts[0][0], pts[-1][0]
    crossings = door_crossings(pts, shop, last_fid - end_fid >= VANISH_GAP_SEC * fps)
    skip_out = False   # the way back out of an inward crossing that did not count
    interior = shop.get("interior") or []
    entered = False    # a confirmed entry on this track; a polygon exit needs one
    present = _seen_inside(pts, shop, crossings, fps, stay_sec)
    reason_in = "seen inside"
    if not present and interior and crossings and crossings[0]["dir"] == "out":
        fid0, x0, y0, _, body0 = pts[0]
        if _distance_to_segment(shop["a"], shop["b"], (x0, y0)) <= DOOR_ZONE_BODY * body0:
            # first seen at the door and then walking out: they came out of the shop
            present = {"time_s": round(fid0 / fps, 2), "frame": int(round(fid0)), "duration_s": None, "feet_estimated": False}
            reason_in = "came out of the door"
    if present:
        out.append({**present, "event": "inside", "reason": reason_in, "confidence": 1.0})
    for n, c in enumerate(crossings):
        cos = _heading(pts, c["i0"], c["i1"], shop["inward"])
        age = (c["fid"] - first_fid) / fps
        ev = {"time_s": round(c["fid"] / fps, 2), "frame": int(round(c["fid"])), "duration_s": None,
              "feet_estimated": c["estimated"]}
        if c["dir"] == "out":
            if skip_out:       # the way back from a peek, or from a crossing that did not count
                skip_out = False
            elif cos <= -ENTRY_COS and entered:
                out.append({**ev, "event": "exit", "reason": "",
                            "confidence": _confidence(c["estimated"], "", age, c["weak"])})
            elif cos <= -ENTRY_COS:
                # no entry was seen for this person: the way out is a departure, not an exit of an entry
                out.append({**ev, "event": "left", "reason": reason_in if present else "no entry seen",
                            "confidence": _confidence(c["estimated"], "", age, c["weak"])})
            continue

        nxt = crossings[n + 1] if n + 1 < len(crossings) else None
        floor = {}
        if interior:
            stop = nxt["i0"] + 1 if nxt else len(pts)
            until = nxt["fid"] if nxt else None
            seconds, left_fid, departed = _interior_occupancy(
                pts, c["i1"], stop, interior, fps, c["fid"], until)
            confirmed = _confirmed_inside(pts, c["i1"], stop, interior)
            door_span = ((nxt["fid"] if nxt else end_fid) - c["fid"]) / fps
            if left_fid is not None:
                floor = {"left_s": round(left_fid / fps, 2), "inside_s": round(seconds, 2)}
            if seconds >= stay_sec:
                entered = True
                out.append({**ev, **floor, "event": "enter", "reason": "stay",
                            "confidence": _confidence(c["estimated"], "stay", age, c["weak"])})
                continue
            if confirmed and nxt is not None and door_span < stay_sec:
                out.append({**ev, "event": "peek", "reason": "back out",
                            "confidence": _confidence(c["estimated"], "", age, c["weak"])})
                skip_out = True
                continue
            if confirmed and seconds >= SHORT_SEC and departed and nxt is None:
                out.append({**ev, **floor, "event": "short", "reason": "left polygon",
                            "duration_s": round(seconds, 2),
                            "confidence": _confidence(c["estimated"], "", age, c["weak"])})
                continue
        if cos < ENTRY_COS:   # walking along the door, not toward the shop
            skip_out = nxt is not None
            continue
        inside_sec = ((nxt["fid"] if nxt else end_fid) - c["fid"]) / fps
        if nxt is not None and inside_sec < stay_sec:
            seen = (not interior or _confirmed_inside(pts, c["i1"], nxt["i0"] + 1, interior))
            if seen:
                out.append({**ev, "event": "peek", "reason": "back out",
                            "confidence": _confidence(c["estimated"], "", age, c["weak"])})
            skip_out = True
            continue
        stop = nxt["i0"] + 1 if nxt else len(pts)
        until = nxt["fid"] if nxt else None
        if interior:
            stayed = _seconds_in_interior(pts, c["i1"], stop, interior, fps, c["fid"], until) >= stay_sec
        else:
            stayed = _seconds_in_region(pts, c["i1"], stop, shop["region"], fps, c["fid"], until) >= stay_sec
        if stayed:
            reason = "stay"
        elif nxt is None and _vanished_in_shop(pts, shop, frame):
            reason = "vanish" if last_fid - end_fid >= VANISH_GAP_SEC * fps else "end_of_video"
        else:                 # walked on past the shop area, or out of the picture
            skip_out = nxt is not None
            continue
        entered = True
        out.append({**ev, **floor, "event": "enter", "reason": reason,
                    "confidence": _confidence(c["estimated"], reason, age, c["weak"])})
    return out


# ── Front area ────────────────────────────────────────────────
def _steady(pts: list, j: int, fps: float) -> bool:
    """
    Whether the person is really standing at observation j: across the window around it, the feet have not
    drifted and the person has not grown or shrunk in the picture (walking along the camera's depth does both
    slowly). The ends of the window are medians of a few observations so a jittery box does not decide it.
    A window shorter than STEADY_MIN_SPAN (the start or end of a track) is too short to tell walking along the
    camera's depth from standing, so the sample is not counted as steady.
    """
    fid = pts[j][0]
    lo = hi = j
    while lo > 0 and (fid - pts[lo - 1][0]) / fps <= STEADY_HALF_SEC:
        lo -= 1
    while hi + 1 < len(pts) and (pts[hi + 1][0] - fid) / fps <= STEADY_HALF_SEC:
        hi += 1
    span = (pts[hi][0] - pts[lo][0]) / fps
    if span < STEADY_MIN_SPAN:
        return False
    n = max(1, (hi - lo + 1) // 4)
    head, tail = pts[lo:lo + n], pts[hi - n + 1:hi + 1]
    med = lambda rows, i: float(np.median([r[i] for r in rows]))
    h0, h1 = med(head, 4), med(tail, 4)
    body = float(np.median([p[4] for p in pts[lo:hi + 1]]))
    drift = math.hypot(med(tail, 1) - med(head, 1), med(tail, 2) - med(head, 2)) / body / span
    return drift <= STEADY_DRIFT and abs(h1 - h0) / max(h0, 1.0) / span <= STEADY_SIZE


def front_stats(pts: list, shop: dict, fps: float) -> Optional[dict]:
    """
    Seconds with the feet in the shop's front area, and the longest unbroken stretch of it spent standing still.
    Standing still is slow movement (SLOW_SPEED) that is also steady (`_steady`). The steady test looks half a
    window to each side, so a stretch it cuts is given STEADY_CREDIT_SEC back at each cut end, as far as the
    track has time there: a person who stands for 4 seconds is measured as about 4, not as 4 minus the window.
    """
    poly = shop["front"]
    if not poly:
        return None
    t_first, t_last = pts[0][0] / fps, pts[-1][0] / fps
    front = still = run = 0.0
    run_start = still_start = None
    start_bonus = 0.0
    last_end = 0.0      # the time the last slow sample stands for up to
    prev_cut = False    # the sample before was slow in the picture but not steady

    def close(cut_end: bool):
        nonlocal still, still_start, run, run_start, start_bonus
        if run_start is not None:
            total = run + start_bonus + (min(STEADY_CREDIT_SEC, max(0.0, t_last - last_end)) if cut_end else 0.0)
            if total > still:
                still, still_start = total, run_start - start_bonus
        run, run_start, start_bonus = 0.0, None, 0.0

    for j, (fid, x, y, _, body_h) in enumerate(pts):
        slow, dt, cut = False, 0.0, False
        if point_in_polygon(poly, (x, y)):
            dt = min((pts[j + 1][0] - fid) / fps, MAX_GAP_SEC) if j + 1 < len(pts) else 0.0
            front += dt
            k = j
            while k > 0 and (fid - pts[k][0]) / fps < SPEED_WINDOW_SEC:
                k -= 1
            span = (fid - pts[k][0]) / fps
            slow = span >= SPEED_WINDOW_SEC and math.hypot(x - pts[k][1], y - pts[k][2]) / body_h / span <= SLOW_SPEED
            if slow and not _steady(pts, j, fps):
                slow, cut = False, True    # slow in the picture, but the person is changing size or drifting
        if not slow:
            close(cut)       # walking, drifting, or out of the area: the stretch is over
            prev_cut = cut
            continue
        if run_start is None:
            run_start = fid / fps
            start_bonus = min(STEADY_CREDIT_SEC, max(0.0, run_start - t_first)) if prev_cut else 0.0
        prev_cut = False
        run += dt
        last_end = fid / fps + dt
        total = run + start_bonus
        if total > still:
            still, still_start = total, run_start - start_bonus
    close(False)
    return {"front_sec": front, "still_sec": still, "stop_start_s": still_start}


# ── All tracks of a video ─────────────────────────────────────
def is_fixture(obs: list, fps: float, last_fid: float) -> bool:
    """A mannequin or poster the detector takes for a person: there for nearly the whole video and never moves."""
    first, last = obs[0][0], obs[-1][0]
    if (last - first) / fps < STATIC_MIN_SEC or last - first < STATIC_SHARE * last_fid:
        return False
    height = float(np.median([o[4] - o[2] for o in obs]))
    moved = max(np.ptp([(o[1] + o[3]) / 2.0 for o in obs]), np.ptp([o[4] for o in obs]))
    return moved < STATIC_MOVE * height


def _one_shop_for_who_came_out(events: List[dict], pts: list, shops: List[dict]) -> List[dict]:
    """
    Someone who comes out of a door can show up at two neighbouring shops when their doors meet. A person comes out
    of one shop only: the one whose door they were first seen nearest to. The others' sightings are dropped.
    """
    came_out = [e for e in events if e["event"] in ("inside", "left") and e.get("reason") == "came out of the door"]
    places = {e["place"] for e in came_out}
    if len(places) < 2:
        return events
    x, y = pts[0][1], pts[0][2]
    near = {s["name"]: _distance_to_segment(s["a"], s["b"], (x, y)) for s in shops if s["name"] in places}
    keep = min(near, key=near.get)
    return [e for e in events if e not in came_out or e["place"] == keep]


def _entries_known_by_person(events: List[dict]) -> List[dict]:
    """
    A way out with no entry on its own track is a departure ("left"). When the same person is known to have gone into
    that shop earlier (the tracker lost them inside and re-ID joined the pieces), it is that person's exit.
    """
    first_in = {}
    for e in events:
        if e["event"] == "enter":
            key = (e["person_id"], e["place"])
            first_in[key] = min(first_in.get(key, e["time_s"]), e["time_s"])
    promoted = {(e["track_id"], e["place"]) for e in events
                if e["event"] == "left" and first_in.get((e["person_id"], e["place"]), float("inf")) <= e["time_s"]}
    out = []
    for e in events:
        key = (e.get("track_id"), e["place"])
        if key in promoted and e["event"] == "inside":
            continue                                   # not someone who was already there: they went in earlier
        if key in promoted and e["event"] == "left":
            e = {**e, "event": "exit", "reason": ""}
        out.append(e)
    return out


def analyze(tracks: Dict[int, list], person_of: Dict[int, int], places: List[dict], frame_w: int, frame_h: int,
            fps: float, last_fid: float, stay_sec: float = 2.5, stop_sec: float = 3.0) -> dict:
    """
    Events and front-area time for every person at every shop.
    tracks: {track_id: [(fid, x1, y1, x2, y2)]} in pixels; person_of maps a track to a person (re-ID).
    places: shops as returned by parse_places. Returns the events and the front-area rows (both ready for JSON),
    how much of the work used estimated feet, and the feet of every track (in memory, for drawing the video).
    """
    shops = to_pixels(places, frame_w, frame_h)
    seen = {tid: drop_hijacks(sorted(obs), fps) for tid, obs in tracks.items() if len(obs) >= 2}
    seen = {tid: obs for tid, obs in seen.items() if len(obs) >= 2}
    people = {tid: obs for tid, obs in seen.items() if not is_fixture(obs, fps, last_fid)}
    model = HeightModel.fit(height_samples(people, frame_h), frame_h)
    events: List[dict] = []
    front: Dict[tuple, dict] = {}
    feet: Dict[int, list] = {}
    total = estimated = 0
    for tid, obs in people.items():
        pts = feet[tid] = track_feet(obs, model, frame_h)
        pid = person_of.get(tid, tid)
        total += len(pts)
        estimated += sum(1 for p in pts if p[3])
        mine = []
        for shop in shops:
            for ev in shop_events(pts, shop, fps, stay_sec, last_fid, (frame_w, frame_h)):
                mine.append({"person_id": pid, "track_id": tid, "place": shop["name"], **ev})
        events.extend(_one_shop_for_who_came_out(mine, pts, shops))
        for shop in shops:
            st = front_stats(pts, shop, fps)
            if st:
                # time in the area adds up over a person's tracks; standing still is the longest single stretch
                acc = front.setdefault((pid, shop["name"]), {"front_sec": 0.0, "still_sec": 0.0, "stop_start_s": None})
                acc["front_sec"] += st["front_sec"]
                if st["still_sec"] > acc["still_sec"]:
                    acc["still_sec"], acc["stop_start_s"] = st["still_sec"], st["stop_start_s"]

    rows = []
    for (pid, name), st in front.items():
        if st["front_sec"] < MIN_PASS_SEC:
            continue
        rows.append({"person_id": pid, "place": name, "front_sec": round(st["front_sec"], 1),
                     "still_sec": round(st["still_sec"], 1)})
        if st["still_sec"] >= stop_sec:
            events.append({"person_id": pid, "track_id": None, "place": name, "event": "stop",
                           "time_s": round(st["stop_start_s"], 2), "frame": int(round(st["stop_start_s"] * fps)),
                           "duration_s": round(st["still_sec"], 1), "confidence": 1.0, "feet_estimated": False,
                           "reason": ""})
    events = _entries_known_by_person(events)
    events.sort(key=lambda e: (e["time_s"], e["person_id"]))
    return {
        "events": events,
        "front": sorted(rows, key=lambda r: (r["place"], r["person_id"])),
        "height_model": None if model is None else {"slope": round(model.slope, 4), "offset": round(model.offset, 2)},
        "estimated_share": round(estimated / total, 3) if total else 0.0,
        "feet": feet,
    }
