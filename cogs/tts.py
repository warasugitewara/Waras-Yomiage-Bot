"""TTS Cog — 読み上げ機能の全コマンドとイベントハンドラ（合成・再生は tts_pipeline）"""

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from channel_store import ChannelStore
from config import get_config
from discord_helpers import GuildOnlyCog, send_chunks, send_group_usage
from discord_helpers import listen_permission_error as _listen_permission_error
from discord_helpers import require_guild as _require_guild
from discord_helpers import voice_client_of as _voice_client
from speakers import SpeakerCatalog
from text_filter import filter_message
from tts_pipeline import PlaybackManager, SpeechSynthesizer, TTSItem
from voicevox import VoicevoxClient

if TYPE_CHECKING:
    from bot import YomiageBot

# 名前読み上げ時の名前の最大文字数（長い表示名で本文が埋もれないように）
_NAME_MAX_LEN = 20

class _TrackedVoiceClient(discord.VoiceClient):
    """接続を最終的に片付けたとき（cleanup）だけ on_cleanup を呼ぶ VoiceClient。

    discord.py は音声接続が切れると、いったん VC から抜けて入り直す（disconnect(cleanup=False)
    → 再接続）。このとき Bot 自身の on_voice_state_update にも「VC から抜けた」が届くため、
    それを切断とみなすと再接続のたびに読み上げチャンネルが消えてしまう。cleanup は
    切断が確定したとき（/leave・管理者による切断・再接続の断念）にだけ呼ばれる。

    on_cleanup は接続に成功してから設定する。最初の接続がタイムアウトしたときも discord.py は
    cleanup を呼ぶため、事前に /listen add した読み上げチャンネルまで消してしまわないようにする。
    """

    on_cleanup: Callable[[int], None] | None = None

    def cleanup(self) -> None:
        super().cleanup()
        if self.on_cleanup is not None:
            self.on_cleanup(self.guild.id)


