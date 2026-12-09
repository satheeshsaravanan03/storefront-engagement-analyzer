"""
stalls.py
=========
Open stalls: market islands and kiosks with no door. Nobody "enters"; people stop at a stall's counter or rack
and browse, or walk past it. This module is separate from the shop-with-door logic (places.py, journeys.py),
which it never changes; it only borrows the polygon helpers.

The user draws, as fractions of the frame (0..1):
  * a customer area per stall: the floor where shoppers stand to look  (kind "stall", required, 1..MAX_STALLS)
  * staff areas: where the sellers sit or stand                         (kind "staff", optional)
  * ignore areas: benches, queues, anything that is not shopping         (kind "ignore", optional)

From the tracked people (the same detector and tracker as the shop flow) it works out, per stall:
browsed (stood still in the area for at least `browse_sec`), glanced (a short stop), passed by (walked through),
time at the stall, the most people browsing at once, and who browsed more than one stall.
"""

import math
from typing import Dict, List, Optional, Tuple

import numpy as np

from places import _point, _ring_duplicate, _self_intersects, point_in_polygon, polygon_area

KINDS = ("stall", "staff", "ignore")
MAX_STALLS = 8
MAX_AREAS = 16            # all kinds together
MAX_POINTS = 32
MIN_AREA = 1e-4           # share of the frame
VIEWS = ("above", "side")

BROWSE_SEC = (2.0, 0.5, 30.0)   # default, lowest, highest: stood still this long in a customer area = browsed
GLANCE_SEC = 0.75         # stood still at least this long, but less than browse_sec = a quick look
MIN_ZONE_SEC = 0.3        # less time than this in an area is a box clipping its edge, not a pass
BROWSE_SPAN = 1.8         # a browser stands in one place: the spots where they stood are at most this many body sizes
                          # apart. People shuffling through slowly in a crowd stand at spots spread further, and are not browsers
STILL_SPEED = 0.35        # body sizes per second; slower than this is standing (browsing moves a little)
SPEED_HALF_SEC = 0.5      # speed is measured across this much time before and after a sample
SMOOTH_OBS = 5            # positions are a running median of this many samples (box jitter)
MAX_GAP_SEC = 1.0         # one sample never stands for more than this much time
EDGE_SEC = 0.5            # in an area this close to the start / end of the video: there before / still there after
ROLE_SHARE = 0.5          # a person in a staff (ignore) area for at least this share of their time is staff (ignored)

# Joining a track that was lost to the one that picks the same person up again
LINK_GAP_SEC = 2.0        # the new track starts at most this long after the old one ended...
LINK_DIST = 1.2           # ...within this many body sizes of where it ended (plus one size per second of gap)
LINK_OVERLAP_SEC = 0.5    # the tracker can start the new id a moment before it drops the old one (a hand-over)...
LINK_OVERLAP_DIST = 0.5   # ...then both boxes are on the same spot: within this many body sizes

# A fixture (mannequin, poster) the detector takes for a person: there nearly the whole video and never moving
FIXTURE_SHARE = 0.95
FIXTURE_MIN_SEC = 10.0
FIXTURE_MOVE = 0.12       # body sizes


# ── Marks ─────────────────────────────────────────────────────
def _parse_area(raw, label: str) -> List[List[float]]:
    if not isinstance(raw, list) or not 3 <= len(raw) <= MAX_POINTS:
        raise ValueError(f"'{label}': the area needs 3 to {MAX_POINTS} points")
    area = [_point(q) for q in raw]
    if polygon_area(area) < MIN_AREA:
        raise ValueError(f"'{label}': the area is too small")
    if _ring_duplicate(area):
        raise ValueError(f"'{label}': the area has repeated corners")
    if _self_intersects(area):
        raise ValueError(f"'{label}': the area crosses itself")
    return area


