"""POST /v1/fingerprint/render-placement: the artwork cut to the engraving area."""

import json

import cv2
import numpy as np
import pytest
from conftest import PREFIX, SOURCE_ID, needs_potrace

from app.processing import placement
from app.schemas import EngraveArea

VERSION_PNG = PREFIX + "versions/v1/fingerprint_alpha.png"
# SIGNET_001_FP: 9 x 8 mm plate, a stone seat at the top left.
SIGNET_001 = {
    "boundary": {
        "type": "rounded_rect",
        "center": [0, 0],
        "size": [9.0, 8.0],
        "corner_radius": 0.9,
    },
    "forbiddenZones": [
        {"type": "circle", "center": [-3.55, 2.95], "radius": 1.4, "reason": "GEM_SLOT"}
    ],
}


def disk_artwork(n: int = 1024) -> np.ndarray:
    rgba = np.zeros((n, n, 4), np.uint8)
    cv2.circle(rgba, (n // 2, n // 2), int(n * 0.45), (0, 0, 0, 255), -1)
    rgba[::16, :, 3] = 0  # stripes so potrace has ridges to trace
    return rgba


@pytest.fixture
def version(store):
    png = cv2.imencode(".png", disk_artwork())[1].tobytes()
    store[VERSION_PNG] = (png, "image/png")
    manifest = {
        "kind": "FINGERPRINT",
        "versions": {
            "v1": {
                "versionId": "v1",
                "minEngraveSizeMm": 3.5,
                "alphaPng": {"key": VERSION_PNG, "widthPx": 1024, "heightPx": 1024},
                "vectorSvg": {"key": PREFIX + "versions/v1/fingerprint.svg"},
            }
        },
        "context": {"orderId": "7d0a9c52-1b3e-4f6a-8c21-5e9d4b7a1f30"},
    }
    store[PREFIX + "manifest.json"] = (json.dumps(manifest).encode(), "application/json")


def call(client, auth, placement_in, area=SIGNET_001, **over):
    body = {
        "sourceId": SOURCE_ID,
        "outputPrefix": PREFIX,
        "versionId": "v1",
        "placementId": "item-1",
        "placement": placement_in,
        "engraveArea": area,
        **over,
    }
    return client.post("/v1/fingerprint/render-placement", json=body, headers=auth)


@needs_potrace
def test_inside_the_plate_keeps_everything(client, auth, store, version):
    res = call(client, auth, {"centerMm": [0.6, -0.6], "sizeMm": 5, "rotationDeg": 0})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["visibleInkRatio"] == pytest.approx(1.0, abs=1e-3) and data["clipped"] is False
    svg_key, png_key = placement.placement_keys(PREFIX, "item-1")
    assert data["outputs"]["vectorSvg"]["key"] == svg_key and svg_key in store
    assert data["outputs"]["alphaPng"]["key"] == png_key and png_key in store
    assert b"<svg" in store[svg_key][0]
    doc = json.loads(store[PREFIX + "manifest.json"][0])
    rec = doc["placements"]["item-1"]
    assert rec["versionId"] == "v1" and rec["placement"]["sizeMm"] == 5
    assert doc["context"]["orderId"]  # other manifest content is kept


@needs_potrace
def test_overflow_and_stone_are_cut_away(client, auth, store, version):
    res = call(client, auth, {"centerMm": [-1.5, 1.2], "sizeMm": 11, "rotationDeg": 30})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["clipped"] is True and 0.3 < data["visibleInkRatio"] < 0.9
    png = store[placement.placement_keys(PREFIX, "item-1")[1]][0]
    alpha = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)[:, :, 3]
    original = disk_artwork()[:, :, 3]
    assert (alpha > 0).sum() < (original > 0).sum()


def test_too_small_and_mostly_outside_are_rejected(client, auth, store, version):
    small = call(client, auth, {"centerMm": [0, 0], "sizeMm": 3.0})
    assert small.status_code == 422 and small.json()["code"] == "PLACEMENT_TOO_SMALL"
    lower = call(client, auth, {"centerMm": [0, 0], "sizeMm": 3.0}, scaleMinMm=3.2)
    assert lower.status_code == 422 and "3.5 mm" in lower.json()["message"]  # the larger floor wins
    off = call(client, auth, {"centerMm": [-7, 6], "sizeMm": 4})
    assert off.status_code == 422 and off.json()["code"] == "PLACEMENT_MOSTLY_OUTSIDE"
    missing = call(client, auth, {"centerMm": [0, 0], "sizeMm": 5}, versionId="v9")
    assert missing.status_code == 422 and missing.json()["code"] == "VERSION_NOT_FOUND"
    bad = call(client, auth, {"centerMm": [0, 0], "sizeMm": 5}, placementId="../x")
    assert bad.status_code == 400


def test_engrave_area_shapes():
    def share(area: dict, center, size) -> float:
        inside = placement.inside_mask(200, center, size, 0, EngraveArea(**area))
        return float(inside.mean())

    rect = {"boundary": {"type": "rounded_rect", "center": [0, 0], "size": [4, 4]}}
    assert share(rect, [0, 0], 2) == pytest.approx(1.0)
    assert share(rect, [0, 0], 8) == pytest.approx(0.25, abs=0.02)
    minus = {
        "boundary": {
            "type": "rounded_rect_minus_disk",
            "rect": {"center": [0, 0], "size": [4, 4]},
            "minus_disk": {"center": [0, 0], "radius": 1},
        }
    }
    assert share(minus, [0, 0], 4) == pytest.approx(1 - np.pi / 16, abs=0.02)
    poly = {"boundary": {"type": "polygon", "polygon_mm": [[-2, -2], [2, -2], [0, 2]]}}
    assert share(poly, [0, 0], 4) == pytest.approx(0.5, abs=0.03)
    stone = {**rect, "forbiddenZones": [{"center": [0, 0], "radius": 1}]}
    assert share(stone, [0, 0], 4) == pytest.approx(1 - np.pi / 16, abs=0.02)


def test_invalid_areas_are_400(client, auth, store, version):
    p = {"centerMm": [0, 0], "sizeMm": 5}
    assert call(client, auth, p, area={"boundary": {"type": "polygon"}}).status_code == 400
    bad_rect = {"boundary": {"type": "rounded_rect", "center": [0, 0]}}
    assert call(client, auth, p, area=bad_rect).status_code == 400
    assert call(client, auth, {"centerMm": [0, 0], "sizeMm": 40}).status_code == 400
