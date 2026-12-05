"""Numbers for the History list. This does not decide who a visitor is."""


def mall_visitor_count(job: dict):
    """Unique visitor identities on a finished mall video.

    A person who goes into three shops is one visitor. Shop entry totals are not added.
    None when this is not a finished mall video, or the result was not saved.
    """
    if job.get("mode") != "places" or job.get("status") != "done":
        return None
    places = job.get("places_result")
    if isinstance(places, dict) and isinstance(places.get("visitors"), list):
        seen = set()
        count = 0
        for visitor in places["visitors"]:
            if isinstance(visitor, dict) and visitor.get("id") is not None:
                if visitor["id"] in seen:
                    continue
                seen.add(visitor["id"])
            count += 1
        return count
    people = (job.get("stats") or {}).get("people")
    if type(people) is int:
        return people
    return None
