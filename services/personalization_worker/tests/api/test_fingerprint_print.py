"""V3: /v1/fingerprint/clean and /draw. Bytes in, bytes out."""

import base64
import re

import cv2
import numpy as np
import pytest
from conftest import needs_potrace

from app.processing import fingerprint as fp
from app.processing.fingerprint_print import keep_finger

CLEAN = "/v1/fingerprint/clean"
DRAW = "/v1/fingerprint/draw"
SHAPES = ["NATURAL", "CIRCLE", "HEART", "SQUARE"]


def print_of(width: float = 78, height: float = 118, period: float = 9) -> np.ndarray:
    """A whorl as the AS608 sees it: 256 x 288 grey pixels, a ridge every 9, some noise."""
    y, x = np.mgrid[0:288, 0:256].astype(np.float32)
    dx, dy = x - 128, y - 144
    rings = np.hypot(dx * 1.25, dy * 1.08) + 0.12 * dx * np.sin(dy / 26)
    ridges = np.cos(2 * np.pi * rings / period)
    finger = (dx / width) ** 2 + (dy / height) ** 2 <= 1
    grey = np.where(finger & (ridges > 0.05), 70, 215).astype(np.float32)
    grey += np.random.default_rng(7).normal(0, 9, grey.shape)
    return cv2.GaussianBlur(np.clip(grey, 0, 255).astype(np.uint8), (3, 3), 0)


def encoded(image: np.ndarray, kind: str = ".bmp") -> str:
    ok, data = cv2.imencode(kind, image)
    assert ok
    return base64.b64encode(data.tobytes()).decode("ascii")


def clean(client, auth, image: str):
    return client.post(CLEAN, json={"imageBase64": image}, headers=auth)


def draw(client, auth, image: str, **over):
    return client.post(DRAW, json={"imageBase64": image, **over}, headers=auth)


def refused(response, status: int, code: str) -> None:
    assert (response.status_code, response.json()["code"]) == (status, code), response.text


@pytest.fixture
def cleaned(client, auth) -> str:
    response = clean(client, auth, encoded(print_of()))
    assert response.status_code == 200, response.text
    return response.json()["data"]["imageBase64"]


def test_clean_answers_the_ridges_only(client, auth, store, cleaned):
    png = cv2.imdecode(np.frombuffer(base64.b64decode(cleaned), np.uint8), cv2.IMREAD_UNCHANGED)
    assert png.shape == (2048, 2048)
    assert set(np.unique(png)) == {0, 255}
    assert 0.1 < (png == 0).mean() < 0.6
    assert clean(client, auth, encoded(print_of())).json()["data"]["imageBase64"] == cleaned
    assert store == {}


@pytest.mark.parametrize("period", [7, 8, 9, 10, 11, 12])
def test_clean_keeps_every_ridge_and_nothing_around_the_finger(monkeypatch, period):
    monkeypatch.setattr(fp, "crop_to_fingerprint", lambda binary, padding=0: binary)
    grey = print_of(period=period)
    image = cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR)
    everything, _ = fp.clean_binary_info(image, lambda binary: binary)
    kept, _ = fp.clean_binary_info(image, lambda binary: keep_finger(binary, image))
    y, x = np.mgrid[0:288, 0:256]
    distance = ((x - 128) / 78) ** 2 + ((y - 144) / 118) ** 2
    finger, around = distance <= 1, distance > 1.35
    assert (kept[finger] == 0).sum() >= 0.98 * (everything[finger] == 0).sum()
    # The noise of the sensor is in there without it.
    assert (everything[around] == 0).sum() > 1000
    assert (kept[around] == 0).sum() < 30


def test_clean_drops_the_dirt_beside_the_finger(client, auth, cleaned):
    image = print_of()
    cv2.ellipse(image, (20, 272), (12, 8), 0, 0, 360, 60, -1)
    for x, y in ((14, 20), (240, 30), (236, 262), (12, 180)):
        cv2.circle(image, (x, y), 2, 60, -1)
    dirty = clean(client, auth, encoded(image)).json()["data"]["imageBase64"]

    def pixels(png: str) -> np.ndarray:
        return cv2.imdecode(np.frombuffer(base64.b64decode(png), np.uint8), cv2.IMREAD_UNCHANGED)

    # Dirt that stayed would move the crop, and the whole print with it.
    assert (pixels(dirty) != pixels(cleaned)).mean() < 0.02


def test_clean_finds_no_finger_in_the_noise_of_the_sensor(client, auth):
    noise = np.random.default_rng(7).normal(215, 9, (288, 256))
    empty = cv2.GaussianBlur(np.clip(noise, 0, 255).astype(np.uint8), (3, 3), 0)
    refused(clean(client, auth, encoded(empty)), 422, "FINGERPRINT_REGION_NOT_FOUND")


def test_clean_refuses_what_is_not_a_print(client, auth):
    refused(
        clean(client, auth, encoded(np.full((288, 256), 220, np.uint8))),
        422,
        "FINGERPRINT_REGION_NOT_FOUND",
    )
    refused(
        clean(client, auth, base64.b64encode(b"BMnot an image").decode()), 422, "IMAGE_UNREADABLE"
    )
    refused(clean(client, auth, "%%%"), 400, "INVALID_REQUEST")
    refused(clean(client, auth, ""), 400, "INVALID_REQUEST")
    response = client.post(CLEAN, json={"imageBase64": encoded(print_of())})
    refused(response, 401, "UNAUTHORIZED")