def parse_zones(raw) -> List[dict]:
    """
    Check the areas sent by the browser and return them in a clean form. Raises ValueError.
    raw: [{"kind": "stall"|"staff"|"ignore", "name": str, "area": [[x, y], ...]}]
    Returns [{"id", "kind", "name", "area"}]; stalls get S1.., staff areas T1.., ignore areas I1..
    """
    if not isinstance(raw, list) or not raw:
        raise ValueError("Mark at least one stall")
    if len(raw) > MAX_AREAS:
        raise ValueError(f"Mark at most {MAX_AREAS} areas")
    out, names, count = [], set(), {k: 0 for k in KINDS}
    default = {"stall": "Stall", "staff": "Staff area", "ignore": "Ignore area"}
    prefix = {"stall": "S", "staff": "T", "ignore": "I"}
    for z in raw:
        if not isinstance(z, dict):
            raise ValueError("Each area must be an object")
        kind = z.get("kind", "stall")
        if kind not in KINDS:
            raise ValueError(f"Unknown area kind: {kind!r}")
        count[kind] += 1
        name = z.get("name", "")
        if not isinstance(name, str):
            raise ValueError("An area name must be text")
        name = name.strip()[:40] or f"{default[kind]} {count[kind]}"
        if kind == "stall":
            if name.lower() in names:
                raise ValueError(f"Two stalls are called '{name}'")
            names.add(name.lower())
        out.append({"id": f"{prefix[kind]}{count[kind]}", "kind": kind, "name": name,
                    "area": _parse_area(z.get("area"), name)})
    if count["stall"] == 0:
        raise ValueError("Mark at least one stall")
    if count["stall"] > MAX_STALLS:
        raise ValueError(f"Mark at most {MAX_STALLS} stalls")
    return out


def parse_view(v) -> str:
    return v if v in VIEWS else "above"


# ── People ────────────────────────────────────────────────────
def _position(o, view: str) -> Tuple[float, float]:
    """Where a person is on the floor: the middle of the box seen from above, the bottom of it from the side."""
    _, x1, y1, x2, y2 = o
    return (x1 + x2) / 2.0, ((y1 + y2) / 2.0 if view == "above" else float(y2))


def _size(o, view: str) -> float:
    _, x1, y1, x2, y2 = o
    w, h = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
    return max(w, h) if view == "above" else h


def _smooth(vals: List[float], n: int = SMOOTH_OBS) -> List[float]:
    if len(vals) < 3:
        return list(vals)
    half = n // 2
    return [float(np.median(vals[max(0, i - half):i + half + 1])) for i in range(len(vals))]


def person_path(obs: list, view: str) -> dict:
    """A track as floor positions over time: fids, smoothed x and y, and the person's typical size in pixels."""
    pos = [_position(o, view) for o in obs]
    return {"fids": [o[0] for o in obs],
            "x": _smooth([p[0] for p in pos]), "y": _smooth([p[1] for p in pos]),
            "size": float(np.median([_size(o, view) for o in obs]))}


def _still_flags(path: dict, fps: float) -> List[bool]:
    """
    Whether the person is standing at each sample: slower than STILL_SPEED over the half second before it OR the
    half second after it. Looking at one side only keeps the first and last moments of a stop (the other side of
    them is walking), so a 5 s stop measures about 5 s, not 5 s minus the window.
    """
    f, x, y, size = path["fids"], path["x"], path["y"], path["size"]
    n, out = len(f), []
    lo = hi = 0
    need = 0.8 * SPEED_HALF_SEC   # a side shorter than this (the start or end of a track) is not trusted

    def slow(a: int, b: int) -> bool:
        span = (f[b] - f[a]) / fps
        return span >= need and math.hypot(x[b] - x[a], y[b] - y[a]) / size / span <= STILL_SPEED

    for j in range(n):
        while (f[j] - f[lo]) / fps > SPEED_HALF_SEC:
            lo += 1
        while hi + 1 < n and (f[hi + 1] - f[j]) / fps <= SPEED_HALF_SEC:
            hi += 1
        out.append(slow(lo, j) or slow(j, hi))
    return out


def _dts(fids: List[int], fps: float, stride: int) -> List[float]:
    """The time each sample stands for: up to the next one, never more than MAX_GAP_SEC."""
    out = [min((fids[j + 1] - fids[j]) / fps, MAX_GAP_SEC) for j in range(len(fids) - 1)]
    return out + [stride / fps]


def link_tracks(tracks: Dict[int, list], view: str, fps: float) -> Dict[int, int]:
    """
    One person whose track was lost and picked up again gets one id: a track that starts shortly after another
    ended, close to where it ended, continues it. The closest fit is taken first and each track continues at
    most one other. Returns {track id: person id} (a person id is the id of their first track).
    """
    info = {}
    for tid, obs in tracks.items():
        if not obs:
            continue
        first, last = obs[0], obs[-1]
        info[tid] = {"start": first[0], "end": last[0], "p0": _position(first, view), "p1": _position(last, view),
                     "size": float(np.median([_size(o, view) for o in obs]))}
    pairs = []
    for a, ia in info.items():
        for b, ib in info.items():
            if a == b:
                continue
            gap = (ib["start"] - ia["end"]) / fps
            if not -LINK_OVERLAP_SEC <= gap <= LINK_GAP_SEC or ib["start"] <= ia["start"] or ib["end"] <= ia["end"]:
                continue
            size = max(ia["size"], ib["size"])
            dist = math.hypot(ib["p0"][0] - ia["p1"][0], ib["p0"][1] - ia["p1"][1]) / size
            if dist <= (LINK_OVERLAP_DIST if gap <= 0 else LINK_DIST + gap):
                pairs.append((dist + max(gap, 0.0), a, b))
    nxt, prv = {}, {}
    for _, a, b in sorted(pairs):
        if a not in nxt and b not in prv:
            nxt[a], prv[b] = b, a
    person = {}
    for tid in info:
        if tid in prv:
            continue
        t = tid
        while t is not None:
            person[t] = tid
            t = nxt.get(t)
    return person


