"""AR scannability checker: the scanner's matcher on simulated photos."""

import dataclasses

import cv2
import numpy as np
import pytest

from app.processing import ar_check, wavecode
from app.processing import wavecode_styles as ws


def fingerprint_like(seed: int = 3, n: int = 1024) -> np.ndarray:
    """RGBA with labyrinth ridges in an ellipse: feature-rich like a real fingerprint."""
    rng = np.random.default_rng(seed)
    field = cv2.GaussianBlur(rng.normal(0, 1, (n, n)).astype(np.float32), (0, 0), 18)
    field = (field - field.mean()) / field.std()
    ridges = (np.sin(field * 9) > 0.15).astype(np.uint8)
    mask = np.zeros((n, n), np.uint8)
    cv2.ellipse(mask, (n // 2, n // 2), (int(n * 0.38), int(n * 0.47)), 0, 0, 360, 1, -1)
    rgba = np.zeros((n, n, 4), np.uint8)
    rgba[:, :, 3] = ridges * mask * 255
    return rgba


def png_bytes(img: np.ndarray) -> bytes:
    return cv2.imencode(".png", img)[1].tobytes()


def wavecode_gray(levels: list[int], style: str, **geometry) -> np.ndarray:
    ws.STYLES["_T"] = dataclasses.replace(
        dataclasses.replace(ws.STYLES[style], **geometry), code="_T"
    )
    try:
        _, bars = wavecode.build_bars(levels)
        return ar_check.artwork_gray(wavecode.render_png(bars, "_T"))
    finally:
        ws.STYLES.pop("_T", None)


def test_alpha_png_becomes_dark_ink_on_white():
    gray = ar_check.artwork_gray(png_bytes(fingerprint_like()))
    assert gray.dtype == np.uint8 and gray.ndim == 2
    assert gray.max() == 255 and gray.min() == 0
    assert ar_check.artwork_gray(b"not an image") is None


def test_fingerprint_is_good():
    result = ar_check.evaluate(ar_check.artwork_gray(png_bytes(fingerprint_like())))
    assert result["verdict"] == "TOT" and result["passed"] >= 7
    assert result["checkerVersion"] == ar_check.CHECKER_VERSION
    assert [c["code"] for c in result["cases"]] == [c for c, _, _ in ar_check.CASES]
    assert result["features"] > 500


def test_blank_artwork_cannot_be_scanned():
    result = ar_check.evaluate(np.full((500, 2125), 255, np.uint8))
    assert result["verdict"] == "KHONG_QUET_DUOC" and result["passed"] == 0
    assert result["features"] == 0 and len(result["cases"]) == 8


def test_classic_wavecode_is_good():
    gray = ar_check.artwork_gray(
        wavecode.render_png(wavecode.build_bars(ws.SAMPLE_LEVELS)[1], "CLASSIC")
    )
    assert ar_check.evaluate(gray)["verdict"] == "TOT"


@pytest.mark.parametrize(
    ("style", "field", "old", "new"),
    [("HAIRLINE", "bar_width_mm", 0.10, 0.14), ("OSCILLOSCOPE", "line_width_mm", 0.09, 0.13)],
)
def test_thicker_strokes_scan_better(style, field, old, new):
    """Geometry 2: the thin styles of geometry 1 were hard for the scanner."""
    levels = [0, 0, 2, 4, 5, 3, 4, 5, 1, 3, 3, 5, 3, 7, 6, 2, 0, 0]  # a real recording
    before = ar_check.evaluate(wavecode_gray(levels, style, **{field: old}))["passed"]
    after = ar_check.evaluate(wavecode_gray(levels, style, **{field: new}))["passed"]
    assert after >= 7 and after > before
    assert getattr(ws.STYLES[style], field) == new  # the presets use the new width


def test_size_sweep_reports_the_smallest_readable_width():
    gray = ar_check.artwork_gray(
        wavecode.render_png(wavecode.build_bars(ws.SAMPLE_LEVELS)[1], "CLASSIC")
    )
    result = ar_check.evaluate(gray, size_sweep=True, artwork_width_mm=8.5)
    widths = [row["widthPx"] for row in result["sizeSweep"]]
    assert widths == list(ar_check.SWEEP_WIDTHS)
    assert result["minWidthPx"] in widths and result["minWidthPx"] <= 260
    assert 10 < result["minPxPerMm"] < 40


def test_verdict_thresholds():
    def cases(n_ok: int, base: bool = True):
        out = [{"matched": base}] + [{"matched": i < n_ok - int(base)} for i in range(7)]
        return out

    assert ar_check.verdict_of(cases(8)) == "TOT"
    assert ar_check.verdict_of(cases(7)) == "TOT"
    assert ar_check.verdict_of(cases(5)) == "DAT"
    assert ar_check.verdict_of(cases(4)) == "YEU"
    assert ar_check.verdict_of(cases(6, base=False)) == "KHONG_QUET_DUOC"
