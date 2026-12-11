"""AR scannability of an engraving: the AR scanner's own matcher run on simulated photos.

The matcher (SIFT + ratio test + RANSAC homography + quad and template checks) must stay identical
to the AR scanner, so a verdict here predicts what a phone will do. Parameters live in this module;
change CHECKER_VERSION whenever one of them changes so stored results can be told apart.

Ported from the AR lab (MEMORA-AR-Test/ar-prototype/server.py: prepare_reference, locate,
similarity, quad_check, synth_frame, evaluate_reference).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

CHECKER_VERSION = "ar-sift-1"

# ---- scanner parameters (keep in step with the AR scanner) ----
SIFT_FEATURES = 1800
SIFT_CONTRAST = 0.023
SIFT_EDGE = 12
REFERENCE_SIZES = (240, 420, 680, 960)  # long side of each precomputed reference variant
REFERENCE_DARK = 180  # reference crop: pixels darker than this are ink
REFERENCE_PAD = 12
FRAME_MAX = 960  # camera frames are scaled so their long side is at most this
RATIO_TEST = 0.76
MIN_MATCHES = 12
RANSAC_PX = 3.5
MIN_INLIER_RATIO = 0.48
MIN_COVERAGE = 0.065
MIN_CORRELATION = 0.34
TEMPLATE_SIZE = 240

# ---- simulated photos ----
FRAME_W, FRAME_H = 960, 720
ART_FIT = (560, 380)  # the artwork fits this box at scale 1
METAL, INK = 185.0, 40.0
INVERTED_BG, INVERTED_INK = 85.0, 225.0
SEED = 7

CASES: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("STRAIGHT", "Chụp thẳng, rõ", {}),
    ("ROTATE_15", "Xoay 15°", {"angle": 15}),
    ("SMALL_45", "Nhỏ trong khung (45%)", {"scale": 0.45}),
    ("BLUR_NOISE", "Mờ + nhiễu", {"blur": 1.7, "noise": 11}),
    ("TILT_X_25", "Nghiêng ngang 25%", {"tilt": 0.25, "axis": "x"}),
    ("TILT_Y_25", "Nghiêng dọc 25%", {"tilt": 0.25, "axis": "y"}),
    ("INVERTED", "Khắc sáng trên nền tối", {"invert": True}),
    ("LOW_CONTRAST", "Tương phản thấp", {"contrast": 0.35}),
)
SWEEP_WIDTHS = (120, 160, 200, 260, 340, 440, 560)  # artwork width in a 960 px frame
SWEEP_CASES: tuple[dict[str, Any], ...] = (
    {},
    {"angle": 10},
    {"angle": 20},
    {"tilt": 0.2, "axis": "x"},
    {"blur": 1.4, "noise": 8},
)
SWEEP_PASS = 4  # a width counts as readable when at least 4 of the 5 sweep photos match

VERDICT_LABELS = {
    "TOT": "Tốt",
    "DAT": "Đạt",
    "YEU": "Yếu",
    "KHONG_QUET_DUOC": "Không quét được",
}


@dataclass
class Reference:
    image: np.ndarray  # cropped grayscale, dark ink on white
    width: int
    height: int
    corners: np.ndarray
    variants: list[tuple[int, bool, np.ndarray, np.ndarray]]  # size, inverted, points, descriptors
    small: np.ndarray
    source_width: int  # width of the artwork before cropping


class Matcher:
    """One SIFT detector and matcher; OpenCV objects are not shared across threads."""

    def __init__(self) -> None:
        self.sift = cv2.SIFT_create(
            nfeatures=SIFT_FEATURES, contrastThreshold=SIFT_CONTRAST, edgeThreshold=SIFT_EDGE
        )
        self.matcher = cv2.BFMatcher(cv2.NORM_L2)


# ---------------------------------------------------------------- reference
def artwork_gray(data: bytes) -> np.ndarray | None:
    """Artwork file -> grayscale with dark ink on white. An alpha PNG uses 255 - alpha."""
    img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None or img.size == 0:
        return None
    if img.ndim == 3 and img.shape[2] == 4:
        return (255 - img[:, :, 3]).astype(np.uint8)
    if img.ndim == 3:
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return img.astype(np.uint8)


def prepare_reference(full: np.ndarray, m: Matcher) -> Reference | None:
    """Crop the dark artwork out of a white image; precompute its SIFT variants (None: no ink)."""
    ys, xs = np.where(full < REFERENCE_DARK)
    if xs.size == 0:
        return None
    x0 = max(0, int(xs.min()) - REFERENCE_PAD)
    x1 = min(full.shape[1], int(xs.max()) + REFERENCE_PAD + 1)
    y0 = max(0, int(ys.min()) - REFERENCE_PAD)
    y1 = min(full.shape[0], int(ys.max()) + REFERENCE_PAD + 1)
    ref = full[y0:y1, x0:x1].copy()
    h, w = ref.shape
    variants = []
    for size in REFERENCE_SIZES:
        scale = size / max(h, w)
        interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
        img = cv2.resize(ref, (round(w * scale), round(h * scale)), interpolation=interp)
        for inverted in (False, True):
            kp, des = m.sift.detectAndCompute(255 - img if inverted else img, None)
            if des is not None and len(kp) >= MIN_MATCHES:
                variants.append((size, inverted, np.float32([k.pt for k in kp]) / scale, des))
    corners = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]]).reshape(-1, 1, 2)
    small = cv2.resize(ref, (TEMPLATE_SIZE, TEMPLATE_SIZE), interpolation=cv2.INTER_AREA)
    return Reference(ref, w, h, corners, variants, small.astype(np.float32), full.shape[1])


# ---------------------------------------------------------------- matcher (same as the scanner)
def _similarity(gray: np.ndarray, H: np.ndarray, R: Reference) -> float:
    try:
        inv = np.linalg.inv(H)
        warp = cv2.warpPerspective(
            gray,
            inv,
            (R.width, R.height),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=255,
        )
        test = cv2.resize(warp, (TEMPLATE_SIZE, TEMPLATE_SIZE), interpolation=cv2.INTER_AREA)
        a = cv2.GaussianBlur(R.small, (3, 3), 0.65)
        b = cv2.GaussianBlur(test.astype(np.float32), (3, 3), 0.65)
        if b.std() < 5:
            return 0.0
        return abs(float(cv2.matchTemplate(b, a, cv2.TM_CCOEFF_NORMED)[0, 0]))
    except (cv2.error, np.linalg.LinAlgError):
        return 0.0


def _quad(H: np.ndarray | None, shape: tuple[int, int], R: Reference) -> np.ndarray | None:
    if H is None or not np.isfinite(H).all():
        return None
    q = cv2.perspectiveTransform(R.corners, H).reshape(4, 2)
    h, w = shape
    if not np.isfinite(q).all() or not cv2.isContourConvex(q.astype(np.float32)):
        return None
    area = abs(cv2.contourArea(q.astype(np.float32)))
    if area < max(700, w * h * 0.002) or area > w * h * 0.96:
        return None
    sides = np.linalg.norm(np.roll(q, -1, axis=0) - q, axis=1)
    if min(sides) < 22 or max(sides) / max(1, min(sides)) > 8:
        return None
    if (q[:, 0] < -w * 0.12).any() or (q[:, 0] > w * 1.12).any():
        return None
    if (q[:, 1] < -h * 0.12).any() or (q[:, 1] > h * 1.12).any():
        return None
    return q


def frame_features(gray: np.ndarray, m: Matcher) -> tuple[np.ndarray, np.ndarray] | None:
    """SIFT points and descriptors of one frame (None: too few to match anything)."""
    kp, desc = m.sift.detectAndCompute(gray, None)
    if desc is None or len(kp) < MIN_MATCHES:
        return None
    return np.float32([k.pt for k in kp]), desc


def locate(
    gray: np.ndarray,
    R: Reference,
    m: Matcher,
    features: tuple[np.ndarray, np.ndarray] | None = None,
) -> dict[str, Any] | None:
    """Best match of the reference in one frame, or None (the scanner's SEARCH result).

    `features` are the frame's `frame_features`, computed once when one frame is matched
    against several references."""
    found = features if features is not None else frame_features(gray, m)
    if found is None:
        return None
    xy, desc = found
    best = None
    for _size, _inv, refpts, rd in R.variants:
        good: dict[int, Any] = {}
        for pair in m.matcher.knnMatch(rd, desc, k=2):
            if len(pair) != 2:
                continue
            a, b = pair
            if a.distance < RATIO_TEST * b.distance and (
                a.trainIdx not in good or a.distance < good[a.trainIdx].distance
            ):
                good[a.trainIdx] = a
        if len(good) < MIN_MATCHES:
            continue
        ms = list(good.values())
        src = np.float32([refpts[x.queryIdx] for x in ms])
        dst = np.float32([xy[x.trainIdx] for x in ms])
        H, mask = cv2.findHomography(src, dst, cv2.RANSAC, RANSAC_PX)
        if mask is None:
            continue
        inliers = mask.ravel().astype(bool)
        n = int(inliers.sum())
        ratio = n / len(ms)
        if n < MIN_MATCHES or ratio < MIN_INLIER_RATIO:
            continue
        coverage = abs(cv2.contourArea(cv2.convexHull(src[inliers]))) / (R.width * R.height)
        if coverage < MIN_COVERAGE:
            continue
        quad = _quad(H, gray.shape, R)
        if quad is None:
            continue
        corr = _similarity(gray, H, R)
        if corr < MIN_CORRELATION:
            continue
        conf = min(
            1.0,
            0.35 * min(n / 55, 1) + 0.25 * ratio + 0.20 * min(coverage / 0.35, 1) + 0.20 * corr,
        )
        if best is None or conf > best["confidence"]:
            best = {
                "inliers": n,
                "correlation": round(corr, 3),
                "confidence": round(conf, 3),
                "quad": quad,
            }
    return best


# ---------------------------------------------------------------- simulated photos
def synth_frame(
    ref: np.ndarray,
    *,
    angle: float = 0.0,
    scale: float = 1.0,
    width_px: float | None = None,
    blur: float = 0.6,
    noise: float = 4.0,
    tilt: float = 0.0,
    axis: str = "x",
    invert: bool = False,
    contrast: float = 1.0,
    seed: int = SEED,
) -> np.ndarray:
    """The engraving photographed on a metal-grey ring: 960x720 grayscale."""
    ink = (255 - ref.astype(np.float32)) / 255.0
    h, w = ink.shape
    k = width_px / w if width_px else min(ART_FIT[0] / w, ART_FIT[1] / h) * scale
    iw, ih = max(8.0, w * k), max(8.0, h * k)
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    pts = np.float32([[-iw / 2, -ih / 2], [iw / 2, -ih / 2], [iw / 2, ih / 2], [-iw / 2, ih / 2]])
    if tilt:  # the far edge shrinks, like a phone tilted over the ring
        f = 1 - tilt
        shrink = (
            [[f, f], [1, 1], [1, 1], [f, f]] if axis == "x" else [[f, 1], [f, 1], [1, 1], [1, 1]]
        )
        pts = pts * np.float32(shrink)
    a = np.deg2rad(angle)
    rot = np.float32([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
    dst = pts @ rot.T + np.float32([FRAME_W / 2, FRAME_H / 2])
    warped = cv2.warpPerspective(
        ink,
        cv2.getPerspectiveTransform(src, dst),
        (FRAME_W, FRAME_H),
        flags=cv2.INTER_AREA,
        borderValue=0,
    )
    if invert:
        frame = INVERTED_BG + warped * (INVERTED_INK - INVERTED_BG) * contrast
    else:
        frame = METAL - warped * (METAL - INK) * contrast
    frame = cv2.GaussianBlur(frame, (0, 0), blur)
    frame = frame + np.random.default_rng(seed).normal(0, noise, (FRAME_H, FRAME_W))
    return np.clip(frame, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------- verdict
def verdict_of(cases: list[dict[str, Any]]) -> str:
    passed = sum(c["matched"] for c in cases)
    base = bool(cases) and cases[0]["matched"]
    if not base:
        return "KHONG_QUET_DUOC"
    if passed >= 7:
        return "TOT"
    if passed >= 5:
        return "DAT"
    return "YEU"


def evaluate(
    gray: np.ndarray, *, size_sweep: bool = False, artwork_width_mm: float | None = None
) -> dict[str, Any]:
    """Verdict, per-case results and (optionally) the smallest readable size of an artwork."""
    m = Matcher()
    R = prepare_reference(gray, m)
    if R is None or not R.variants:
        return {
            "checkerVersion": CHECKER_VERSION,
            "verdict": "KHONG_QUET_DUOC",
            "label": VERDICT_LABELS["KHONG_QUET_DUOC"],
            "passed": 0,
            "total": len(CASES),
            "features": 0,
            "inkRatio": 0.0 if R is None else round(float((R.image < 128).mean()), 4),
            "cases": [
                {"code": c, "name": n, "matched": False, "inliers": 0, "correlation": None}
                for c, n, _ in CASES
            ],
            "sizeSweep": [] if size_sweep else None,
            "minWidthPx": None,
            "minPxPerMm": None,
        }
    cases = []
    for code, name, kw in CASES:
        hit = locate(synth_frame(R.image, **kw), R, m)
        cases.append(
            {
                "code": code,
                "name": name,
                "matched": hit is not None,
                "inliers": hit["inliers"] if hit else 0,
                "correlation": hit["correlation"] if hit else None,
            }
        )
    verdict = verdict_of(cases)
    out: dict[str, Any] = {
        "checkerVersion": CHECKER_VERSION,
        "verdict": verdict,
        "label": VERDICT_LABELS[verdict],
        "passed": sum(c["matched"] for c in cases),
        "total": len(cases),
        "features": max((len(p) for s, i, p, _ in R.variants if s == 680 and not i), default=0),
        "inkRatio": round(float((R.image < 128).mean()), 4),
        "cases": cases,
        "sizeSweep": None,
        "minWidthPx": None,
        "minPxPerMm": None,
    }
    if size_sweep:
        sweep = []
        for width in SWEEP_WIDTHS:
            ok = sum(
                locate(synth_frame(R.image, width_px=width, **kw), R, m) is not None
                for kw in SWEEP_CASES
            )
            sweep.append({"widthPx": width, "passed": ok, "total": len(SWEEP_CASES)})
        out["sizeSweep"] = sweep
        # Smallest width from which every larger width is readable too.
        minimum = None
        for row in reversed(sweep):
            if row["passed"] < SWEEP_PASS:
                break
            minimum = row["widthPx"]
        out["minWidthPx"] = minimum
        if minimum and artwork_width_mm:
            crop_mm = artwork_width_mm * R.width / max(1, R.source_width)
            out["minPxPerMm"] = round(minimum / crop_mm, 1) if crop_mm > 0 else None
    return out