def _in_share(path: dict, areas: List[list]) -> float:
    if not areas:
        return 0.0
    hits = sum(1 for x, y in zip(path["x"], path["y"]) if any(point_in_polygon(a, (x, y)) for a in areas))
    return hits / max(len(path["x"]), 1)


def _is_fixture(path: dict, fps: float, last_fid: float) -> bool:
    f = path["fids"]
    if (f[-1] - f[0]) / fps < FIXTURE_MIN_SEC or f[-1] - f[0] < FIXTURE_SHARE * max(last_fid, 1):
        return False
    moved = max(np.ptp(path["x"]), np.ptp(path["y"]))
    return moved < FIXTURE_MOVE * path["size"]


def label(n: int) -> str:
    return f"V{n:03d}"


# ── One stall ─────────────────────────────────────────────────
def visit(path: dict, still: List[bool], dts: List[float], area: list, fps: float) -> Optional[dict]:
    """Time a person spent in one stall's customer area and how much of it standing; None when never in it."""
    zone = stand = 0.0
    first = last = None
    xs, ys = [], []
    for j, (x, y) in enumerate(zip(path["x"], path["y"])):
        if not point_in_polygon(area, (x, y)):
            continue
        if still[j]:            # where they stood: walking in and out of the area does not count
            xs.append(x)
            ys.append(y)
        t = path["fids"][j] / fps
        first = t if first is None else first
        last = t + dts[j]
        zone += dts[j]
        if still[j]:
            stand += dts[j]
    if first is None:
        return None
    # how far apart the places they stood are, in body sizes: one spot for a browser, spread out for a slow walker
    span = max(max(xs) - min(xs), max(ys) - min(ys)) / path["size"] if xs else 0.0
    return {"start_s": first, "end_s": last, "zone_s": zone, "still_s": stand, "span": span}


def classify(v: dict, browse_sec: float) -> Optional[str]:
    if v["zone_s"] < MIN_ZONE_SEC:
        return None
    if v["still_s"] >= browse_sec and v.get("span", 0.0) <= BROWSE_SPAN:
        return "browse"
    if v["still_s"] >= GLANCE_SEC:
        return "glance"
    return "pass"


