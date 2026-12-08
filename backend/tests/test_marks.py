"""Tests for marks.py: shop marks remembered per video fingerprint."""

import json

import pytest

import marks

FP = "a" * 64
OTHER = "b" * 64
SHOPS = [{"name": "Shop 1", "door": [[0.1, 0.5], [0.3, 0.5]], "inside": [0.2, 0.2],
          "front": [], "interior": [[0.1, 0.1], [0.3, 0.1], [0.3, 0.5], [0.1, 0.5]]},
         {"name": "Shop 2", "door": [[0.4, 0.5], [0.6, 0.5]], "inside": [0.5, 0.2]}]
SETTINGS = {"stay_sec": 0.5, "stop_sec": 1.0, "front_depth": 0.5, "junk": 5}


def test_nothing_is_saved_for_an_unknown_video(tmp_path):
    assert marks.load(tmp_path, FP) is None and not marks.exists(tmp_path, FP)


def test_a_saved_configuration_comes_back_whole(tmp_path):
    rec = marks.save(tmp_path, FP, SHOPS, SETTINGS, "mall.mp4")
    got = marks.load(tmp_path, FP)
    assert got == rec and got["version"] == 1 and got["filename"] == "mall.mp4"
    assert [p["name"] for p in got["places"]] == ["Shop 1", "Shop 2"]
    assert got["places"][0]["door"] == [[0.1, 0.5], [0.3, 0.5]] and got["places"][0]["inside"] == [0.2, 0.2]
    assert got["places"][0]["interior"] == SHOPS[0]["interior"]
    assert got["places"][1]["interior"] == [] and got["places"][1]["front"] == []
    assert got["settings"] == {"stay_sec": 0.5, "stop_sec": 1.0, "front_depth": 0.5}   # unknown settings are dropped


def test_marks_are_kept_as_fractions_so_any_resolution_restores_them(tmp_path):
    marks.save(tmp_path, FP, SHOPS, None, "")
    for place in marks.load(tmp_path, FP)["places"]:
        for x, y in place["door"] + [place["inside"]] + place["interior"]:
            assert 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0


def test_create_only_never_touches_an_existing_configuration(tmp_path):
    marks.save(tmp_path, FP, SHOPS, None, "a.mp4")
    with pytest.raises(FileExistsError):
        marks.save(tmp_path, FP, SHOPS[:1], None, "b.mp4", create_only=True)
    assert len(marks.load(tmp_path, FP)["places"]) == 2


def test_an_update_bumps_the_version_and_keeps_the_previous_one(tmp_path):
    first = marks.save(tmp_path, FP, SHOPS, None, "a.mp4")
    second = marks.save(tmp_path, FP, SHOPS[:1], None, "a.mp4")
    assert second["version"] == 2 and second["created_at"] == first["created_at"]
    prev = json.loads((tmp_path / f"{FP}.prev.json").read_text(encoding="utf-8"))
    assert prev["version"] == 1 and len(prev["places"]) == 2


def test_saving_the_same_marks_again_changes_nothing(tmp_path):
    first = marks.save(tmp_path, FP, SHOPS, SETTINGS, "a.mp4")
    again = marks.save(tmp_path, FP, SHOPS, SETTINGS, "a.mp4")
    assert again["version"] == 1 and again["updated_at"] == first["updated_at"]
    assert not (tmp_path / f"{FP}.prev.json").exists()


def test_broken_marks_are_refused_and_the_saved_ones_stay(tmp_path):
    marks.save(tmp_path, FP, SHOPS, None, "a.mp4")
    with pytest.raises(ValueError):
        marks.save(tmp_path, FP, [{"name": "x", "door": [[0.1, 0.1]], "inside": [0.5, 0.5]}], None, "")
    with pytest.raises(ValueError):
        marks.save(tmp_path, FP, [], None, "")
    assert len(marks.load(tmp_path, FP)["places"]) == 2


def test_each_video_has_its_own_configuration(tmp_path):
    marks.save(tmp_path, FP, SHOPS, None, "a.mp4")
    assert marks.load(tmp_path, OTHER) is None            # a re-encoded copy has another fingerprint: draw again
    marks.save(tmp_path, OTHER, SHOPS[:1], None, "b.mp4")
    assert len(marks.load(tmp_path, FP)["places"]) == 2 and len(marks.load(tmp_path, OTHER)["places"]) == 1


@pytest.mark.parametrize("bad", ["", "abc", "A" * 64, "g" * 64, "../" + "a" * 61, "a" * 65, None, 5])
def test_only_a_sha256_hex_fingerprint_is_accepted(tmp_path, bad):
    assert not marks.valid_fingerprint(bad)
    with pytest.raises(ValueError):
        marks.save(tmp_path, bad, SHOPS, None, "")


def test_a_damaged_file_counts_as_nothing_saved_and_can_be_replaced(tmp_path):
    (tmp_path / f"{FP}.json").write_text("{not json", encoding="utf-8")
    assert marks.load(tmp_path, FP) is None
    assert marks.save(tmp_path, FP, SHOPS, None, "a.mp4")["version"] == 1


# ── fingerprint of a file on disk: the browser's recipe, with values the browser code produced ──
def _bytes(n):
    return bytes(((i * 31 + (i >> 8) * 7) & 255) for i in range(n))


@pytest.mark.parametrize("size,expected", [
    (0, "f78a3dcd4dde172bc9fd1bc977e7e5a32b2d25ffdd3de0041933e9a900122c18"),
    (5, "b41a52000e283bbc7b3ba0c0f5963ab6e3a7e0585ec6dd3bb63b3210e38aa3ba"),
    (3 * 1024 * 1024, "8f942c8dd99bd2d2dd124a989b84c71b36638225035f9487305737d05012063f"),         # read whole
    (3 * 1024 * 1024 + 1, "4eb39c61ddfec41f034ab9cdd00e9f623d443bd8e659af813bff9b8ffb31953a"),     # three segments
    (5 * 1024 * 1024 + 12345, "dd4f07eda7b21c52d0a23c7e5782b0bfbcb707e53a12942d4289ec5007652e61"),
])
def test_a_file_on_disk_has_the_fingerprint_the_browser_computes(tmp_path, size, expected):
    f = tmp_path / "v.mp4"
    f.write_bytes(_bytes(size))
    assert marks.fingerprint_file(f) == expected


def test_a_changed_file_has_another_fingerprint(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(_bytes(4 * 1024 * 1024))
    before = marks.fingerprint_file(f)
    f.write_bytes(_bytes(4 * 1024 * 1024) + b"x")
    assert marks.fingerprint_file(f) != before
