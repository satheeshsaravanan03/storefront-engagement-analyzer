"""The /api/marks endpoints: check, retrieve, create, update."""

import importlib

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

FP = "c" * 64
SHOPS = [{"name": "Shop 1", "door": [[0.1, 0.5], [0.3, 0.5]], "inside": [0.2, 0.2]}]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    try:
        main = importlib.import_module("main")
    except Exception as e:   # the pipeline's heavy imports are not installed here
        pytest.skip(f"main could not be imported: {e}")
    main = importlib.reload(main)
    from fastapi.testclient import TestClient
    return TestClient(main.app), tmp_path


def test_the_whole_cycle(client):
    c, root = client
    assert c.head(f"/api/marks/{FP}").status_code == 404
    assert c.get(f"/api/marks/{FP}").status_code == 404

    made = c.post("/api/marks", json={"fingerprint": FP, "places": SHOPS, "filename": "m.mp4",
                                      "settings": {"stay_sec": 0.5, "stop_sec": 1, "front_depth": 0.5}})
    assert made.status_code == 201 and made.json()["version"] == 1
    assert (root / "video_marks" / f"{FP}.json").is_file()

    assert c.head(f"/api/marks/{FP}").status_code == 200
    got = c.get(f"/api/marks/{FP}").json()
    assert got["places"][0]["name"] == "Shop 1" and got["settings"]["front_depth"] == 0.5

    # creating again must not overwrite
    assert c.post("/api/marks", json={"fingerprint": FP, "places": SHOPS}).status_code == 409

    two = SHOPS + [{"name": "Shop 2", "door": [[0.4, 0.5], [0.6, 0.5]], "inside": [0.5, 0.2]}]
    upd = c.put(f"/api/marks/{FP}", json={"places": two})
    assert upd.status_code == 200 and upd.json()["version"] == 2 and len(upd.json()["places"]) == 2


def test_bad_input_is_refused(client):
    c, _ = client
    assert c.get("/api/marks/not-a-fingerprint").status_code == 400
    assert c.post("/api/marks", json={"fingerprint": "zz", "places": SHOPS}).status_code == 400
    assert c.post("/api/marks", json={"fingerprint": FP, "places": []}).status_code == 400
    assert c.put(f"/api/marks/{FP}", json={"places": SHOPS}).status_code == 404     # nothing to update yet


def test_a_bad_update_leaves_the_saved_marks_alone(client):
    c, _ = client
    c.post("/api/marks", json={"fingerprint": FP, "places": SHOPS})
    assert c.put(f"/api/marks/{FP}", json={"places": [{"name": "x"}]}).status_code == 400
    assert c.get(f"/api/marks/{FP}").json()["places"][0]["name"] == "Shop 1"
