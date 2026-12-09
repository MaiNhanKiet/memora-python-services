"""Wavecode style presets: single source of truth (code, labels, decoder, geometry)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

StyleCode = Literal["CLASSIC", "HAIRLINE", "OSCILLOSCOPE"]
DEFAULT_STYLE: StyleCode = "CLASSIC"
# Version of the drawing geometry (stroke widths, line amplitude), not of the encoding. Files drawn
# with another version are re-rendered by render-wavecode instead of being reused.
# 1: HAIRLINE 0.10 mm, OSCILLOSCOPE 0.09 mm with peaks on the canvas edge.
# 2: HAIRLINE 0.14 mm, OSCILLOSCOPE 0.13 mm with the line amplitude kept inside the canvas (the thin
#    strokes of version 1 were hard for the AR scanner: HAIRLINE 0.9/8, OSCILLOSCOPE 3.8/8 photos).
GEOMETRY_VERSION = 2
SAMPLE_LEVELS = [3, 5, 6, 4, 2, 1, 4, 6, 7, 5, 3, 2, 4, 5, 6, 3, 2, 1]


@dataclass(frozen=True)
class WavecodeStyle:
    code: StyleCode
    name: str
    description: str
    decoder: Literal["BAR_HEIGHT", "PEAK_HEIGHT"]
    kind: Literal["BARS", "LINE"]
    bar_width_mm: float = 0.16
    centre_line: bool = False
    line_width_mm: float = 0.13
    line_margin_mm: float = 0.15


STYLES: dict[str, WavecodeStyle] = {
    s.code: s
    for s in (
        WavecodeStyle(
            "CLASSIC",
            "Cổ điển",
            "Các thanh bo tròn rộng 0,16 mm nối với nhau bằng một đường tâm mảnh.",
            "BAR_HEIGHT",
            "BARS",
            bar_width_mm=0.16,
            centre_line=True,
        ),
        WavecodeStyle(
            "HAIRLINE",
            "Nét mảnh",
            "Các thanh mảnh rộng 0,14 mm, không có đường tâm, trông thanh thoát hơn.",
            "BAR_HEIGHT",
            "BARS",
            bar_width_mm=0.14,
        ),
        WavecodeStyle(
            "OSCILLOSCOPE",
            "Sóng liền",
            "Một nét liền mạch rộng 0,13 mm đi qua các đỉnh sóng như màn hình dao động ký.",
            "PEAK_HEIGHT",
            "LINE",
        ),
    )
}
