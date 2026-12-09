import json

import pytest
from fastapi.testclient import TestClient

import storage


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    storage._object_paths.clear()
    with TestClient(storage.app) as c:
        yield c


def test_object_round_trip_uses_dated_layout(client, tmp_path):
    r = client.put("/objects/img_ABC123/original", content=b"\xff\xd8\xffjpeg",
                   headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201
    assert r.json()["path"].startswith("originals/")
    assert r.json()["path"].endswith("/img_ABC123.jpg")

    r = client.get("/objects/img_ABC123/original")
    assert r.status_code == 200
    assert r.content == b"\xff\xd8\xffjpeg"
    assert r.headers["content-type"] == "image/jpeg"


def test_object_is_found_after_cache_is_lost(client):
    client.put("/objects/img_X1/processed", content=b"jpg", headers={"Content-Type": "image/jpeg"})
    storage._object_paths.clear()  # Simulates a restart with the same data volume.
    assert client.get("/objects/img_X1/processed").content == b"jpg"


def test_result_round_trip_and_overwrite(client):
    assert client.put("/results/img_R1", json={"label": "cat", "createdAt": "t1"}).status_code == 201
    assert client.put("/results/img_R1", json={"label": "dog", "createdAt": "t1"}).status_code == 200
    r = client.get("/results/img_R1")
    assert r.json() == {"label": "dog", "createdAt": "t1", "imageId": "img_R1"}


def test_list_is_newest_first_without_duplicates(client):
    for i in range(3):
        client.put(f"/results/img_L{i}", json={"label": str(i)})
    client.put("/results/img_L0", json={"label": "again"})
    ids = [r["imageId"] for r in client.get("/results?limit=10").json()["results"]]
    assert ids == ["img_L2", "img_L1", "img_L0"]
    assert len(client.get("/results?limit=2").json()["results"]) == 2


def test_unknown_ids_are_404(client):
    assert client.get("/results/img_nope").status_code == 404
    assert client.get("/objects/img_nope/original").status_code == 404


@pytest.mark.parametrize("bad_id", ["../etc", "img_../x", "notanid", "img_" + "a" * 41])
def test_invalid_ids_are_rejected(client, bad_id):
    assert client.get(f"/results/{bad_id}").status_code in (400, 404)
    r = client.put(f"/objects/{bad_id}/original", content=b"x", headers={"Content-Type": "image/png"})
    assert r.status_code in (400, 404)


def test_bad_variant_and_content_type(client):
    assert client.put("/objects/img_V/thumbnail", content=b"x",
                      headers={"Content-Type": "image/png"}).status_code == 400
    assert client.put("/objects/img_V/original", content=b"x",
                      headers={"Content-Type": "image/gif"}).status_code == 415


def _save_upload(client, image_id: str, source: str, original: bytes) -> None:
    """What the gateway does for one upload: both images, then the prediction record."""
    client.put(f"/objects/{image_id}/original", content=original, headers={"Content-Type": "image/png"})
    client.put(f"/objects/{image_id}/processed", content=b"\xff\xd8\xff" + original,
               headers={"Content-Type": "image/jpeg"})
    assert client.put(f"/results/{image_id}", json={"label": "cat", "source": source}).status_code == 201


def test_user_uploads_survive_a_flood_of_test_uploads(client):
    # The FABRIC evidence scripts make ~130 test uploads; the old gallery only looked at the newest
    # 100 results and filtered tests out afterwards, so earlier real uploads vanished from it.
    users = [f"img_U{i}" for i in range(5)]
    for i, image_id in enumerate(users):
        _save_upload(client, image_id, "user", f"png-{i}".encode())
    for i in range(150):
        _save_upload(client, f"img_T{i}", "test", b"png-test")

    newest_100 = [r["imageId"] for r in client.get("/results?limit=100").json()["results"]]
    assert not set(users) & set(newest_100)  # The bug: unfiltered, they are out of reach.

    listed = client.get("/results?limit=50&source=user").json()["results"]
    assert [r["imageId"] for r in listed] == users[::-1]
    assert all(r["source"] == "user" for r in listed)
    assert len(client.get("/results?limit=3&source=user").json()["results"]) == 3
    assert len(client.get("/results?limit=100&source=test").json()["results"]) == 100

    # Every listed upload can be fetched back, also after a restart on the same volume.
    storage._object_paths.clear()
    for i, image_id in enumerate(users):
        assert client.get(f"/results/{image_id}").json()["label"] == "cat"
        assert client.get(f"/objects/{image_id}/original").content == f"png-{i}".encode()
        assert client.get(f"/objects/{image_id}/processed").content == b"\xff\xd8\xff" + f"png-{i}".encode()


def test_source_filter_reads_index_lines_written_before_the_field(client, tmp_path):
    # Index lines from the deployed 0.2.0 storage carry no source: the record decides, and a
    # record without one counts as a user upload.
    for image_id, record in [("img_A", {"source": "user"}), ("img_B", {"source": "test"}),
                             ("img_C", {})]:
        (tmp_path / "results" / f"{image_id}.json").write_text(json.dumps({**record, "imageId": image_id}))
    (tmp_path / "index" / "manifest.jsonl").write_text(
        "".join(json.dumps({"imageId": i, "savedAt": None}) + "\n" for i in ("img_A", "img_B", "img_C")))
    client.put("/results/img_D", json={"source": "user"})  # A new-style line after the old ones.

    ids = [r["imageId"] for r in client.get("/results?limit=10&source=user").json()["results"]]
    assert ids == ["img_D", "img_C", "img_A"]
    assert [r["imageId"] for r in client.get("/results?source=test").json()["results"]] == ["img_B"]


def test_unknown_source_filter_is_rejected(client):
    assert client.get("/results?source=admin").status_code == 400


@pytest.mark.parametrize("chunk", [1, 7, 64 * 1024])
def test_newest_lines_reads_backwards_across_chunk_boundaries(tmp_path, chunk):
    path = tmp_path / "index.jsonl"
    lines = [f'{{"imageId": "img_{i}", "pad": "{"x" * (i % 13)}"}}' for i in range(200)]
    path.write_text("\n".join(lines) + "\n")
    got = [line.decode() for line in storage._newest_lines(path, 1000, chunk=chunk)]
    assert got == lines[::-1]
    assert [line.decode() for line in storage._newest_lines(path, 3, chunk=chunk)] == lines[:-4:-1]
    path.write_text("\n".join(lines))  # No trailing newline: the last line still comes first.
    assert next(storage._newest_lines(path, 1, chunk=chunk)).decode() == lines[-1]


def test_filtered_listing_scans_a_bounded_number_of_index_lines(client, monkeypatch):
    monkeypatch.setattr(storage, "MAX_SCAN_LINES", 50)
    client.put("/results/img_OLD", json={"source": "user"})
    for i in range(60):
        client.put(f"/results/img_T{i}", json={"source": "test"})
    client.put("/results/img_NEW", json={"source": "user"})
    ids = [r["imageId"] for r in client.get("/results?limit=10&source=user").json()["results"]]
    assert ids == ["img_NEW"]  # img_OLD is 62 lines back, past the scan cap.


def test_newest_lines_skips_an_over_long_line_without_buffering_it(tmp_path):
    path = tmp_path / "index.jsonl"
    path.write_bytes(b"first\n" + b"x" * 50_000 + b"\nsecond\nthird\n")
    got = list(storage._newest_lines(path, 100, chunk=1000, max_line_bytes=4096))
    assert got == [b"third", b"second", b"first"]
    # An over-long first line (no newline before it) is dropped too.
    path.write_bytes(b"y" * 50_000 + b"\nonly\n")
    assert list(storage._newest_lines(path, 100, chunk=1000, max_line_bytes=4096)) == [b"only"]


def test_newest_lines_reads_at_most_max_bytes(tmp_path):
    path = tmp_path / "index.jsonl"
    path.write_bytes(b"".join(b"line%04d\n" % i for i in range(1000)))  # 9 bytes a line
    got = list(storage._newest_lines(path, 10_000, chunk=90, max_bytes=900))
    # 900 bytes hold the newest 100 lines; the oldest of them is held back, because when the
    # budget runs out the line at the start of what was read may be cut off.
    assert got == [b"line%04d" % i for i in range(999, 900, -1)]


def test_oversized_result_record_is_413(client):
    big = {"label": "cat", "pad": "x" * (storage.MAX_RESULT_BYTES + 1)}
    assert client.put("/results/img_BIG", json=big).status_code == 413
    assert client.get("/results/img_BIG").status_code == 404


def test_index_lines_stay_small_whatever_the_record_holds(client, tmp_path):
    client.put("/results/img_W", json={"createdAt": "z" * 30_000, "source": "admin" * 1000})
    line = json.loads((tmp_path / "index" / "manifest.jsonl").read_text().splitlines()[-1])
    assert line == {"imageId": "img_W", "savedAt": None, "source": "user"}
