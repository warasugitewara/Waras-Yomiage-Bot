"""読み上げの合成・再生パイプライン

- SpeechSynthesizer: VOICEVOX 合成 → PCM 変換、LRU キャッシュ（後から Opus に圧縮して保存）、
                     同一テキストの合成の共有（ギルド横断）、声のモデルの先読み
- PlaybackManager:   ギルドごとのメッセージキュー・PCM キューと、合成ワーカー・再生ワーカー
"""

import asyncio
import collections
import io
import sys
import time
import wave
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

import discord

from discord_helpers import voice_client_of
from voicevox import VoicevoxEngineError, VoicevoxError

if TYPE_CHECKING:
    from bot import YomiageBot

# 音声キャッシュの上限（件数と合計バイト数）。
# 合成直後は PCM（48kHz stereo s16le、1秒あたり約 192KB）で持ち、裏で Opus（1秒あたり約 16KB）に
# 圧縮して置き換える。圧縮後は同じメモリで約 12 倍の件数を覚えられるため、件数の上限を上げてある
PCM_CACHE_MAX = 1000
PCM_CACHE_MAX_BYTES = 64 * 1024 * 1024

# Opus への圧縮を同時に何件まで行うか（CPU を読み上げ以外に取られすぎないように）
OPUS_ENCODE_CONCURRENCY = 1

# 同じ声のモデルの先読みを再び頼むまでの間隔（秒）。ENGINE 側も読み込み済みなら何もしないが、
# 入退室のたびに問い合わせないようにする
PRELOAD_INTERVAL_SECONDS = 600.0

# VOICEVOX への同時合成リクエスト数（ギルド数が増えてもエンジン VM を過負荷にしない）
SYNTH_CONCURRENCY = 2
# 予備 ENGINE（CPU 版）への同時合成リクエスト数（CPU 合成は遅く、並べても速くならない）
FALLBACK_SYNTH_CONCURRENCY = 1

# 主 ENGINE で 5xx になった声を、予備 ENGINE へ直接回す時間（秒）。
# 主 ENGINE で失敗するのを毎回待たないため。期限が切れたら主 ENGINE を再び試す
PRIMARY_AVOID_SECONDS = 600.0

# ギルドごとのキュー長（メッセージは満杯なら最古を捨てる。PCM は2件まで先読み）
_MESSAGE_QUEUE_MAX = 50
_PCM_QUEUE_MAX = 2

CacheKey = tuple[str, int, float]

# bytes 1つあたりの Python オブジェクトの持ち分（キャッシュの大きさの見積もりに使う）
_BYTES_OVERHEAD = sys.getsizeof(b"")

# フォールバックの通知先（タイトル, 本文）
FallbackNotifier = Callable[[str, str], Awaitable[None]]


class SynthesisEngine(Protocol):
    """合成に使う ENGINE（VoicevoxClient が満たす）"""

    async def synthesis(self, text: str, speaker: int, speed: float = 1.0) -> bytes: ...


@dataclass(frozen=True)
class OpusClip:
    """Opus に圧縮した音声（20ms ごとのパケット列）。

    discord.py が PCM を再生するときと同じ設定・同じ区切りで圧縮しているため、
    送られるパケットは PCM をそのまま再生したときと同じになる（音は変わらない）。
    """
    packets: tuple[bytes, ...]

    @property
    def nbytes(self) -> int:
        return sum(len(p) for p in self.packets) + _BYTES_OVERHEAD * len(self.packets)


# キャッシュ・再生キューに積む音声（合成直後の PCM か、圧縮済みの Opus）
Audio = bytes | OpusClip


def audio_nbytes(audio: Audio) -> int:
    return len(audio) if isinstance(audio, bytes) else audio.nbytes


def encode_opus(pcm: bytes) -> OpusClip | None:
    """PCM（48kHz stereo s16le）を、discord.py が再生時に行うのと同じ方法で Opus に圧縮する。

    - VoiceClient.play() は再生のたびに既定設定の opus.Encoder を新しく作る → ここでも毎回新しく作る
    - PCMAudio は 20ms（3840 バイト）に満たない最後の端数を読まずに終わる → ここでも捨てる
    libopus を読み込めない環境や、20ms に満たない音声では None（PCM のまま使う）。
    CPU を使う同期処理なので asyncio.to_thread で呼ぶ（libopus の呼び出し中は GIL を手放す）。
    """
    from discord import opus

    frame = opus.Encoder.FRAME_SIZE
    if len(pcm) < frame:
        return None
    encoder = opus.Encoder()
    packets = tuple(
        encoder.encode(pcm[i:i + frame], opus.Encoder.SAMPLES_PER_FRAME)
        for i in range(0, len(pcm) - frame + 1, frame)
    )
    return OpusClip(packets)