class TTS(GuildOnlyCog):
    def __init__(self, bot: "YomiageBot"):
        self.bot = bot
        config = get_config()
        self.voicevox = VoicevoxClient(config.voicevox_url)
        self.voicevox_fallback = (
            VoicevoxClient(config.voicevox_fallback_url) if config.voicevox_fallback_url else None
        )
        self.channel_store = ChannelStore()
        # 辞書・サーバー設定は Dictionary / ServerSettings Cog と共有するため bot 側で管理
        self.word_dict = bot.word_dict
        self.guild_settings = bot.guild_settings

        self._config = config
        self.default_speaker = config.default_speaker
        self.default_speed = config.default_speed
        self.max_length = config.max_text_length

        # UserVoiceStore は bot 側で管理し、Owner Cog と共有
        self.user_voice = bot.user_voice_store

        # 合成（キャッシュ・合成共有、ギルド横断）と、ギルドごとの再生キュー・ワーカー
        self.synthesizer = SpeechSynthesizer(
            self.voicevox,
            fallback=self.voicevox_fallback,
            default_speaker=config.default_speaker,
            notify=self._notify_fallback,
        )
        self.playback = PlaybackManager(bot, self.synthesizer)

        # guild_id → speed(float)
        self._speed: dict[int, float] = {}

        # guild_id → auto-leave task（誰もいなくなったら5秒後に退出）
        self._auto_leave_tasks: dict[int, asyncio.Task] = {}

        # guild_id → 自動参加の排他ロック（同時入室で二重接続しないため）
        self._autojoin_locks: dict[int, asyncio.Lock] = {}

        # guild_id → 直前に読み上げたメッセージの発言者ID（連続投稿時は名前を省略する）
        self._last_author: dict[int, int] = {}

        # スピーカー一覧キャッシュ（初回取得後に保持。/reload_speakers で取り直す）
        # 許可判定は self._config を都度参照する（テストで設定を差し替えられるように）
        self.speakers = SpeakerCatalog(self.voicevox, lambda sid: self._config.is_speaker_allowed(sid))

        # ウォームアップ Task の参照（GC による途中消失を防ぎ、unload 時にキャンセルする）
        self._warmup_task: asyncio.Task[None] | None = None

        # unload 後（シャットダウン時の VC 切断など）は VoiceClient の cleanup で状態を触らない
        self._unloaded = False

    async def cog_load(self):
        """Cog 読み込み完了後にウォームアップタスクを起動する"""
        self._warmup_task = asyncio.create_task(self._warmup(), name="voicevox-warmup")

    async def cog_unload(self):
        """シャットダウン: タスクキャンセル → gather → in_flight クリア → セッションクローズ"""
        self._unloaded = True
        # 1. 全タスクをキャンセル
        tasks: list[asyncio.Task] = list(self.playback.cancel_all())
        for task in self._auto_leave_tasks.values():
            if not task.done():
                task.cancel()
                tasks.append(task)
        if self._warmup_task and not self._warmup_task.done():
            self._warmup_task.cancel()
            tasks.append(self._warmup_task)

        # 2. 共有合成 Task をキャンセル（完了時コールバックで in_flight から外れる）
        tasks.extend(self.synthesizer.cancel_all())

        # 3. キャンセルが処理されるまで待機（finally ブロックの実行を保証）
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        # 4. VoicevoxClient セッションをクローズ（タスク終了後）
        await self.voicevox.close()
        if self.voicevox_fallback is not None:
            await self.voicevox_fallback.close()

    async def _notify_fallback(self, title: str, description: str) -> None:
        """合成のフォールバックを Webhook に通知する（同じタイトルはクールダウンで間引かれる）"""
        await self.bot.webhook.send("warning", title, description)

    async def _warmup(self):
        """起動後に短文を事前合成してキャッシュ & VOICEVOXエンジンのモデルをウォームアップする"""
        await asyncio.sleep(3)  # Bot接続が安定するまで待機
        try:
            await self.synthesizer.warmup(TTSItem("接続しました", self.default_speaker, self.default_speed))
            print("[TTS] VOICEVOXウォームアップ完了（「接続しました」をキャッシュ）")
        except Exception as e:
            print(f"[TTS] VOICEVOXウォームアップ失敗（起動直後は正常）: {e}")

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _guild_speed(self, guild_id: int) -> float:
        return self._speed.get(guild_id, self.default_speed)

    def _reset_guild_session(self, guild_id: int):
        """VC から退出したとき・サーバーから退出したときの後片付け（読み上げチャンネル・速度・ワーカーをリセット）"""
        self._cancel_auto_leave(guild_id)
        self.channel_store.clear(guild_id)
        self._speed.pop(guild_id, None)
        self._last_author.pop(guild_id, None)
        self.playback.stop(guild_id)

    def _on_voice_cleanup(self, guild_id: int) -> None:
        """VC からの切断が確定したときの後片付け（/leave 以外の切断も含む）"""
        if self._unloaded:
            return
        try:
            self._reset_guild_session(guild_id)
        except Exception as e:  # discord.py の切断処理を止めない
            print(f"[VOICE CLEANUP ERROR] {e}")

    def _cancel_auto_leave(self, guild_id: int):
        """スケジュール済みの自動退出タスクをキャンセルする"""
        task = self._auto_leave_tasks.pop(guild_id, None)
        if task and not task.done():
            task.cancel()

    def _schedule_auto_leave(self, guild_id: int):
        """誰もいなくなったら5秒後に自動退出タスクをスケジュールする"""
        self._cancel_auto_leave(guild_id)
        self._auto_leave_tasks[guild_id] = asyncio.create_task(
            self._auto_leave(guild_id), name=f"auto-leave-{guild_id}"
        )

    async def _auto_leave(self, guild_id: int):
        """5秒待ってもVC内に人間がいなければ自動退出する"""
        await asyncio.sleep(5)
        self._auto_leave_tasks.pop(guild_id, None)
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        vc = _voice_client(guild)
        if vc is None:
            return
        non_bots = [m for m in vc.channel.members if not m.bot]
        if non_bots:
            return
        self._reset_guild_session(guild_id)
        try:
            await vc.disconnect()
        except Exception as e:
            print(f"[AUTO-LEAVE ERROR] {e}")
            await self.bot.webhook.send(
                "warning", "自動退出エラー", exc=e,
                context={"guild_id": str(guild_id)},
            )

    async def _join_vc(self, voice_channel: discord.VoiceChannel | discord.StageChannel):
        """VCに参加してワーカーを起動する共通処理"""
        guild_id = voice_channel.guild.id
        vc = _voice_client(voice_channel.guild)

        if vc is not None and not vc.is_connected():
            # 再接続に失敗したまま VoiceClient だけ残っていると音声を送れない。
            # /leave → /join と同じく、いったん切ってからつなぎ直す
            await vc.disconnect()
            vc = None

        if vc is not None:
            if vc.channel == voice_channel:
                return vc, False
            await vc.move_to(voice_channel)
        else:
            tracked = await voice_channel.connect(self_deaf=True, cls=_TrackedVoiceClient)
            # 接続に成功してから設定する（失敗時の cleanup では後片付けしない）
            tracked.on_cleanup = self._on_voice_cleanup
            vc = tracked

        self.playback.ensure_workers(guild_id)
        self._preload_voices(voice_channel.members)
        return vc, True

    def _enqueue(self, guild_id: int, text: str, speaker_id: int):
        """読み上げをキューに積む（満杯なら最古を捨てる）。速度はこの時点のサーバー設定で決める"""
        self.playback.enqueue(guild_id, TTSItem(text=text, speaker_id=speaker_id, speed=self._guild_speed(guild_id)))

    def _enqueue_announce(self, guild_id: int, text: str):
        """システムアナウンス（入退室など）をデフォルトスピーカーで積む"""
        self._enqueue(guild_id, text, self.default_speaker)

    def _preload_voices(self, members: "list[discord.Member]") -> None:
        """VC にいる人の声のモデルを ENGINE に先読みさせる（最初の発言で読み込みを待たないように）"""
        if not self._config.preload_speakers:
            return
        self.synthesizer.preload(self._effective_speaker(m.id) for m in members if not m.bot)

    def _effective_speaker(self, user_id: int) -> int:
        """ユーザーのボイス設定を返す。運用者が ALLOWED_SPEAKERS で外した ID ならデフォルトに戻す"""
        speaker_id = self.user_voice.get(user_id)
        return speaker_id if self._config.is_speaker_allowed(speaker_id) else self.default_speaker

    async def credits_in_use(self) -> list[str] | None:
        """デフォルトと、ユーザーが設定中のボイスのクレジット表記一覧（/about 用）。ENGINE に接続できなければ None"""
        return await self.speakers.credits({self.default_speaker, *self.user_voice.export_all().values()})

    # ------------------------------------------------------------------ #
    # Basic commands
    # ------------------------------------------------------------------ #

    @commands.hybrid_command(name="join", description="VCに参加して読み上げを開始します")
    async def join(self, ctx: commands.Context):
        guild = _require_guild(ctx)
        author = ctx.author
        voice_channel = (
            author.voice.channel
            if isinstance(author, discord.Member) and author.voice
            else None
        )
        if voice_channel is None:
            await ctx.send("先にボイスチャンネルに参加してください。", ephemeral=True)
            return

        # VC接続は3秒を超える場合があるため事前に defer
        await ctx.defer()
        try:
            vc, joined = await self._join_vc(voice_channel)
        except discord.ClientException as e:
            await ctx.send(f"⚠️ VC への接続に失敗しました: {e}")
            return
        except TimeoutError:
            # TimeoutError は文言が空のため、汎用メッセージだと理由が伝わらない
            await ctx.send("⚠️ VC への接続がタイムアウトしました。しばらくしてからもう一度お試しください。")
            return
        except Exception as e:
            print(f"[JOIN ERROR] {e!r}")
            await ctx.send(f"⚠️ 予期しないエラーが発生しました: {e}")
            await self.bot.webhook.send(
                "error", "VC 参加エラー", exc=e,
                context={"guild_id": str(guild.id), "channel_id": str(voice_channel.id)},
            )
            return

        self.channel_store.add(guild.id, ctx.channel.id)

        if joined:
            self._enqueue_announce(guild.id, "接続しました")

        # slash コマンドは defer 後に必ず応答が必要（ユーザーのみ見える）
        if ctx.interaction:
            await ctx.send("✅", ephemeral=True)

    @commands.hybrid_command(name="leave", aliases=["quit", "stop", "bye", "exit"], description="VCから退出して読み上げを停止します")
    async def leave(self, ctx: commands.Context):
        guild = _require_guild(ctx)
        vc = _voice_client(guild)
        if vc is None:
            await ctx.send("ボイスチャンネルに接続していません。", ephemeral=True)
            return

        await ctx.defer()
        guild_id = guild.id
        self._reset_guild_session(guild_id)

        try:
            await vc.disconnect()
        except Exception as e:
            await ctx.send(f"⚠️ 退出時にエラーが発生しました: {e}")
            return
        await ctx.send("👋 退出しました。")

    @commands.hybrid_command(name="skip", description="現在の読み上げをスキップします")
    async def skip(self, ctx: commands.Context):
        vc = _voice_client(_require_guild(ctx))
        if vc is None or not vc.is_playing():
            await ctx.send("現在再生中の音声はありません。", ephemeral=True)
            return
        vc.stop()
        await ctx.send("⏭️ スキップしました。")

    @commands.hybrid_command(name="speed", description="サーバー全体の読み上げ速度を変更します（0.5〜2.0、サーバー管理権限が必要）")
    @app_commands.describe(value="速度倍率（0.5〜2.0）")
    @app_commands.default_permissions(manage_guild=True)
    @commands.has_permissions(manage_guild=True)
    async def speed(self, ctx: commands.Context, value: float):
        if not 0.5 <= value <= 2.0:
            await ctx.send("速度は 0.5〜2.0 の範囲で指定してください。", ephemeral=True)
            return
        self._speed[_require_guild(ctx).id] = value
        await ctx.send(f"⚡ 速度を `{value}` に変更しました。")

    # ------------------------------------------------------------------ #
    # myvoice コマンドグループ（ユーザー個別ボイス設定）
    # ------------------------------------------------------------------ #

    @commands.hybrid_group(name="myvoice", description="自分の読み上げボイス設定")
    async def myvoice_group(self, ctx: commands.Context):
        await send_group_usage(ctx)

    @myvoice_group.command(name="set", description="自分の読み上げボイスを設定します")
    @app_commands.describe(speaker_id="VOICEVOX のスピーカーID（/myvoice list で確認）")
    async def myvoice_set_prefix(self, ctx: commands.Context, speaker_id: int):
        await ctx.defer()
        await self._set_voice(ctx, speaker_id)

    # /voice を /myvoice set のエイリアスとして残す
    @commands.hybrid_command(name="voice", description="自分の読み上げボイスを設定します（/myvoice set と同じ）")
    @app_commands.describe(speaker_id="VOICEVOX のスピーカーID（/myvoice list で確認）")
    async def voice(self, ctx: commands.Context, speaker_id: int):
        await ctx.defer()
        await self._set_voice(ctx, speaker_id)

    async def _set_voice(self, ctx: commands.Context, speaker_id: int):
        """/myvoice set と /voice の本体"""
        valid_ids = await self.speakers.valid_ids()
        # ENGINE に接続できず ID の実在を確認できないときも、ALLOWED_SPEAKERS の制限は守る
        if not self._config.is_speaker_allowed(speaker_id) or (valid_ids is not None and speaker_id not in valid_ids):
            await ctx.send(
                f"⚠️ ID `{speaker_id}` は存在しません。`/myvoice list` で有効なIDを確認してください。",
                ephemeral=True,
            )
            return
        self.user_voice.set(ctx.author.id, speaker_id)
        msg = f"🎤 あなたのボイスを ID `{speaker_id}` に設定しました。"
        credit = await self.speakers.credit(speaker_id)
        if credit:
            msg += f"\n📜 クレジット: `{credit}`（キャラクターの利用規約に従ってご利用ください）"
        await ctx.send(msg)

    @myvoice_group.command(name="reset", description="自分のボイス設定をデフォルト（ずんだもん ノーマル）に戻します")
    async def myvoice_reset_prefix(self, ctx: commands.Context):
        await ctx.defer()
        self.user_voice.reset(ctx.author.id)
        await ctx.send(f"🔄 ボイスをデフォルト（ID `{self.default_speaker}`）にリセットしました。")

    @myvoice_group.command(name="info", description="現在の自分のボイス設定を表示します")
    async def myvoice_info_prefix(self, ctx: commands.Context):
        await ctx.defer(ephemeral=True)
        # 実際に読み上げに使うボイス（と、そのクレジット）を表示する
        stored_id = self.user_voice.get(ctx.author.id)
        speaker_id = self._effective_speaker(ctx.author.id)
        name = await self.speakers.display_name(speaker_id)
        label = f"`{name}`" if name else f"ID `{speaker_id}`"
        msg = f"🎤 現在のボイス: {label} (ID: `{speaker_id}`)"
        if speaker_id != stored_id:
            msg += f"\n⚠️ 設定中の ID `{stored_id}` はこのBotでは使用できないため、デフォルトのボイスで読み上げています。"
        credit = await self.speakers.credit(speaker_id)
        if credit:
            msg += f"\n📜 クレジット: `{credit}`"
        await ctx.send(msg, ephemeral=True)

    @myvoice_group.command(name="list", description="利用可能なスピーカー一覧を表示します")
    async def myvoice_list_prefix(self, ctx: commands.Context):
        await ctx.defer(ephemeral=True)
        if not await self.speakers.ensure_loaded():
            await ctx.send("⚠️ VOICEVOX に接続できません。", ephemeral=True)
            return
        lines = ["🎤 **利用可能なスピーカー一覧**\n", *self.speakers.listing()]
        await send_chunks(ctx, "\n".join(lines), ephemeral=True)

    # ------------------------------------------------------------------ #
    # listen サブコマンドグループ
    # ------------------------------------------------------------------ #

    @commands.hybrid_group(name="listen", description="読み上げチャンネルの管理")
    async def listen_group(self, ctx: commands.Context):
        await send_group_usage(ctx)

    @listen_group.command(name="add", description="読み上げ対象チャンネルを追加します")
    @app_commands.describe(channel="追加するテキストチャンネル（省略時は現在のチャンネル）")
    async def listen_add_prefix(self, ctx: commands.Context, channel: discord.TextChannel | None = None):
        target = channel or ctx.channel
        guild = _require_guild(ctx)
        error = _listen_permission_error(guild, target.id, ctx.author)
        if error:
            await ctx.send(error, ephemeral=True)
            return
        added = self.channel_store.add(guild.id, target.id)
        msg = f"📢 <#{target.id}> を読み上げ対象に追加しました。" if added else f"<#{target.id}> はすでに登録済みです。"
        await ctx.send(msg)

    @listen_group.command(name="remove", description="読み上げ対象チャンネルを削除します")
    @app_commands.describe(channel="削除するテキストチャンネル（省略時は現在のチャンネル）")
    async def listen_remove_prefix(self, ctx: commands.Context, channel: discord.TextChannel | None = None):
        target = channel or ctx.channel
        removed = self.channel_store.remove(_require_guild(ctx).id, target.id)
        msg = f"🔇 <#{target.id}> を読み上げ対象から削除しました。" if removed else f"<#{target.id}> は登録されていません。"
        await ctx.send(msg)

    @listen_group.command(name="list", description="読み上げ対象チャンネル一覧を表示します")
    async def listen_list_prefix(self, ctx: commands.Context):
        channels = self.channel_store.get(_require_guild(ctx).id)
        if not channels:
            msg = "読み上げ対象のチャンネルが登録されていません。"
        else:
            lines = "\n".join(f"• <#{cid}>" for cid in channels)
            msg = f"📋 読み上げ対象チャンネル:\n{lines}"
        await ctx.send(msg)

    # ------------------------------------------------------------------ #
    # Voice state event
    # ------------------------------------------------------------------ #

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        # Bot 自身の切断は _TrackedVoiceClient.cleanup で片付ける（再接続中の一時的な退出と区別するため）
        if member.bot:
            me = self.bot.user
            if me is not None and member.id == me.id:
                self._on_self_moved(member.guild, before, after)
            return
        guild = member.guild
        vc = _voice_client(guild)
        if vc is None:
            await self._maybe_autojoin(member, before, after)
            return

        bot_channel = vc.channel
        name = member.display_name

        if before.channel != bot_channel and after.channel == bot_channel:
            self._cancel_auto_leave(guild.id)
            self._enqueue_announce(guild.id, f"{name}さんが入室しました")
            self._preload_voices([member])
        elif before.channel == bot_channel and after.channel != bot_channel:
            self._enqueue_announce(guild.id, f"{name}さんが退室しました")
            non_bots = [m for m in bot_channel.members if not m.bot]
            if not non_bots:
                self._schedule_auto_leave(guild.id)

    def _on_self_moved(
        self,
        guild: discord.Guild,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Bot 自身が別の VC に移されたとき、移動先に人がいなければ人が退室したときと同じく自動退出する"""
        # 切断（after なし）・再接続（before なし）は移動ではない
        if before.channel is None or after.channel is None or before.channel == after.channel:
            return
        if _voice_client(guild) is None:
            return
        if any(not m.bot for m in after.channel.members):
            # 人のいる VC に移されたら、移動元で予約した自動退出は取り消す
            self._cancel_auto_leave(guild.id)
        else:
            self._schedule_auto_leave(guild.id)

    async def _maybe_autojoin(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Bot 未接続時、自動参加に登録された VC に人が入ったら参加する"""
        channel = after.channel
        if channel is None or channel == before.channel:
            return
        guild = member.guild
        text_id = self.guild_settings.autojoin_text(guild.id, channel.id)
        if text_id is None:
            return
        lock = self._autojoin_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            # ロック待ちの間に別の入室イベントや /join で接続済みなら何もしない
            if _voice_client(guild) is not None:
                return
            try:
                await self._join_vc(channel)
            except Exception as e:
                print(f"[AUTO-JOIN ERROR] {e}")
                await self.bot.webhook.send(
                    "warning", "自動参加エラー", exc=e,
                    context={"guild_id": str(guild.id), "channel_id": str(channel.id)},
                )
                return
        self.channel_store.add(guild.id, text_id)
        self._enqueue_announce(guild.id, "接続しました")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        """サーバーから退出・キックされたら、そのサーバーのデータを削除する（辞書・サーバー設定は各 Cog が削除）"""
        self._reset_guild_session(guild.id)
        self._autojoin_locks.pop(guild.id, None)
        print(f"[GUILD REMOVE] サーバー {guild.id} のデータを削除しました")

    # ------------------------------------------------------------------ #
    # Message event
    # ------------------------------------------------------------------ #

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        guild = message.guild
        if message.author.bot or guild is None or guild.voice_client is None:
            return
        if not self.channel_store.is_watched(guild.id, message.channel.id):
            return
        if self.guild_settings.is_ignored(guild.id, message.author.id):
            return

        # コマンド呼び出し（プレフィックスで始まる）は読み上げない
        prefix = self.bot.command_prefix
        if isinstance(prefix, str) and message.content.startswith(prefix):
            return

        text = self._speech_text(guild.id, message)
        if text is None:
            return
        # enqueue時点でスピーカーと速度を解決（後から変更しても影響しない）
        self._enqueue(guild.id, text, self._effective_speaker(message.author.id))

    def _speech_text(self, guild_id: int, message: discord.Message) -> str | None:
        """メッセージを読み上げる文に変換する（読み上げ不要なら None）。名前読み上げの前置きもここで付ける"""
        word_dict = self.word_dict.items(guild_id)
        text = filter_message(message.content, word_dict, self.max_length)
        if text is None:
            return None

        # 名前読み上げ: 直前と同じ発言者なら省略する
        author_id = message.author.id
        if self.guild_settings.read_name(guild_id) and self._last_author.get(guild_id) != author_id:
            # filter_message の「以下省略」付与を避けるため、名前は自前で切り詰める
            display_name = message.author.display_name
            name = filter_message(display_name, word_dict, max_length=len(display_name) * 4)
            if name:
                text = f"{name[:_NAME_MAX_LEN]}さん、{text}"
        self._last_author[guild_id] = author_id
        return text

    # ------------------------------------------------------------------ #
    # Admin commands
    # ------------------------------------------------------------------ #

    @commands.hybrid_command(name="reload_speakers", description="スピーカー一覧キャッシュを更新します（VOICEVOX再起動後に使用）")
    @app_commands.default_permissions(manage_guild=True)
    @commands.has_permissions(manage_guild=True)
    async def reload_speakers(self, ctx: commands.Context):
        await ctx.defer(ephemeral=True)
        if await self.speakers.reload():
            await ctx.send(f"🔄 スピーカーキャッシュを更新しました（{len(self.speakers.id_map or {})}スタイル）。", ephemeral=True)
        else:
            await ctx.send("⚠️ VOICEVOX に接続できませんでした。ENGINEが起動しているか確認してください。", ephemeral=True)


async def setup(bot: "YomiageBot"):
    cog = TTS(bot)
    await bot.add_cog(cog)
