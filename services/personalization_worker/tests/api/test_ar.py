"""POST /v1/ar/check, /v1/ar/target and /v1/ar/scan."""

import base64
import json

import cv2
import numpy as np
import pytest
from conftest import PREFIX, SOURCE_ID

from app.processing import ar_check, wavecode
from app.processing.wavecode_styles import SAMPLE_LEVELS

ORDER_ID = "7d0a9c52-1b3e-4f6a-8c21-5e9d4b7a1f30"
RING_ITEM_ID = "c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f"
ART_KEY = PREFIX + "wavecode-classic_alpha.png"


@pytest.fixture
def artwork(store):
    png = wavecode.render_png(wavecode.build_bars(SAMPLE_LEVELS)[1], "CLASSIC")
    store[ART_KEY] = (png, "image/png")
    return png


def check(client, auth, **over):
    body = {"sourceId": SOURCE_ID, "outputPrefix": PREFIX, "artworkKey": ART_KEY, **over}
    return client.post("/v1/ar/check", json=body, headers=auth)


def test_check_scores_and_stores_a_report(client, auth, store, artwork):
    res = check(client, auth, artworkSizeMm=[8.5, 2.0])
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["status"] == "READY" and data["verdict"] == "TOT" and data["reused"] is False
    assert data["total"] == 8 and len(data["cases"]) == 8 and data["sizeSweep"] is None
    assert data["checkerVersion"] == ar_check.CHECKER_VERSION
    report_key = data["outputs"]["report"]["key"]
    assert report_key.startswith(PREFIX + "ar-check/") and report_key in store
    stored = json.loads(store[report_key][0])
    assert stored["verdict"] == "TOT" and stored["artwork"]["key"] == ART_KEY


def test_same_artwork_reuses_the_report(client, auth, store, artwork):
    first = check(client, auth).json()["data"]
    second = check(client, auth).json()["data"]
    assert second["reused"] is True and second["verdict"] == first["verdict"]
    assert second["cases"] == first["cases"]
    assert second["outputs"]["report"]["key"] == first["outputs"]["report"]["key"]


def test_new_artwork_bytes_are_checked_again(client, auth, store, artwork):
    check(client, auth)
    blank = np.zeros((500, 2125, 4), np.uint8)
    store[ART_KEY] = (cv2.imencode(".png", blank)[1].tobytes(), "image/png")
    data = check(client, auth).json()["data"]
    assert data["reused"] is False and data["verdict"] == "KHONG_QUET_DUOC"


def test_size_sweep_option(client, auth, store, artwork):
    data = check(client, auth, includeSizeSweep=True, artworkSizeMm=[8.5, 2.0]).json()["data"]
    assert len(data["sizeSweep"]) == len(ar_check.SWEEP_WIDTHS)
    assert data["minWidthPx"] and data["minPxPerMm"]
    assert "-sweep-8.5mm" in data["outputs"]["report"]["key"]


def test_check_errors(client, auth, store, artwork):
    assert check(client, {}).status_code == 401
    outside = check(client, auth, artworkKey="personalization/other/x.png")
    assert outside.status_code == 400 and outside.json()["code"] == "INVALID_REQUEST"
    missing = check(client, auth, artworkKey=PREFIX + "missing.png")
    assert missing.status_code == 404 and missing.json()["code"] == "OBJECT_NOT_FOUND"
    store[PREFIX + "broken.png"] = (b"not a png", "image/png")
    broken = check(client, auth, artworkKey=PREFIX + "broken.png")
    assert broken.status_code == 422 and broken.json()["code"] == "IMAGE_UNREADABLE"
    assert check(client, auth, artworkSizeMm=[0, 2]).status_code == 400


def target(client, auth, **over):
    body = {
        "orderId": ORDER_ID,
        "ringItemId": RING_ITEM_ID,
        "kind": "SOUNDWAVE",
        "templateCode": "BAR_001_SW",
        "artworkKey": ART_KEY,
        "artworkSizeMm": [8.5, 2.0],
        "sourceId": SOURCE_ID,
        **over,
    }
    return client.post("/v1/ar/target", json=body, headers=auth)


