"""V3: /v1/soundwave/clean and /draw. Bytes in, bytes out."""

import base64
import io
import subprocess
import wave

import numpy as np
import pytest
from conftest import FFMPEG, needs_ffmpeg

CLEAN = "/v1/soundwave/clean"
DRAW = "/v1/soundwave/draw"
pytestmark = needs_ffmpeg


def wav(seconds: float, rate: int = 44100, channels: int = 2, gain: float = 0.6) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    tone = np.sin(2 * np.pi * 220 * t) * (0.25 + 0.75 * np.abs(np.sin(2 * np.pi * 0.7 * t))) * gain
    pcm = np.repeat((tone * 32767).astype("<i2"), channels)
    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return out.getvalue()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def convert(data: bytes, *codec: str) -> bytes:
    command = [FFMPEG, "-v", "error", "-i", "pipe:0", *codec, "pipe:1"]
    return subprocess.run(command, input=data, capture_output=True, check=True).stdout


def clean(client, auth, data: bytes):
    return client.post(CLEAN, json={"audioBase64": b64(data)}, headers=auth)


def draw(client, auth, audio: str, start: int = 0, style: str = "CLASSIC"):
    body = {"audioBase64": audio, "segmentStartMs": start, "style": style}
    return client.post(DRAW, json=body, headers=auth)


def refused(response, status: int, code: str) -> None:
    assert (response.status_code, response.json()["code"]) == (status, code), response.text


@pytest.mark.parametrize(
    "codec",
    [
        None,
        ("-f", "mp3"),
        ("-c:a", "libopus", "-f", "webm"),
        ("-c:a", "libopus", "-f", "ogg"),
        ("-c:a", "aac", "-f", "adts"),
    ],
)
def test_clean_answers_the_canonical_recording(client, auth, store, codec):
    data = wav(5) if codec is None else convert(wav(5), *codec)
    response = clean(client, auth, data)
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    audio = base64.b64decode(body["audioBase64"])
    with wave.open(io.BytesIO(audio)) as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) == (1, 2, 16000)
    assert body["durationMs"] == round((len(audio) - 44) / 32)
    assert abs(body["durationMs"] - 5000) < 120
    assert store == {}


@pytest.mark.parametrize("seconds", [2.9, 31])
def test_clean_refuses_a_wrong_duration(client, auth, seconds):
    refused(clean(client, auth, wav(seconds)), 422, "AUDIO_DURATION_INVALID")


def test_clean_refuses_what_is_not_a_recording(client, auth):
    refused(clean(client, auth, b"not audio at all"), 422, "AUDIO_UNREADABLE")
    refused(clean(client, auth, wav(5, gain=0)), 422, "AUDIO_SILENT")
    bad = client.post(CLEAN, json={"audioBase64": "%%%"}, headers=auth)
    refused(bad, 400, "INVALID_REQUEST")
    refused(client.post(CLEAN, json={"audioBase64": b64(wav(5))}), 401, "UNAUTHORIZED")


def test_clean_never_follows_a_playlist(client, auth):
    playlist = b"#EXTM3U\n#EXT-X-TARGETDURATION:9\n#EXTINF:9,\nhttp://127.0.0.1:9/a.ts\n"
    refused(clean(client, auth, playlist), 422, "AUDIO_UNREADABLE")


def test_clean_refuses_a_large_file(client, auth, monkeypatch):
    monkeypatch.setattr("app.processing.recording.MAX_AUDIO_BYTES", 1000)
    refused(clean(client, auth, wav(5)), 413, "AUDIO_TOO_LARGE")


def test_draw_is_the_same_every_time_and_follows_segment_and_style(client, auth, store):
    audio = clean(client, auth, wav(8)).json()["data"]["audioBase64"]
    first = draw(client, auth, audio).json()["data"]
    assert first == draw(client, auth, audio).json()["data"]
    assert "<svg" in first["svg"] and len(first["levels"]) == 18
    assert draw(client, auth, audio, 2100).json()["data"]["levels"] != first["levels"]
    line = draw(client, auth, audio, 0, "OSCILLOSCOPE").json()["data"]
    assert line["levels"] == first["levels"] and line["svg"] != first["svg"]
    assert store == {}


def test_draw_refusals(client, auth):
    audio = clean(client, auth, wav(5)).json()["data"]["audioBase64"]
    assert draw(client, auth, audio, 2000).status_code == 200
    refused(draw(client, auth, audio, 2001), 422, "SEGMENT_OUT_OF_RANGE")
    refused(draw(client, auth, b64(wav(5))), 400, "INVALID_REQUEST")
    refused(draw(client, auth, audio, 0, "OTHER"), 400, "INVALID_REQUEST")


def test_draw_refuses_silence_inside_a_recording(client, auth):
    data = np.frombuffer(wav(8, 16000, 1)[44:], dtype="<i2").copy()
    data[: 4 * 16000] = 0
    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(data.tobytes())
    audio = clean(client, auth, out.getvalue()).json()["data"]["audioBase64"]
    refused(draw(client, auth, audio, 0), 422, "AUDIO_SILENT")
    assert draw(client, auth, audio, 4500).status_code == 200
