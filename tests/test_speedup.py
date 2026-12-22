"""読み上げを速くする仕組み: Opus 圧縮キャッシュ・キャッシュの統計・声の先読み・uvloop"""

import asyncio
import io
import sys
import time

import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from discord import opus

import bot as bot_mod
import tts_pipeline
from config import ConfigError, load_config
from tts_pipeline import OpusClip, OpusClipAudio, SpeechSynthesizer, TTSItem, audio_source, encode_opus
from voicevox import VoicevoxClient, VoicevoxError


def _opus_loaded() -> bool:
    try:
        opus.Encoder()
    except Exception:
        return False
    return True


needs_opus = pytest.mark.skipif(not _opus_loaded(), reason="libopus が無い環境")


def _pcm(seconds: float) -> bytes:
    """48kHz stereo s16le の、音の入った PCM（無音だと Opus の出力が単純すぎて比較にならない）"""
    import math

    frames = int(48000 * seconds)
    out = bytearray()
    for i in range(frames):
        v = int(8000 * math.sin(2 * math.pi * 440 * i / 48000)).to_bytes(2, "little", signed=True)
        out += v + v
    return bytes(out)


def _discord_packets(pcm: bytes) -> list[bytes]:
    """discord.py が PCMAudio を再生するときに送る Opus パケット（VoiceClient.play と AudioPlayer の手順）"""
    encoder = opus.Encoder()  # play() は既定値の Encoder を再生ごとに作る
    source = discord.PCMAudio(io.BytesIO(pcm))
    packets = []
    while data := source.read():
        packets.append(encoder.encode(data, encoder.SAMPLES_PER_FRAME))
    return packets


# ------------------------------------------------------------------ #
# Opus 圧縮
# ------------------------------------------------------------------ #

@needs_opus
def test_encode_opus_sends_the_same_packets_as_discord_pcm_playback() -> None:
    pcm = _pcm(0.5) + b"\x01" * 1000  # 最後の 20ms に満たない端数は PCMAudio と同じく捨てる
    clip = encode_opus(pcm)
    assert clip is not None
    assert list(clip.packets) == _discord_packets(pcm)
    assert len(clip.packets) == 25
    assert clip.nbytes < len(pcm) / 4


def test_encode_opus_skips_audio_shorter_than_one_frame() -> None:
    assert encode_opus(b"\x00" * 100) is None


def test_opus_clip_audio_reads_packets_in_order() -> None:
    src = OpusClipAudio(OpusClip((b"a", b"b")))
    assert src.is_opus()
    assert [src.read(), src.read(), src.read()] == [b"a", b"b", b""]
    assert isinstance(audio_source(b"pcm"), discord.PCMAudio)
    assert isinstance(audio_source(OpusClip((b"a",))), OpusClipAudio)


class _Engine:
    def __init__(self) -> None:
        self.synth_calls = 0
        self.initialized: list[int] = []
        self.fail_init: set[int] = set()
        self.release = asyncio.Event()
        self.release.set()

    async def synthesis(self, text: str, speaker: int, speed: float = 1.0) -> bytes:
        self.synth_calls += 1
        await self.release.wait()
        return text.encode()

    async def initialize_speaker(self, speaker: int) -> None:
        if speaker in self.fail_init:
            raise VoicevoxError("boom")
        self.initialized.append(speaker)


@pytest.fixture
def real_pcm(monkeypatch: pytest.MonkeyPatch):
    """合成結果を本物の長さの PCM にする（文字ごとに長さを変えて区別する）"""
    async def fake_pcm(wav: bytes) -> bytes:
        return _pcm(0.1 * len(wav.decode()))

    monkeypatch.setattr(tts_pipeline, "wav_to_pcm", fake_pcm)


async def _drain(synth: SpeechSynthesizer) -> None:
    while synth._background:
        await asyncio.gather(*list(synth._background))