@needs_potrace
@pytest.mark.parametrize("shape", SHAPES)
def test_draw_is_the_same_every_time(client, auth, store, cleaned, shape):
    first = draw(client, auth, cleaned, shape=shape, sizeMm=4.3)
    assert first.status_code == 200, first.text
    svg = first.json()["data"]["svg"]
    assert re.search(r'<svg width="4\.3mm" height="4\.3mm" [^>]*viewBox="0 0 1000 1000"', svg)
    assert "<path" in svg and "<text" not in svg
    assert draw(client, auth, cleaned, shape=shape, sizeMm=4.3).json()["data"]["svg"] == svg
    assert store == {}


@needs_potrace
def test_draw_follows_frame_and_size(client, auth, cleaned):
    svgs = {draw(client, auth, cleaned, shape=shape).json()["data"]["svg"] for shape in SHAPES}
    assert len(svgs) == 4 and not any("mm" in svg for svg in svgs)
    natural = draw(client, auth, cleaned).json()["data"]["svg"]
    assert natural in svgs


def test_a_small_drawing_shows_less_of_the_print(client, auth, cleaned):
    from app.processing.fingerprint_design import MIN_COVERAGE, MIN_RIDGE_MM
    from app.processing.fingerprint_print import fit_frame

    base = cv2.imdecode(np.frombuffer(base64.b64decode(cleaned), np.uint8), cv2.IMREAD_GRAYSCALE)
    large, small = (fit_frame(base, "CIRCLE", size).framed for size in (8, 2.5))
    assert small.ridge_width_ratio > large.ridge_width_ratio
    for framed, size in ((large, 8), (small, 2.5)):
        assert framed.coverage >= MIN_COVERAGE
        assert framed.ridge_width_ratio * size >= MIN_RIDGE_MM


@pytest.mark.parametrize("shape", SHAPES)
def test_a_turn_and_a_zoom_always_fit_the_frame(cleaned, shape):
    from app.processing.fingerprint_design import MIN_COVERAGE, MIN_RIDGE_MM
    from app.processing.fingerprint_print import fit_frame, turn_print

    base = cv2.imdecode(np.frombuffer(base64.b64decode(cleaned), np.uint8), cv2.IMREAD_GRAYSCALE)
    for turn, zoom in ((0, 1.0), (-35, 1.0), (90, 2.0), (180, 3.0)):
        fitted = fit_frame(turn_print(base, turn), shape, 4.3, zoom)
        assert fitted.min_zoom <= fitted.zoom <= fitted.max_zoom
        assert fitted.zoom == max(zoom, fitted.min_zoom) or fitted.zoom == fitted.max_zoom
        assert fitted.framed.coverage >= MIN_COVERAGE
        assert fitted.framed.ridge_width_ratio * 4.3 >= MIN_RIDGE_MM


def test_a_print_turns_clockwise():
    from app.processing.fingerprint_print import turn_print

    base = np.full((2048, 2048), 255, np.uint8)
    base[:300, 900:1100] = 0
    turned = turn_print(base, 90)
    assert (turned[900:1100, -300:] == 0).mean() > 0.95
    assert (turned[:300, 900:1100] == 0).mean() < 0.05
    assert set(np.unique(turn_print(base, 20))) == {0, 255}
    assert turn_print(base, 0) is base


@needs_potrace
def test_draw_says_what_it_drew(client, auth, cleaned):
    plain = draw(client, auth, cleaned, shape="HEART", sizeMm=6).json()["data"]
    assert (plain["turnDeg"], plain["zoom"]) == (0, plain["minZoom"])
    same = draw(client, auth, cleaned, shape="HEART", sizeMm=6, turnDeg=0, zoom=plain["zoom"])
    assert same.json()["data"] == plain
    turned = draw(client, auth, cleaned, shape="HEART", sizeMm=6, turnDeg=25, zoom=2).json()["data"]
    assert (turned["turnDeg"], turned["zoom"]) == (25, 2)
    assert turned["svg"] != plain["svg"] and 'width="6mm"' in turned["svg"]


@pytest.mark.parametrize("over", [{"turnDeg": 181}, {"zoom": 0.9}, {"zoom": 3.1}])
def test_draw_refuses_a_turn_or_zoom_out_of_range(client, auth, cleaned, over):
    refused(draw(client, auth, cleaned, **over), 400, "INVALID_REQUEST")


def test_draw_refusals(client, auth, cleaned):
    refused(draw(client, auth, cleaned, sizeMm=0.5), 422, "PLACEMENT_TOO_SMALL")
    thin = np.full((2048, 2048), 255, np.uint8)
    cv2.line(thin, (100, 1024), (1900, 1024), 0, 12)
    refused(
        draw(client, auth, encoded(thin, ".png"), shape="SQUARE"), 422, "FRAME_COVERAGE_TOO_LOW"
    )
    blank = np.full((2048, 2048), 255, np.uint8)
    refused(draw(client, auth, encoded(blank, ".png")), 422, "FRAME_COVERAGE_TOO_LOW")
    # Only what `clean` answers.
    refused(draw(client, auth, encoded(print_of())), 400, "INVALID_REQUEST")
    refused(draw(client, auth, cleaned, shape="STAR"), 400, "INVALID_REQUEST")
    refused(draw(client, auth, cleaned, sizeMm=-1), 400, "INVALID_REQUEST")