def _most_at_once(intervals: List[Tuple[float, float]]) -> Tuple[int, Optional[float]]:
    """The largest number of intervals open at one moment, and the first moment it happens."""
    marks = sorted([(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals], key=lambda m: (m[0], m[1]))
    best, at, now = 0, None, 0
    for t, d in marks:
        now += d
        if now > best:
            best, at = now, t
    return best, at


# ── All of a video ────────────────────────────────────────────
def analyze(tracks: Dict[int, list], zones: List[dict], frame_w: int, frame_h: int, fps: float, stride: int,
            last_fid: float, browse_sec: float, view: str) -> dict:
    """
    tracks: {track id: [(fid, x1, y1, x2, y2)]} in pixels.  zones: parse_zones output (fractions of the frame).
    Returns {"events", "metrics", "people": {person id: {...}}, "roles": {track id: role}, "labels": {person: "V001"}}.
    """
    px = lambda area: [(x * frame_w, y * frame_h) for x, y in area]
    stalls = [z for z in zones if z["kind"] == "stall"]
    staff = [px(z["area"]) for z in zones if z["kind"] == "staff"]
    ignore = [px(z["area"]) for z in zones if z["kind"] == "ignore"]
    stall_px = {z["name"]: px(z["area"]) for z in stalls}
    t_start, t_end = 0.0, last_fid / fps

    person_of = link_tracks(tracks, view, fps)
    merged: Dict[int, list] = {}
    for tid, obs in tracks.items():
        if obs and tid in person_of:
            merged.setdefault(person_of[tid], []).extend(obs)

    people, roles = {}, {}
    for pid, obs in merged.items():
        obs.sort(key=lambda o: o[0])
        seen_fids = set()   # a hand-over leaves two boxes on the same frames: keep one per frame
        obs[:] = [o for o in obs if not (o[0] in seen_fids or seen_fids.add(o[0]))]
        path = person_path(obs, view)
        role = "customer"
        if _is_fixture(path, fps, last_fid):
            role = "fixture"
        elif _in_share(path, staff) >= ROLE_SHARE:
            role = "staff"
        elif _in_share(path, ignore) >= ROLE_SHARE:
            role = "ignored"
        people[pid] = {"path": path, "role": role, "first_s": path["fids"][0] / fps, "last_s": path["fids"][-1] / fps}
    for tid, pid in person_of.items():
        roles[tid] = people[pid]["role"] if pid in people else "customer"

    # Visitors are numbered by when they first appear; staff and fixtures get no number
    customers = sorted((p for p in people if people[p]["role"] == "customer"), key=lambda p: people[p]["first_s"])
    labels = {pid: label(i + 1) for i, pid in enumerate(customers)}

    events = []
    for pid in customers:
        path = people[pid]["path"]
        still = _still_flags(path, fps)
        dts = _dts(path["fids"], fps, stride)
        for s in stalls:
            v = visit(path, still, dts, stall_px[s["name"]], fps)
            kind = classify(v, browse_sec) if v else None
            if not kind:
                continue
            events.append({
                "person_id": pid, "label": labels[pid], "event": kind, "stall": s["name"],
                "time_s": round(v["start_s"], 2), "start_s": round(v["start_s"], 2), "end_s": round(v["end_s"], 2),
                "duration_s": round(v["zone_s"], 1), "still_s": round(v["still_s"], 1),
                "at_start": v["start_s"] - t_start <= EDGE_SEC, "at_end": t_end - v["end_s"] <= EDGE_SEC,
            })
    events.sort(key=lambda e: (e["time_s"], e["person_id"]))
    return {"events": events, "metrics": summarize(events, stalls, people, browse_sec),
            "people": people, "roles": roles, "labels": labels, "person_of": person_of}


def summarize(events: List[dict], stalls: List[dict], people: dict, browse_sec: float) -> dict:
    rows = []
    for s in stalls:
        mine = [e for e in events if e["stall"] == s["name"]]
        browse = [e for e in mine if e["event"] == "browse"]
        glance = [e for e in mine if e["event"] == "glance"]
        passed = [e for e in mine if e["event"] == "pass"]
        seen = len(browse) + len(glance) + len(passed)
        peak, peak_at = _most_at_once([(e["start_s"], e["end_s"]) for e in browse])
        longest = max(browse, key=lambda e: e["duration_s"], default=None)
        rows.append({
            "name": s["name"],
            "browsed": len(browse),
            "glanced": len(glance),
            "passed": len(passed),
            "stop_rate": round(len(browse) / seen, 3) if seen else None,
            "avg_browse_s": round(float(np.mean([e["duration_s"] for e in browse])), 1) if browse else None,
            "longest_browse_s": longest["duration_s"] if longest else None,
            "longest_label": longest["label"] if longest else None,
            "most_at_once": peak,
            "most_at_once_s": round(peak_at, 1) if peak_at is not None else None,
            "still_there_at_end": sum(1 for e in browse if e["at_end"]),
            "there_at_start": sum(1 for e in browse if e["at_start"]),
            "browser_ids": [e["person_id"] for e in browse],
        })

    browsed_by = {}
    for e in events:
        if e["event"] == "browse":
            browsed_by.setdefault(e["person_id"], []).append(e)
    multi = [{"label": evs[0]["label"], "stalls": [e["stall"] for e in sorted(evs, key=lambda e: e["start_s"])]}
             for evs in browsed_by.values() if len(evs) > 1]
    peak, peak_at = _most_at_once([(e["start_s"], e["end_s"]) for e in events if e["event"] == "browse"])
    busiest = max(rows, key=lambda r: (r["browsed"], r["avg_browse_s"] or 0), default=None)
    count = lambda role: sum(1 for p in people.values() if p["role"] == role)
    return {
        "stalls": rows,
        "summary": {
            "people": count("customer"),
            "browsers": len(browsed_by),
            "staff": count("staff"),
            "ignored": count("ignored"),
            "fixtures": count("fixture"),
            "busiest_stall": busiest["name"] if busiest and busiest["browsed"] else None,
            "multi_stall": multi,
            "busiest_moment_people": peak,
            "busiest_moment_s": round(peak_at, 1) if peak_at is not None else None,
            "browse_sec": browse_sec,
        },
    }


def browsing_at(events: List[dict]) -> Dict[str, List[Tuple[float, float, int]]]:
    """{stall: [(start, end, person id)]} of browse events, for drawing who is browsing on the video."""
    out: Dict[str, list] = {}
    for e in events:
        if e["event"] == "browse":
            out.setdefault(e["stall"], []).append((e["start_s"], e["end_s"], e["person_id"]))
    return out