def test_target_writes_reference_and_descriptor(client, auth, store, artwork):
    res = target(client, auth)
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    prefix = f"personalization/ar/{ORDER_ID}/{RING_ITEM_ID}/"
    assert data["targetPrefix"] == prefix and data["arCheck"]["verdict"] == "TOT"
    png_key, json_key = prefix + "target.png", prefix + "target.json"
    assert data["outputs"]["targetPng"]["key"] == png_key and png_key in store
    ref = cv2.imdecode(np.frombuffer(store[png_key][0], np.uint8), cv2.IMREAD_UNCHANGED)
    assert ref.ndim == 2 and ref[0, 0] == 255 and ref.min() < 128  # dark ink on white, cropped
    doc = json.loads(store[json_key][0])
    assert doc["scheme"] == "MEMORA_AR_TARGET_v1" and doc["kind"] == "SOUNDWAVE"
    assert doc["reference"]["ink"] == "dark-on-white"
    w_mm, h_mm = doc["reference"]["sizeMm"]
    assert 8.0 < w_mm <= 8.5 and 1.8 < h_mm <= 2.0  # crop of the 8.5 x 2.0 mm canvas


def test_target_errors(client, auth, store, artwork):
    blank = np.zeros((500, 2125, 4), np.uint8)
    store[PREFIX + "blank.png"] = (cv2.imencode(".png", blank)[1].tobytes(), "image/png")
    empty = target(client, auth, artworkKey=PREFIX + "blank.png")
    assert empty.status_code == 422 and empty.json()["code"] == "ARTWORK_EMPTY"
    assert target(client, auth, orderId="not-a-uuid").status_code == 400
    assert target(client, auth, kind="INITIALS").status_code == 400
    assert target(client, auth, templateCode="bar 001").status_code == 400
    assert target(client, {}).status_code == 401


def _jpeg_b64(gray):
    return base64.b64encode(cv2.imencode(".jpg", gray, [cv2.IMWRITE_JPEG_QUALITY, 90])[1]).decode()


def scan(client, auth, frame, targets):
    body = {"frameBase64": frame, "targets": targets}
    return client.post("/v1/ar/scan", json=body, headers=auth)


@pytest.fixture
def two_targets(client, auth, store, artwork):
    from app.processing import ar_service

    ar_service.clear_reference_cache()
    target(client, auth)
    fp = ar_check.artwork_gray(store[ART_KEY][0])
    other = np.full((400, 400), 255, np.uint8)
    cv2.circle(other, (200, 200), 150, 0, 6)
    cv2.putText(other, "X7", (110, 250), cv2.FONT_HERSHEY_SIMPLEX, 4, 0, 12)
    store[PREFIX + "other.png"] = (cv2.imencode(".png", other)[1].tobytes(), "image/png")
    png_key = f"personalization/ar/{ORDER_ID}/{RING_ITEM_ID}/target.png"
    yield fp, [{"id": "other", "key": PREFIX + "other.png"}, {"id": "ring", "key": png_key}]
    ar_service.clear_reference_cache()


def test_scan_finds_the_ring_in_a_frame(client, auth, two_targets):
    art, targets = two_targets
    frame = ar_check.synth_frame(art, angle=12, tilt=0.15)
    missing = {"id": "gone", "key": PREFIX + "missing.png"}
    res = scan(client, auth, _jpeg_b64(frame), [*targets, missing])
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["matched"] is True and data["targetId"] == "ring"
    assert data["confidence"] > 0.3 and data["inliers"] >= ar_check.MIN_MATCHES
    assert len(data["quad"]) == 4 and data["skipped"] == ["gone"]
    assert (data["frameWidth"], data["frameHeight"]) == (frame.shape[1], frame.shape[0])
    big = cv2.resize(frame, (1920, 1440))  # scaled to 960 for matching, quad in frame pixels
    data = scan(client, auth, _jpeg_b64(big), targets).json()["data"]
    assert data["targetId"] == "ring" and max(x for x, _ in data["quad"]) > 960


def test_scan_without_the_ring_does_not_match(client, auth, two_targets):
    _art, targets = two_targets
    blank = np.full((720, 960), 128, np.uint8)
    data = scan(client, auth, _jpeg_b64(blank), targets).json()["data"]
    assert data["matched"] is False and data["targetId"] is None and data["quad"] is None


def test_scan_errors(client, auth, two_targets):
    _art, targets = two_targets
    frame = _jpeg_b64(np.full((10, 10), 128, np.uint8))
    assert scan(client, {}, frame, targets).status_code == 401
    assert scan(client, auth, frame, []).status_code == 400
    assert scan(client, auth, frame, [{"id": "x", "key": "other/x.png"}]).status_code == 400
    bad = scan(client, auth, "@@not-base64@@@@", targets)
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_REQUEST"
    junk = scan(client, auth, base64.b64encode(b"not an image at all").decode(), targets)
    assert junk.status_code == 422 and junk.json()["code"] == "IMAGE_UNREADABLE"
