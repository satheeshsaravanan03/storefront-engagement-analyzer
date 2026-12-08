"""
journeys.py
===========
Per-shop numbers and cross-shop patterns from the events of places.py (enter, exit, peek, short, stop).
A short visit is shown and counted on its own. It is not an entry, an exit, or a step in a journey.

People are the ids that places.analyze gives (a track id, or the person it was matched to by re-ID).
The overlap tables are built twice: for people who ENTERED a shop, and for people who showed
INTEREST in it (entered or stopped in front).
"""

from collections import Counter, defaultdict
from statistics import mean
from typing import Dict, List


def overlap(sets: Dict[str, set]) -> dict:
    """Which shops each person is in: exact combinations, plus 'in A but not in B' for every pair."""
    names = list(sets)
    people = set().union(*sets.values()) if sets else set()
    combos = defaultdict(list)
    for pid in people:
        combos[tuple(n for n in names if pid in sets[n])].append(pid)
    return {
        "people": len(people),
        "combinations": [
            {"places": list(k), "count": len(v), "person_ids": sorted(v)}
            for k, v in sorted(combos.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        ],
        "a_not_b": {a: {b: len(sets[a] - sets[b]) for b in names if b != a} for a in names},
    }


def inside_times(events: List[dict]) -> List[float]:
    """
    How long a visit lasted, where both the entry and the doorway exit were seen.
    When the entry carries `left_s`, the visit was measured inside a shop polygon and that polygon
    clock (`inside_s`) is the dwell. Otherwise it is the time from the entry to the doorway exit.
    """
    per = defaultdict(list)
    for e in events:
        if e["event"] in ("enter", "exit"):
            per[(e["person_id"], e["place"])].append(e)
    out = []
    for evs in per.values():
        evs.sort(key=lambda e: e["time_s"])
        for i, e in enumerate(evs):
            if e["event"] != "enter":
                continue
            for nxt in evs[i + 1:]:
                if nxt["event"] == "enter":
                    break
                if nxt["event"] != "exit":
                    continue
                if e.get("left_s") is not None and e.get("inside_s") is not None:
                    out.append(e["inside_s"])
                else:
                    out.append(nxt["time_s"] - e["time_s"])
                break
    return out


def summarize(events: List[dict], front: List[dict], places: List[dict]) -> dict:
    """Numbers per shop, the overlaps between shops, and the order people went through them."""
    names = [p["name"] for p in places]
    has_front = {p["name"]: bool(p["front"]) or bool(p.get("auto_front")) for p in places}
    by_place = {n: [e for e in events if e["place"] == n] for n in names}

    entered = {n: {e["person_id"] for e in by_place[n] if e["event"] == "enter"} for n in names}
    stopped = {n: {e["person_id"] for e in by_place[n] if e["event"] == "stop"} for n in names}
    in_front = {n: {r["person_id"] for r in front if r["place"] == n} for n in names}
    interested = {n: entered[n] | stopped[n] for n in names}
    # Already in the shop when first seen, and left without an entry.
    # - Someone first seen coming out of the door is a departure: they were inside before the video, or went in
    #   earlier under the same id. Only the latter (an entry of that id before) takes them out of the count.
    # - Someone first seen inside the shop, far from the door, may be a person the tracker lost inside and picked up
    #   again. While someone who went in is still shown inside, that sighting is taken to be them.
    present = {n: set() for n in names}
    left_unseen = {n: set() for n in names}
    found_again_out = {n: 0 for n in names}   # the way out of someone who went in, was lost inside and found again
    for n in names:
        open_in, ever_in, absorbed = set(), set(), set()
        for e in sorted(by_place[n], key=lambda e: (e["time_s"], e["person_id"])):
            who = e["person_id"]
            if e["event"] == "enter":
                open_in.add(who)
                ever_in.add(who)
            elif e["event"] == "exit":
                open_in.discard(who)
            elif e["event"] == "inside":
                if who in ever_in or (open_in and e.get("reason") != "came out of the door"):
                    absorbed.add(who)
                else:
                    present[n].add(who)
            elif e["event"] == "left" and who not in absorbed:
                left_unseen[n].add(who)
            elif e["event"] == "left":
                found_again_out[n] += 1
                if open_in:
                    open_in.discard(min(open_in))   # one of the people shown inside has gone out

    rows = []
    for n in names:
        evs = by_place[n]
        entries = sum(1 for e in evs if e["event"] == "enter")
        times = inside_times(evs)
        rows.append({
            "name": n,
            "entered": len(entered[n]),
            "entries": entries,
            "reentries": entries - len(entered[n]),
            "exits": sum(1 for e in evs if e["event"] == "exit") + found_again_out[n],
            "peeks": sum(1 for e in evs if e["event"] == "peek"),
            "shorts": sum(1 for e in evs if e["event"] == "short"),
            "avg_inside_s": round(mean(times), 1) if times else None,
            "has_front": has_front[n],
            "stopped": len(stopped[n]) if has_front[n] else None,
            "passed": len(in_front[n] - stopped[n] - entered[n]) if has_front[n] else None,
            # attention: stopped in front of the shop and never went in. Each person counts once per shop
            "attention": len(stopped[n] - entered[n]) if has_front[n] else None,
            "attention_ids": sorted(stopped[n] - entered[n]),
            "already_inside": len(present[n]),
            "already_inside_ids": sorted(present[n]),
            "left_no_entry": len(left_unseen[n]),
            "left_no_entry_ids": sorted(left_unseen[n]),
            "entered_ids": sorted(entered[n]),
            "stopped_ids": sorted(stopped[n]),
        })

    # the shops each person entered, in the order they went in (a shop entered twice in a row counts once)
    path = defaultdict(list)
    for e in sorted(events, key=lambda e: (e["time_s"], e["person_id"])):
        if e["event"] == "enter" and (not path[e["person_id"]] or path[e["person_id"]][-1] != e["place"]):
            path[e["person_id"]].append(e["place"])
    direct = Counter(pair for seq in path.values() for pair in zip(seq, seq[1:]))
    seqs = defaultdict(list)
    for pid, seq in path.items():
        seqs[tuple(seq)].append(pid)

    return {
        "places": rows,
        "overlap_entered": overlap(entered),
        "overlap_interested": overlap(interested),
        "transitions": {a: {b: direct.get((a, b), 0) for b in names} for a in names},
        "journeys": [
            {"places": list(k), "count": len(v), "person_ids": sorted(v)}
            for k, v in sorted(seqs.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        ],
    }
