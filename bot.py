"""Waras-Yomiage-Bot — VOICEVOX を使った Discord 読み上げBot"""

import asyncio
import sys

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

# 権限名 → 表示名（案内メッセージ用）
_PERMISSION_LABELS = {"manage_guild": "サーバー管理"}

# 読み込む Cog（cogs.health は HEALTH_ENABLED=true のときだけ追加で読み込む）
_EXTENSIONS = ("cogs.tts", "cogs.dictionary", "cogs.server_settings", "cogs.utility", "cogs.owner")

# ユーザーの操作ミス・権限不足など、Webhook に通知せずユーザーへの案内だけで済ませるエラー
# prefix / hybrid コマンド用
_PREFIX_USER_ERRORS = (
    commands.CommandNotFound,
    commands.CheckFailure,
    commands.MissingRequiredArgument,
    commands.MissingRequiredAttachment,
    commands.BadArgument,
    commands.DisabledCommand,
    commands.NoPrivateMessage,
    commands.MissingPermissions,
    # hybrid コマンドのスラッシュ実行では、Cog の interaction_check が投げる
    # app_commands.NoPrivateMessage などが HybridCommandError に包まれてここへ届く
    app_commands.CheckFailure,
)
# スラッシュ専用コマンド（app_commands）用
_APP_USER_ERRORS = (
    app_commands.CommandNotFound,
    app_commands.CheckFailure,
    app_commands.MissingPermissions,
    app_commands.NoPrivateMessage,
    app_commands.CommandOnCooldown,
)


def _user_error_message(error: Exception) -> str | None:
    """ユーザーへ案内すべき操作エラーなら表示用メッセージを返す"""
    if isinstance(error, commands.MissingRequiredAttachment):
        return "⚠️ ファイルを添付して実行してください。"
    if isinstance(error, commands.MissingRequiredArgument):
        return f"⚠️ 引数 `{error.param.name}` が足りません。使い方は `/help` で確認できます。"
    if isinstance(error, commands.BadArgument):
        # ユーザー・チャンネルが見つからない場合や、数値でない値を渡した場合など
        return "⚠️ 引数の形式が正しくないか、指定した対象が見つかりません。使い方は `/help` で確認できます。"
    if isinstance(error, (commands.MissingPermissions, app_commands.MissingPermissions)):
        names = "・".join(_PERMISSION_LABELS.get(p, p) for p in error.missing_permissions)
        return f"⛔ このコマンドを使うには「{names}」権限が必要です。"
    if isinstance(error, (commands.NoPrivateMessage, app_commands.NoPrivateMessage)):
        return "⛔ このコマンドはサーバー内でのみ使えます。"
    return None

# load_dotenv() 後に import することで環境変数を確実に読み込む
from config import get_config  # noqa: E402
from webhook_logger import WebhookLogger  # noqa: E402
from user_store import UserVoiceStore  # noqa: E402
from channel_store import WordDict  # noqa: E402
from guild_settings import GuildSettingsStore  # noqa: E402
from cogs.uptime_kuma import kuma_heartbeat  # noqa: E402

PREFIX = get_config().prefix


class YomiageBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix=PREFIX,
            # ユーザー入力を含む返信で @everyone などの通知を飛ばさない（表示は維持される）
            allowed_mentions=discord.AllowedMentions.none(),
            intents=intents,
            help_command=None,  # カスタム help コマンドを使用
        )
        # WebhookLogger は load_dotenv() 後に生成（コンストラクタ内で env を読む）
        self.webhook = WebhookLogger()

        config = get_config()
        # オーナーユーザーID一覧（OWNER_IDS=id1,id2 形式、未設定時は空）
        self.owner_ids = config.owner_ids

        # UserVoiceStore は TTS / Owner 両 Cog で共有（メモリキャッシュを一元管理）
        self.user_voice_store = UserVoiceStore(default_speaker=config.default_speaker)
        # 読み替え辞書・サーバー設定は TTS / Dictionary / ServerSettings で共有
        self.word_dict = WordDict()
        self.guild_settings = GuildSettingsStore()

        # バックグラウンドタスクの参照を保持（GC による途中消失を防ぎ、終了時にキャンセルする）
        self._kuma_task: asyncio.Task[None] | None = None

        # on_ready は再接続（セッション再確立）のたびに呼ばれるため、起動通知は初回のみ
        self._startup_notified = False

    async def setup_hook(self):
        # Cog 読み込み
        extensions: list[str] = list(_EXTENSIONS)
        if get_config().health_enabled:
            extensions.append("cogs.health")
        try:
            for name in extensions:
                await self.load_extension(name)
        except Exception as e:
            await self.webhook.send("error", "Cog 読み込み失敗", exc=e)
            raise

        # GUILD_ID が設定されている場合はギルド限定sync（即時反映）、未設定の場合はグローバルsync
        guild_id = get_config().guild_id
        try:
            if guild_id is not None:
                guild = discord.Object(id=guild_id)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
                print(f"[Bot] スラッシュコマンドをギルド {guild_id} に同期しました（即時反映）。")
            else:
                await self.tree.sync()
                print("[Bot] スラッシュコマンドをグローバル同期しました（反映まで最大1時間）。")
        except Exception as e:
            await self.webhook.send("warning", "スラッシュコマンド同期エラー", exc=e)

        # app_commands（スラッシュ）エラーハンドラを登録
        self.tree.on_error = self._on_tree_error

        # Uptime Kuma ハートビート
        if get_config().uptime_kuma_push_url:
            self._kuma_task = asyncio.create_task(kuma_heartbeat(), name="kuma-heartbeat")

    async def on_ready(self):
        print(f"[Bot] ログイン: {self.user} (ID: {self.user.id if self.user else '-'})")
        print(f"[Bot] プレフィックス: {PREFIX}")

        # BOT_STATUS は config で online / idle / dnd / invisible のいずれかに検証済み
        await self.change_presence(
            status=discord.Status(get_config().bot_status),
            activity=discord.Activity(
                type=discord.ActivityType.listening,
                name=f"{PREFIX}join | /join",
            ),
        )
        if self._startup_notified:
            print("[Bot] 再接続しました（起動通知は送信済み）")
            return
        self._startup_notified = True
        await self.webhook.send(
            "info",
            "Bot 起動",
            context={
                "Bot": str(self.user),
                "サーバー数": str(len(self.guilds)),
                "discord.py": discord.__version__,
                "プレフィックス": PREFIX,
                "ステータス": get_config().bot_status,
            },
        )

    async def on_error(self, event: str, *args, **kwargs):
        """イベントハンドラ内の未捕捉例外を通知する"""
        exc = sys.exc_info()[1]
        print(f"[BOT ERROR] イベント '{event}': {exc}")
        await self.webhook.send("error", f"イベントエラー: {event}", exc=exc)

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        """prefix コマンドエラーを通知する（ユーザー操作ミス系は除外）"""
        # CommandInvokeError は original を unwrap して実際の例外を取得
        original = getattr(error, "original", error)
        if isinstance(original, _PREFIX_USER_ERRORS):
            msg = _user_error_message(original)
            if msg:
                try:
                    await ctx.send(msg, ephemeral=True)
                except discord.HTTPException:
                    pass
            return
        print(f"[CMD ERROR] {ctx.command}: {original}")
        await self.webhook.send(
            "error",
            f"コマンドエラー: {ctx.command}",
            exc=original,
            context={
                "サーバー": str(ctx.guild),
                "コマンド": str(ctx.command),
                "ユーザー": str(ctx.author),
            },
        )

    async def _on_tree_error(
        self,
        inter: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        """スラッシュコマンドエラーを通知する（ユーザー操作ミス系は除外）"""
        original = getattr(error, "original", error)
        if isinstance(original, _APP_USER_ERRORS):
            msg = _user_error_message(original)
            if msg:
                try:
                    if inter.response.is_done():
                        await inter.followup.send(msg, ephemeral=True)
                    else:
                        await inter.response.send_message(msg, ephemeral=True)
                except discord.HTTPException:
                    pass
            return
        cmd_name = getattr(inter.command, "name", "不明")
        print(f"[APP CMD ERROR] {cmd_name}: {original}")
        await self.webhook.send(
            "error",
            f"スラッシュコマンドエラー: {cmd_name}",
            exc=original,
            context={
                "サーバー": str(inter.guild),
                "ユーザー": str(inter.user),
            },
        )

    async def close(self):
        """シャットダウン時に Webhook セッションを確実にクローズする"""
        if self._kuma_task and not self._kuma_task.done():
            self._kuma_task.cancel()
            await asyncio.gather(self._kuma_task, return_exceptions=True)
        try:
            await super().close()
        finally:
            await self.webhook.close()


async def main():
    token = get_config().discord_token
    if not token:
        raise ValueError(".env に DISCORD_TOKEN が設定されていません。")

    # bot.run() と同じく discord.py のログ（INFO 以上）を出す。bot.start() では自動で設定されないため、
    # 音声の切断・再接続などのログが出ず、読み上げが止まったときに原因を追えない
    discord.utils.setup_logging(root=False)

    bot = YomiageBot()
    try:
        async with bot:
            await bot.start(token)
    except Exception as e:
        # setup_hook 失敗・接続エラーなど起動できなかった場合に通知
        await bot.webhook.send("error", "Bot 起動失敗 / 予期しない終了", exc=e)
        # close() で閉じた後の通知で開き直したセッションを閉じる（終了時の Unclosed client session 警告を防ぐ）
        await bot.webhook.close()
        raise


def run() -> None:
    """main() を動かす。uvloop があれば使い、無い環境（Windows など）は標準の asyncio で動かす。

    uvloop は libuv を使った asyncio のイベントループで、Discord との通信・VOICEVOX への HTTP など
    Bot の待ち処理の受け渡しが標準より速い。使えるかどうかで Bot の動きは変わらない。
    """
    try:
        import uvloop
    except ImportError:
        print("[BOOT] イベントループ: asyncio（uvloop は使いません）")
        asyncio.run(main())
        return
    print(f"[BOOT] イベントループ: uvloop {uvloop.__version__}")
    uvloop.run(main())


if __name__ == "__main__":
    run()