class OpusClipAudio(discord.AudioSource):
    """圧縮済みの Opus パケットを順に渡す音源（discord.py は再エンコードせずに送る）"""

    def __init__(self, clip: OpusClip):
        self._packets = iter(clip.packets)

    def read(self) -> bytes:
        return next(self._packets, b"")

    def is_opus(self) -> bool:
        return True


def audio_source(audio: Audio) -> discord.AudioSource:
    if isinstance(audio, OpusClip):
        return OpusClipAudio(audio)
    # discord.PCMAudio はチャンネルのビットレート（128kbps等）を
    # discord.py のOpusエンコーダが自動参照するため指定不要
    return discord.PCMAudio(io.BytesIO(audio))


@dataclass
class CacheStats:
    """読み上げキャッシュの使われ方（起動からの累計）"""
    hits: int = 0      # キャッシュから再生（合成なし）
    shared: int = 0    # 同じ文を合成中だったので、その結果を待って再生
    misses: int = 0    # 新しく合成
    compressed: int = 0  # Opus に圧縮して保存し直した件数
    preloaded: list[int] = field(default_factory=list)  # 先読みを頼んだ声（新しい順に最大20）

    @property
    def requests(self) -> int:
        return self.hits + self.shared + self.misses


@dataclass
class TTSItem:
    """キューに積む読み上げ1件分のデータ（enqueue時点で解決済み）"""
    text: str
    speaker_id: int
    speed: float

    @property
    def cache_key(self) -> CacheKey:
        return (self.text, self.speaker_id, self.speed)


def extract_discord_pcm(wav_bytes: bytes) -> bytes | None:
    """WAV が既に Discord 形式（48kHz stereo s16le 非圧縮）ならヘッダを除いた PCM を返す。
    形式が異なる・解析できない・空の場合は None（FFmpeg 変換へフォールバック）。
    """
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getcomptype()) != (48000, 2, 2, "NONE"):
                return None
            pcm = w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return None
    return pcm or None


async def wav_to_pcm(wav_bytes: bytes) -> bytes:
    """VOICEVOX出力WAVをDiscord用PCM(48kHz stereo s16le)に変換する。
    VOICEVOX に 48kHz stereo を指定しているため通常はヘッダ除去のみで済む。
    それ以外の形式（旧エンジン等）の場合のみ FFmpeg で変換する。
    変換は合成時に1回だけ実行し、結果をキャッシュする。
    再生ワーカーは discord.PCMAudio で直接再生するため FFmpeg プロセスを起動しない。

    ffmpeg が異常終了した場合や出力が空の場合は RuntimeError を送出する。
    これを怠ると空の PCM がキャッシュに保存され、同じテキストが以後ずっと
    無音再生になってしまう。
    """
    pcm = extract_discord_pcm(wav_bytes)
    if pcm is not None:
        return pcm

    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-i", "pipe:0",
        "-f", "s16le", "-ar", "48000", "-ac", "2",
        "-threads", "1",
        "-loglevel", "error", "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        pcm, stderr = await proc.communicate(wav_bytes)
    except BaseException:
        # キャンセル（/leave・終了時）で ffmpeg を置き去りにしない
        if proc.returncode is None:
            proc.kill()
            await asyncio.shield(proc.wait())
        raise
    if proc.returncode != 0 or not pcm:
        detail = stderr.decode("utf-8", errors="replace").strip() or "出力が空です"
        raise RuntimeError(f"ffmpeg 変換に失敗しました（code={proc.returncode}）: {detail}")
    return pcm


