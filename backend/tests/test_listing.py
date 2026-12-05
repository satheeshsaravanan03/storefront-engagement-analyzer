"""History counts use visitor identities, not shop entries."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from listing import mall_visitor_count


def mall(visitors, entered_ids=(1, 1, 1), status="done"):
    return {
        "mode": "places",
        "status": status,
        "stats": {"entered": len(set(entered_ids)), "people": 9},
        "places_result": {
            "metrics": {"places": [
                {"name": "Shop 1", "entered": 3},
                {"name": "Shop 2", "entered": 3},
                {"name": "Shop 3", "entered": 3},
            ]},
            "visitors": visitors,
        },
    }


def test_one_person_who_visits_three_shops_is_one_visitor():
    job = mall([{"id": 1, "label": "V001"}])
    assert mall_visitor_count(job) == 1


def test_several_visitors_are_counted_once_each():
    job = mall([{"id": 1}, {"id": 2}, {"id": 3}])
    assert mall_visitor_count(job) == 3


def test_a_repeated_identity_is_not_counted_twice():
    job = mall([{"id": 4}, {"id": 4}])
    assert mall_visitor_count(job) == 1


def test_no_visitors_is_zero():
    assert mall_visitor_count(mall([])) == 0


def test_an_unfinished_mall_video_has_no_count():
    assert mall_visitor_count(mall([{"id": 1}], status="processing")) is None


def test_a_stand_video_is_not_counted_here():
    assert mall_visitor_count({"mode": "stand", "status": "done", "viewers": [{"behaviour": "engaged"}]}) is None


def test_a_finished_mall_video_without_identities_uses_the_saved_people_count():
    job = {"mode": "places", "status": "done", "stats": {"people": 2, "entered": 5}, "places_result": {}}
    assert mall_visitor_count(job) == 2


def test_missing_result_data_is_not_turned_into_zero():
    assert mall_visitor_count({"mode": "places", "status": "done", "stats": {}}) is None