@needs_opus
async def test_cached_audio_is_compressed_to_opus_in_background(real_pcm: None) -> None:
    synth = SpeechSynthesizer(_Engine())
    first = await synth.synthesize(TTSItem("あい", 3, 1.0))
    second = await synth.synthesize(TTSItem("あいう", 3, 1.0))
    # 初回は待たせずに PCM で返す
    assert isinstance(first, bytes) and isinstance(second, bytes)
    pcm_total = synth.cache_bytes
    await _drain(synth)

    hit = await synth.synthesize(TTSItem("あい", 3, 1.0))
    assert isinstance(hit, OpusClip)
    assert list(hit.packets) == _discord_packets(first)  # 音は PCM のときと同じ
    assert synth.stats.compressed == 2
    assert synth.cache_bytes == sum(tts_pipeline.audio_nbytes(a) for a in synth.cache.values())
    assert synth.cache_bytes < pcm_total / 4
    # 圧縮で LRU の順番は変わらない（参照した「あい」が最新）
    assert list(synth.cache) == [("あいう", 3, 1.0), ("あい", 3, 1.0)]


@needs_opus
async def test_compression_does_not_overwrite_newer_audio(real_pcm: None) -> None:
    synth = SpeechSynthesizer(_Engine())
    await synth.synthesize(TTSItem("あい", 3, 1.0))
    key = ("あい", 3, 1.0)
    synth.cache_put(key, b"newer")  # 圧縮が終わる前に別の音声で上書き
    await _drain(synth)
    assert synth.cache[key] == b"newer"
    assert synth.cache_bytes == len(b"newer")


async def test_compression_failure_keeps_pcm(real_pcm: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_pcm: bytes) -> OpusClip:
        raise opus.OpusNotLoaded()

    monkeypatch.setattr(tts_pipeline, "encode_opus", broken)
    synth = SpeechSynthesizer(_Engine())
    pcm = await synth.synthesize(TTSItem("あい", 3, 1.0))
    await _drain(synth)
    assert synth.cache[("あい", 3, 1.0)] is pcm
    assert not synth._opus_available
    await synth.synthesize(TTSItem("うえ", 3, 1.0))
    assert not synth._background  # 以後は圧縮しない


# ------------------------------------------------------------------ #
# キャッシュの統計
# ------------------------------------------------------------------ #