class SpeechSynthesizer:
    """テキストを Discord 再生用 PCM に変換する（キャッシュ・合成共有つき、ギルド横断で1つ）

    合成は次の順に試す（fallback 未設定なら 2 を飛ばす）:
      1. 主 ENGINE（GPU）で指定の声
      2. 予備 ENGINE（CPU）で指定の声
      3. 主 ENGINE で既定の声（default_speaker）
    3 で読んだ音声は指定の声の結果ではないため、キャッシュしない。
    """

    def __init__(
        self,
        voicevox: SynthesisEngine,
        fallback: SynthesisEngine | None = None,
        default_speaker: int | None = None,
        notify: FallbackNotifier | None = None,
    ):
        self.voicevox = voicevox
        self.fallback = fallback
        self.default_speaker = default_speaker
        self._notify = notify
        # speaker_id → 主 ENGINE を避ける期限（time.monotonic()）
        self._primary_avoid_until: dict[int, float] = {}

        # 音声 LRU キャッシュ (text, speaker_id, speed) → PCM（48kHz stereo s16le）か Opus
        # キャッシュヒット時は VOICEVOX 合成・変換のいずれも省略
        self.cache: collections.OrderedDict[CacheKey, Audio] = collections.OrderedDict()
        self.cache_bytes = 0
        self.stats = CacheStats()

        # Opus 圧縮・先読みなど、どのギルドにも属さない裏の処理（GC で消えないよう参照を持つ）
        self._background: set[asyncio.Task[None]] = set()
        self._encode_sem = asyncio.Semaphore(OPUS_ENCODE_CONCURRENCY)
        # libopus を読み込めなかったら以後は圧縮しない（PCM のまま保存する）
        self._opus_available = True
        # speaker_id → 次に先読みを頼んでよい時刻（time.monotonic()）
        self._preload_after: dict[int, float] = {}
        # 先読みは呼び出しをまたいで1件ずつ（別の人の入室で頼んだ分も、前の読み込みを待ってから）
        self._preload_lock = asyncio.Lock()

        # in-flight dedup: 合成中キーを共有 Task で管理（ギルド横断共有）
        # 同じ (text, speaker_id, speed) が既に合成中なら Task を shield して待つ。
        # Task はどのギルドのワーカーにも所有されないため、/leave でワーカーが
        # キャンセルされても合成は継続し、他ギルドの待機が停止しない
        self.in_flight: dict[CacheKey, asyncio.Task[Audio]] = {}
        self._sem = asyncio.Semaphore(SYNTH_CONCURRENCY)
        self._fallback_sem = asyncio.Semaphore(FALLBACK_SYNTH_CONCURRENCY)

    def cached(self, key: CacheKey) -> Audio | None:
        """キャッシュにあれば返し、LRU の最新に移す（await を挟まないので安全）"""
        audio = self.cache.get(key)
        if audio is not None:
            self.cache.move_to_end(key)
        return audio

    async def synthesize(self, item: TTSItem) -> Audio:
        """item の音声を返す。キャッシュ → 合成中の共有 Task → 新規合成の順に使う。
        shield により呼び出し側のキャンセルは共有 Task へ伝播しない。
        """
        audio = self.cached(item.cache_key)
        if audio is not None:
            self.stats.hits += 1
            return audio
        if item.cache_key in self.in_flight:
            self.stats.shared += 1
        else:
            self.stats.misses += 1
        return await asyncio.shield(self.get_or_start(item))

    def get_or_start(self, item: TTSItem) -> asyncio.Task[Audio]:
        """item の共有合成 Task を返す。未開始なら開始する"""
        key = item.cache_key
        task = self.in_flight.get(key)
        if task is None:
            task = asyncio.create_task(self._synthesize(item), name="tts-shared-synthesis")
            self.in_flight[key] = task
            task.add_done_callback(lambda t, k=key: self._on_done(k, t))
        return task

    def _on_done(self, key: CacheKey, task: asyncio.Task[Audio]) -> None:
        if self.in_flight.get(key) is task:
            del self.in_flight[key]
        # 待機ワーカーが全員キャンセル済みでも "exception was never retrieved" を出さない
        if not task.cancelled():
            task.exception()

    async def _synthesize(self, item: TTSItem) -> Audio:
        """VOICEVOX 合成 → PCM 変換し、キャッシュへ保存して返す"""
        wav_bytes, exact = await self._synthesize_wav(item)
        pcm_bytes = await wav_to_pcm(wav_bytes)
        # キャッシュ更新（VC切断に関わらず次回のために保存）。既定の声で代わりに読んだ音声は
        # 保存しない（保存すると、その文がキャッシュから消えるまで既定の声のままになる）
        if exact:
            self._store(item.cache_key, pcm_bytes)
        # 初回はすぐ再生できる PCM を返す（圧縮は裏で行い、再生を待たせない）
        return pcm_bytes

    def _store(self, key: CacheKey, pcm: bytes) -> None:
        """PCM をキャッシュに保存し、裏で Opus に圧縮して置き換える"""
        self.cache_put(key, pcm)
        if self._opus_available and key in self.cache:
            self._spawn(self._compress(key, pcm), name="tts-opus-encode")

    def _spawn(self, coro: Awaitable[None], *, name: str) -> None:
        task = asyncio.ensure_future(coro)
        task.set_name(name)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _compress(self, key: CacheKey, pcm: bytes) -> None:
        """キャッシュの PCM を Opus に置き換える（その間に別の音声で上書き・破棄されていたら何もしない）"""
        async with self._encode_sem:
            if self.cache.get(key) is not pcm:
                return
            try:
                clip = await asyncio.to_thread(encode_opus, pcm)
            except Exception as e:  # libopus が無いなど。PCM のまま使い続ける
                self._opus_available = False
                print(f"[TTS] Opus 圧縮を使えないため、キャッシュは PCM のまま保存します: {e!r}")
                return
        if clip is None or self.cache.get(key) is not pcm:
            return
        # 同じキーへの代入は LRU の順番を変えない
        self.cache[key] = clip
        self.cache_bytes += clip.nbytes - len(pcm)
        self.stats.compressed += 1

    def _primary_avoided(self, speaker_id: int) -> bool:
        until = self._primary_avoid_until.get(speaker_id)
        if until is None:
            return False
        if time.monotonic() >= until:
            del self._primary_avoid_until[speaker_id]
            return False
        return True

    async def _synthesize_wav(self, item: TTSItem) -> tuple[bytes, bool]:
        """フォールバック順に合成し、(WAV, 指定の声で合成できたか) を返す。
        すべて失敗したら最後のエラーを送出する。
        """
        speaker = item.speaker_id
        errors: list[str] = []
        # 主 ENGINE が接続エラー・タイムアウトなら、既定の声で再試行しても無駄なので飛ばす
        primary_reachable = True

        if self.fallback is None or not self._primary_avoided(speaker):
            try:
                async with self._sem:
                    return await self.voicevox.synthesis(item.text, speaker, item.speed), True
            except VoicevoxEngineError as e:
                errors.append(f"主 ENGINE: {e}")
                if self.fallback is not None:
                    self._primary_avoid_until[speaker] = time.monotonic() + PRIMARY_AVOID_SECONDS
                    await self._report(
                        "VOICEVOX 主 ENGINE で合成失敗",
                        f"speaker={speaker} を {int(PRIMARY_AVOID_SECONDS // 60)} 分間 予備 ENGINE で合成します: {e}",
                    )
            except VoicevoxError as e:
                errors.append(f"主 ENGINE: {e}")
                primary_reachable = False

        if self.fallback is not None:
            try:
                async with self._fallback_sem:
                    return await self.fallback.synthesis(item.text, speaker, item.speed), True
            except VoicevoxError as e:
                errors.append(f"予備 ENGINE: {e}")

        default = self.default_speaker
        if default is not None and default != speaker and primary_reachable:
            try:
                async with self._sem:
                    wav = await self.voicevox.synthesis(item.text, default, item.speed)
            except VoicevoxError as e:
                errors.append(f"既定の声: {e}")
            else:
                await self._report(
                    "VOICEVOX 既定の声で代替",
                    f"speaker={speaker} を合成できず、既定の声（speaker={default}）で読みました: "
                    + " / ".join(errors),
                )
                return wav, False

        raise VoicevoxError(" / ".join(errors) or "VOICEVOX 合成に失敗しました")

    async def _report(self, title: str, description: str) -> None:
        print(f"[VOICEVOX FALLBACK] {title}: {description}")
        if self._notify is not None:
            try:
                await self._notify(title, description)
            except Exception as e:  # 通知の失敗で読み上げを止めない
                print(f"[VOICEVOX FALLBACK] 通知に失敗: {e}")

    def cache_put(self, key: CacheKey, audio: Audio) -> None:
        """音声を LRU キャッシュに保存し、件数・合計バイト数の上限まで古い順に破棄する"""
        old = self.cache.pop(key, None)
        if old is not None:
            self.cache_bytes -= audio_nbytes(old)
        size = audio_nbytes(audio)
        if size > PCM_CACHE_MAX_BYTES:
            return  # 単体で上限を超える音声はキャッシュしない
        self.cache[key] = audio
        self.cache_bytes += size
        while len(self.cache) > PCM_CACHE_MAX or self.cache_bytes > PCM_CACHE_MAX_BYTES:
            _, evicted = self.cache.popitem(last=False)
            self.cache_bytes -= audio_nbytes(evicted)

    async def warmup(self, item: TTSItem) -> None:
        """起動直後に1件合成してキャッシュし、VOICEVOX エンジンのモデルを温める"""
        if item.cache_key in self.cache:
            return
        wav = await self.voicevox.synthesis(item.text, item.speaker_id, item.speed)
        self._store(item.cache_key, await wav_to_pcm(wav))
        self._preload_after[item.speaker_id] = time.monotonic() + PRELOAD_INTERVAL_SECONDS

    def preload(self, speaker_ids: Iterable[int]) -> None:
        """声のモデルを主 ENGINE に先に読み込ませる（その人の最初の読み上げで待たないように）。

        VOICEVOX はその声で初めて合成するときにモデルを読み込むため、最初の1件だけ遅れる
        （CPU 版の実測で約 0.8 秒）。VC に入った人の声を先に読み込ませておけば、この待ちが
        最初の発言に乗らない。音声そのものは変わらない。ENGINE が先読みに対応していない・
        失敗した場合は何もしない（従来どおり最初の合成で読み込まれる）。
        """
        initialize = getattr(self.voicevox, "initialize_speaker", None)
        if initialize is None:
            return
        now = time.monotonic()
        todo = [
            sp for sp in dict.fromkeys(speaker_ids)
            if self._preload_after.get(sp, 0.0) <= now and not self._primary_avoided(sp)
        ]
        if not todo:
            return
        for sp in todo:
            self._preload_after[sp] = now + PRELOAD_INTERVAL_SECONDS
        self._spawn(self._preload(initialize, todo), name="voicevox-preload")

    async def _preload(self, initialize: Callable[[int], Awaitable[None]], speakers: list[int]) -> None:
        # ENGINE はモデルの読み込みを1つずつ行うので、こちらも（別の呼び出しの分も含めて）順に頼む
        for sp in speakers:
            try:
                async with self._preload_lock:
                    await initialize(sp)
            except VoicevoxError as e:
                print(f"[TTS] 声の先読みに失敗（speaker={sp}、読み上げ時に読み込まれます）: {e}")
                continue
            self.stats.preloaded = [sp, *(x for x in self.stats.preloaded if x != sp)][:20]

    def cancel_all(self) -> list[asyncio.Task]:
        """共有合成 Task・裏の処理をキャンセルし、完了待ち用に返す（完了時コールバックで in_flight から外れる）"""
        tasks: list[asyncio.Task] = [t for t in self.in_flight.values() if not t.done()]
        tasks += [t for t in self._background if not t.done()]
        for t in tasks:
            t.cancel()
        return tasks


