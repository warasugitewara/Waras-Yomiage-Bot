import asyncio
import io
import sys
import wave

import pytest

import tts_pipeline
from tts_pipeline import extract_discord_pcm as _extract_discord_pcm


def _make_wav(rate: int, channels: int, frames: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


def test_discord_format_is_passed_through() -> None:
    frames = bytes(range(8)) * 10
    assert _extract_discord_pcm(_make_wav(48000, 2, frames)) == frames


def test_other_format_falls_back() -> None:
    assert _extract_discord_pcm(_make_wav(24000, 1, b"\x00\x01" * 10)) is None


def test_empty_or_broken_falls_back() -> None:
    assert _extract_discord_pcm(_make_wav(48000, 2, b"")) is None
    assert _extract_discord_pcm(b"not a wav") is None


async def test_cancel_kills_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    """変換中にキャンセルされたら ffmpeg を終了させる（プロセスを置き去りにしない）"""
    procs: list[asyncio.subprocess.Process] = []
    started = asyncio.Event()
    real_exec = asyncio.create_subprocess_exec

    async def fake_exec(*args, **kwargs):
        # ffmpeg の代わりに、入力を読まずに居座るプロセスを起動する
        proc = await real_exec(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)
        procs.append(proc)
        started.set()
        return proc

    monkeypatch.setattr(tts_pipeline.asyncio, "create_subprocess_exec", fake_exec)
    task = asyncio.create_task(tts_pipeline.wav_to_pcm(_make_wav(24000, 1, b"\x00\x01" * 10)))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert procs[0].returncode is not None