async def test_stats_count_hits_shared_and_misses(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_pcm(wav: bytes) -> bytes:
        return wav

    monkeypatch.setattr(tts_pipeline, "wav_to_pcm", fake_pcm)
    engine = _Engine()
    engine.release.clear()
    synth = SpeechSynthesizer(engine)
    item = TTSItem("こんにちは", 3, 1.0)
    a = asyncio.create_task(synth.synthesize(item))
    await asyncio.sleep(0)
    b = asyncio.create_task(synth.synthesize(item))  # 合成中の同じ文を待つ
    await asyncio.sleep(0)
    engine.release.set()
    await asyncio.gather(a, b)
    await synth.synthesize(item)  # キャッシュから
    assert (synth.stats.misses, synth.stats.shared, synth.stats.hits) == (1, 1, 1)
    assert synth.stats.requests == 3
    assert engine.synth_calls == 1
    await asyncio.gather(*synth.cancel_all(), return_exceptions=True)


# ------------------------------------------------------------------ #
# 声の先読み
# ------------------------------------------------------------------ #

async def test_preload_initializes_each_voice_once_per_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _Engine()
    synth = SpeechSynthesizer(engine)
    synth.preload([3, 8, 3, 8])
    synth.preload([8])  # 先読みを頼んだばかりの声は頼まない
    await _drain(synth)
    assert engine.initialized == [3, 8]
    assert synth.stats.preloaded == [8, 3]

    now = time.monotonic()
    monkeypatch.setattr(tts_pipeline.time, "monotonic", lambda: now + tts_pipeline.PRELOAD_INTERVAL_SECONDS + 1)
    synth.preload([8])
    await _drain(synth)
    assert engine.initialized == [3, 8, 8]


async def test_preload_failure_is_ignored_and_other_voices_continue() -> None:
    engine = _Engine()
    engine.fail_init = {2}
    synth = SpeechSynthesizer(engine)
    synth.preload([2, 8])
    await _drain(synth)
    assert engine.initialized == [8]
    assert synth.stats.preloaded == [8]


async def test_preload_skips_voices_routed_to_fallback_and_engines_without_support() -> None:
    engine = _Engine()
    synth = SpeechSynthesizer(engine, fallback=_Engine())
    synth._primary_avoid_until[8] = time.monotonic() + 60  # 主 ENGINE で失敗中の声
    synth.preload([8])
    assert not synth._background

    class _NoInit:
        async def synthesis(self, text: str, speaker: int, speed: float = 1.0) -> bytes:
            return b""

    synth = SpeechSynthesizer(_NoInit())
    synth.preload([3])  # 先読みの無い ENGINE では何もしない
    assert not synth._background


async def test_warmup_counts_as_preloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_pcm(wav: bytes) -> bytes:
        return wav

    monkeypatch.setattr(tts_pipeline, "wav_to_pcm", fake_pcm)
    engine = _Engine()
    synth = SpeechSynthesizer(engine)
    await synth.warmup(TTSItem("接続しました", 3, 1.0))
    synth.preload([3])
    await _drain(synth)
    assert engine.initialized == []


async def test_initialize_speaker_request_accepts_204() -> None:
    seen: list[dict[str, str]] = []

    async def handler(request: web.Request) -> web.Response:
        seen.append(dict(request.query))
        return web.Response(status=204)

    app = web.Application()
    app.router.add_post("/initialize_speaker", handler)
    async with TestServer(app) as server:
        client = VoicevoxClient(str(server.make_url("")))
        try:
            await client.initialize_speaker(8)
        finally:
            await client.close()
    assert seen == [{"speaker": "8", "skip_reinit": "true"}]


def test_preload_speakers_config() -> None:
    assert load_config({}).preload_speakers is True
    assert load_config({"PRELOAD_SPEAKERS": "false"}).preload_speakers is False
    assert load_config({"PRELOAD_SPEAKERS": "true"}).preload_speakers is True
    with pytest.raises(ConfigError):
        load_config({"PRELOAD_SPEAKERS": "maybe"})


# ------------------------------------------------------------------ #
# uvloop
# ------------------------------------------------------------------ #

def _run_and_capture_loop(monkeypatch: pytest.MonkeyPatch) -> str:
    seen: list[str] = []

    async def fake_main() -> None:
        seen.append(type(asyncio.get_running_loop()).__module__)

    monkeypatch.setattr(bot_mod, "main", fake_main)
    bot_mod.run()
    return seen[0]


@pytest.mark.skipif(sys.platform == "win32", reason="uvloop は Windows に無い")
def test_run_uses_uvloop_when_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run_and_capture_loop(monkeypatch).startswith("uvloop")


def test_run_falls_back_to_asyncio_without_uvloop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "uvloop", None)  # import uvloop が ImportError になる
    assert _run_and_capture_loop(monkeypatch).startswith("asyncio")


async def test_preloads_from_separate_calls_do_not_overlap() -> None:
    """入室が続いても、先読みは前の読み込みが終わってから次を頼む"""
    running = 0
    peak = 0
    gate = asyncio.Event()

    class _Slow(_Engine):
        async def initialize_speaker(self, speaker: int) -> None:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await gate.wait()
            running -= 1
            self.initialized.append(speaker)

    engine = _Slow()
    synth = SpeechSynthesizer(engine)
    synth.preload([2])
    await asyncio.sleep(0)
    synth.preload([8])  # 2 の読み込み中に別の人が入室
    await asyncio.sleep(0)
    gate.set()
    await _drain(synth)
    assert peak == 1
    assert engine.initialized == [2, 8]