class PlaybackManager:
    """ギルドごとの読み上げキューと、合成ワーカー・再生ワーカーを管理する"""

    def __init__(self, bot: "YomiageBot", synthesizer: SpeechSynthesizer):
        self.bot = bot
        self.synthesizer = synthesizer

        # guild_id → asyncio.Queue[TTSItem]  (メッセージキュー)
        self._queues: dict[int, asyncio.Queue[TTSItem]] = {}

        # guild_id → asyncio.Queue[Audio]  (再生待ち音声キュー、最大2件先読み)
        self._pcm_queues: dict[int, asyncio.Queue[Audio]] = {}

        # guild_id → (synthesizer_task, player_task)
        self._workers: dict[int, tuple[asyncio.Task[None] | None, asyncio.Task[None] | None]] = {}

    def message_queue(self, guild_id: int) -> asyncio.Queue[TTSItem]:
        if guild_id not in self._queues:
            self._queues[guild_id] = asyncio.Queue(maxsize=_MESSAGE_QUEUE_MAX)
        return self._queues[guild_id]

    def pcm_queue(self, guild_id: int) -> asyncio.Queue[Audio]:
        if guild_id not in self._pcm_queues:
            self._pcm_queues[guild_id] = asyncio.Queue(maxsize=_PCM_QUEUE_MAX)
        return self._pcm_queues[guild_id]

    def enqueue(self, guild_id: int, item: TTSItem) -> None:
        """メッセージキューに積む（満杯なら最古を捨てる）"""
        q = self.message_queue(guild_id)
        if q.full():
            try:
                q.get_nowait()
                # 捨てた要素も処理済みとして数え、未完了カウンタのずれを防ぐ
                q.task_done()
            except asyncio.QueueEmpty:
                pass
        q.put_nowait(item)
        self.ensure_workers(guild_id)

    def ensure_workers(self, guild_id: int) -> None:
        synth, play = self._workers.get(guild_id, (None, None))
        if synth is None or synth.done():
            synth = asyncio.create_task(self.synthesis_worker(guild_id), name=f"synth-{guild_id}")
        if play is None or play.done():
            play = asyncio.create_task(self.player_worker(guild_id), name=f"player-{guild_id}")
        self._workers[guild_id] = (synth, play)

    def stop(self, guild_id: int) -> None:
        """合成ワーカーと再生ワーカーをキャンセルしてキューを空にする"""
        synth, play = self._workers.pop(guild_id, (None, None))
        if synth:
            synth.cancel()
        if play:
            play.cancel()
        queues: tuple[asyncio.Queue[TTSItem] | None, asyncio.Queue[Audio] | None] = (
            self._queues.pop(guild_id, None),
            self._pcm_queues.pop(guild_id, None),
        )
        for q in queues:
            if q:
                while not q.empty():
                    try:
                        q.get_nowait()
                        q.task_done()
                    except Exception:
                        pass

    def cancel_all(self) -> list[asyncio.Task[None]]:
        """全ギルドのワーカーをキャンセルし、完了待ち用に返す"""
        tasks: list[asyncio.Task[None]] = []
        for synth, play in self._workers.values():
            for task in (synth, play):
                if task and not task.done():
                    task.cancel()
                    tasks.append(task)
        return tasks

    async def synthesis_worker(self, guild_id: int) -> None:
        """メッセージキューからTTSItemを取り出し、PCMに変換してPCMキューに積む"""
        msg_q = self.message_queue(guild_id)
        pcm_q = self.pcm_queue(guild_id)
        while True:
            item = await msg_q.get()
            try:
                guild = self.bot.get_guild(guild_id)
                if guild is None or guild.voice_client is None:
                    continue

                pcm_bytes = await self.synthesizer.synthesize(item)

                # 合成後にVC接続を確認（合成中に切断された場合は再生をスキップ）
                if guild.voice_client is None:
                    continue

                await pcm_q.put(pcm_bytes)
            except VoicevoxError as e:
                print(f"[VOICEVOX ERROR] {e}")
                await self.bot.webhook.send(
                    "warning", "VOICEVOX 合成エラー", str(e),
                    context={"guild_id": str(guild_id)},
                )
            except Exception as e:
                print(f"[SYNTH ERROR] {e}")
                await self.bot.webhook.send(
                    "error", "合成タスク エラー", exc=e,
                    context={"guild_id": str(guild_id)},
                )
            finally:
                msg_q.task_done()

    async def player_worker(self, guild_id: int) -> None:
        """音声キューから取り出してVCで直接再生する（FFmpegプロセス不要。Opus 圧縮済みなら再エンコードもしない）"""
        pcm_q = self.pcm_queue(guild_id)
        loop = asyncio.get_running_loop()
        while True:
            pcm = await pcm_q.get()
            try:
                guild = self.bot.get_guild(guild_id)
                vc = voice_client_of(guild) if guild else None
                if vc and vc.is_connected():
                    event = asyncio.Event()
                    play_error: list[Exception | None] = [None]

                    def _after(err, *, _ev=event, _eh=play_error):
                        _eh[0] = err
                        loop.call_soon_threadsafe(_ev.set)

                    vc.play(audio_source(pcm), after=_after)
                    await event.wait()
                    if play_error[0]:
                        raise play_error[0]
                elif vc is not None:
                    # VoiceClient は残っているが音声接続が切れている（discord.py が再接続中など）
                    print(f"[PLAYER] 音声接続が切れているため再生をスキップしました（guild={guild_id}）")
            except Exception as e:
                print(f"[PLAYER ERROR] {e}")
                await self.bot.webhook.send(
                    "warning", "再生エラー", exc=e,
                    context={"guild_id": str(guild_id)},
                )
            finally:
                pcm_q.task_done()
