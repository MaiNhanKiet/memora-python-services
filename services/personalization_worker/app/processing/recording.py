"""V3: any recording -> canonical WAV, and three seconds of it -> wavecode SVG. No storage."""

from __future__ import annotations

import base64
import binascii
import io
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from ..core.config import get_settings
from ..core.errors import (
    audio_duration_invalid,
    audio_silent,
    audio_too_large,
    audio_unreadable,
    invalid_request,
    segment_out_of_range,
    tool_unavailable,
)
from ..core.version import PROCESSOR_VERSION
from ..schemas import CleanAudioRequest, CleanAudioResponse, DrawWaveRequest, DrawWaveResponse
from . import wavecode
from .soundwave import (
    FFMPEG_MAX_DECODE_S,
    FFMPEG_TIMEOUT_S,
    MAX_DURATION_MS,
    MIN_DURATION_MS,
    SEGMENT_MS,
    segment_to_wav,
    window_rms,
)

RATE = 16000
MAX_AUDIO_BYTES = 10 * 1024 * 1024
# About -60 dBFS in the loudest of the windows: the noise of a quiet room, not a voice.
SILENCE_RMS = 0.001


def _decode_base64(value: str) -> bytes:
    if len(value) > (MAX_AUDIO_BYTES + 2) // 3 * 4:
        raise audio_too_large(f"The audio is larger than {MAX_AUDIO_BYTES} bytes.")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise invalid_request("Invalid request body: audioBase64") from exc


def _to_samples(data: bytes) -> np.ndarray:
    """Every format goes through FFmpeg, so the rate is always the same."""
    binary = get_settings().ffmpeg_binary
    exe = shutil.which(binary)
    if not exe:
        raise tool_unavailable("ffmpeg")
    with tempfile.TemporaryDirectory(prefix="rec-") as tmp:
        source = Path(tmp) / "raw.bin"
        source.write_bytes(data)
        # `file` only: a playlist inside an upload must not make FFmpeg open an address.
        command = [exe, "-nostdin", "-v", "error", "-protocol_whitelist", "file"]
        command += ["-i", str(source), "-vn", "-ac", "1", "-ar", str(RATE)]
        command += ["-t", str(FFMPEG_MAX_DECODE_S), "-f", "s16le", "-c:a", "pcm_s16le", "pipe:1"]
        try:
            result = subprocess.run(
                command, capture_output=True, timeout=FFMPEG_TIMEOUT_S, check=False
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise tool_unavailable("ffmpeg") from exc
    if result.returncode != 0 or len(result.stdout) < 2:
        raise audio_unreadable()
    pcm = np.frombuffer(result.stdout[: len(result.stdout) // 2 * 2], dtype="<i2")
    return pcm.astype(np.float32) / 32768.0


def _read_canonical(data: bytes) -> np.ndarray:
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            shape = (wf.getnchannels(), wf.getsampwidth(), wf.getframerate())
            frames = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError) as exc:
        raise invalid_request("audioBase64 is not a canonical recording") from exc
    if shape != (1, 2, RATE):
        raise invalid_request("audioBase64 is not a canonical recording")
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0


def _duration_ms(samples: np.ndarray) -> int:
    return round(len(samples) / RATE * 1000)


def clean(req: CleanAudioRequest) -> CleanAudioResponse:
    samples = _to_samples(_decode_base64(req.audioBase64))
    duration = _duration_ms(samples)
    if not MIN_DURATION_MS <= duration <= MAX_DURATION_MS:
        raise audio_duration_invalid(
            f"Measured duration {duration} ms is outside {MIN_DURATION_MS}..{MAX_DURATION_MS} ms."
        )
    if float(window_rms(samples, max(1, duration // 100)).max()) < SILENCE_RMS:
        raise audio_silent()
    return CleanAudioResponse(
        audioBase64=base64.b64encode(segment_to_wav(samples, RATE)).decode("ascii"),
        durationMs=duration,
        processorVersion=PROCESSOR_VERSION,
    )


def draw(req: DrawWaveRequest) -> DrawWaveResponse:
    samples = _read_canonical(_decode_base64(req.audioBase64))
    duration = _duration_ms(samples)
    if req.segmentStartMs + SEGMENT_MS > duration:
        raise segment_out_of_range(
            f"Segment {req.segmentStartMs}+{SEGMENT_MS} ms exceeds the duration {duration} ms."
        )
    first = req.segmentStartMs * RATE // 1000
    rms = window_rms(samples[first : first + SEGMENT_MS * RATE // 1000])
    if float(rms.max()) < SILENCE_RMS:
        raise audio_silent()
    levels, _ = wavecode.quantize_envelope(rms)
    _, bars = wavecode.build_bars(levels)
    return DrawWaveResponse(
        svg=wavecode.render_svg(bars, style=req.style),
        levels=levels,
        processorVersion=PROCESSOR_VERSION,
    )
