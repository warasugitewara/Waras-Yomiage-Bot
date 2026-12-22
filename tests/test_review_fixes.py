"""レビュー報告書 R-1 / R-2 / R-3 の回帰テスト"""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import discord
import pytest
from discord.ext import commands

import cogs.tts as tts_mod
import discord_helpers
import speakers
from cogs.dictionary import Dictionary
from cogs.owner import Owner
from cogs.server_settings import ServerSettings
from json_store import load_json, save_json
from user_store import _validate_users, is_valid_entry

if TYPE_CHECKING:
    from bot import YomiageBot


# ---- R-2: bool を speaker_id として受け入れない


def test_is_valid_entry_rejects_bool() -> None:
    assert is_valid_entry("1", 3)
    assert not is_valid_entry("1", True)
    assert not is_valid_entry("x", 3)
    assert not is_valid_entry(1, 3)


def test_import_skips_bool_and_saved_data_survives_reload(tmp_path: Path) -> None:
    parsed = Owner._parse_users_json({
        "version": 1,
        "data": [
            {"user_id": "111", "speaker_id": 3},
            {"user_id": "333", "speaker_id": True},
        ],
    })
    assert parsed == {"111": 3}

    path = tmp_path / "users.json"
    save_json(path, parsed)
    assert load_json(path, _validate_users, {}) == {"111": 3}


# ---- R-1: 閲覧できないチャンネルを読み上げ対象にしない


class _FakeChannel:
    def __init__(self, viewers: set[int]) -> None:
        self.viewers = viewers

    def permissions_for(self, member: SimpleNamespace) -> SimpleNamespace:
        return SimpleNamespace(view_channel=member.id in self.viewers)


def _guild(channel: _FakeChannel | None, members: dict[int, SimpleNamespace]) -> discord.Guild:
    return cast(discord.Guild, SimpleNamespace(
        get_channel_or_thread=lambda _cid: channel,
        get_member=lambda uid: members.get(uid),
    ))


def _member(uid: int, bot: bool = False) -> SimpleNamespace:
    return SimpleNamespace(id=uid, bot=bot)


def _user(uid: int) -> discord.abc.User:
    return cast(discord.abc.User, _member(uid))


def test_listen_rejects_channel_invisible_to_author(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discord_helpers, "voice_client_of", lambda _g: None)
    members = {1: _member(1), 2: _member(2)}
    guild = _guild(_FakeChannel({1}), members)
    assert tts_mod._listen_permission_error(guild, 10, _user(1)) is None
    assert tts_mod._listen_permission_error(guild, 10, _user(2)) is not None
    # 存在しないチャンネル ID
    assert tts_mod._listen_permission_error(_guild(None, members), 10, _user(1)) is not None


def test_listen_rejects_channel_invisible_to_vc_member(monkeypatch: pytest.MonkeyPatch) -> None:
    members = {1: _member(1), 2: _member(2)}
    vc_members = [_member(1), _member(2), _member(99, bot=True)]
    monkeypatch.setattr(
        discord_helpers, "voice_client_of",
        lambda _g: SimpleNamespace(channel=SimpleNamespace(members=vc_members)),
    )
    # Bot は閲覧権限の確認対象外
    assert tts_mod._listen_permission_error(_guild(_FakeChannel({1, 2}), members), 10, _user(1)) is None
    # VC 内のメンバー 2 が閲覧できない
    error = tts_mod._listen_permission_error(_guild(_FakeChannel({1}), members), 10, _user(1))
    assert error is not None and "VC 内" in error


# ---- R-3: メンション通知を飛ばさない


def test_bot_disables_all_mentions() -> None:
    from bot import YomiageBot

    am = YomiageBot().allowed_mentions
    assert am is not None
    assert not (am.everyone or am.roles or am.users or am.replied_user)


# ---- L-1: キャラクター別のクレジット表記


def test_credit_overrides() -> None:
    assert speakers.credit_for("ずんだもん") == "VOICEVOX:ずんだもん"
    assert speakers.credit_for("もち子さん") == "VOICEVOX:もち子(cv 明日葉よもぎ)"
    assert speakers.credit_for("里石ユカ") == "VOICEVOX:里石ユカ（つぼみ）"


# ---- L-4: サーバーから退出したらデータを削除する


async def test_guild_remove_deletes_guild_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import channel_store
    from guild_settings import GuildSettingsStore

    monkeypatch.setattr(channel_store, "_CHANNELS_FILE", tmp_path / "channels.json")
    monkeypatch.setattr(channel_store, "_DICT_FILE", tmp_path / "dict.json")
    bot = cast("YomiageBot", SimpleNamespace(
        user_voice_store=SimpleNamespace(get=lambda _uid: 3),
        word_dict=channel_store.WordDict(),
        guild_settings=GuildSettingsStore(tmp_path / "gs.json"),
    ))
    cog = tts_mod.TTS(bot)
    cog.channel_store = channel_store.ChannelStore()
    # 辞書・サーバー設定は、それぞれを持つ Cog が削除する
    cogs = (cog, Dictionary(bot), ServerSettings(bot))
    for gid in (1, 2):
        cog.channel_store.add(gid, 10)
        cog.word_dict.add(gid, "cat", "ねこ")
        cog.guild_settings.set_autojoin(gid, 20, 10)
        cog.guild_settings.add_ignored(gid, 5)

    for c in cogs:
        await c.on_guild_remove(cast(discord.Guild, SimpleNamespace(id=1)))

    assert cog.channel_store.get(1) == set()
    assert cog.word_dict.all(1) == {}
    assert cog.guild_settings.autojoin_all(1) == {}
    assert cog.guild_settings.ignored_all(1) == set()
    # 他のサーバーのデータは残る
    assert cog.channel_store.get(2) == {10}
    assert cog.word_dict.all(2) == {"cat": "ねこ"}
    assert cog.guild_settings.ignored_all(2) == {5}
    await cog.cog_unload()


# ---- R-15: kuroneko 形式の regex・null を取り込まない


def test_parse_dict_json_skips_regex_and_non_string() -> None:
    parsed = Dictionary._parse_dict_json({
        "kind": "com.kuroneko6423.kuronekottsbot.dictionary",
        "version": 1,
        "data": [
            {"before": "cat", "after": "ねこ", "regex": False},
            {"before": "c.t", "after": "x", "regex": True},
            {"before": None, "after": "x"},
            {"word": "dog", "reading": "いぬ"},
            "broken",
        ],
    })
    assert parsed == ({"cat": "ねこ", "dog": "いぬ"}, 3)
    assert Dictionary._parse_dict_json({"a": "b"}) == ({"a": "b"}, 0)
    assert Dictionary._parse_dict_json({"a": 1}) is None
    assert Dictionary._parse_dict_json([]) is None


def test_custom_url_labels() -> None:
    import text_filter

    labels = text_filter._parse_custom_url_labels("example.com=例のURL, bad, =x, foo.org=")
    assert len(labels) == 1
    pattern, label = labels[0]
    assert label == "例のURL"
    assert pattern.match("https://example.com/a")
    assert pattern.match("https://sub.example.com")
    assert not pattern.match("https://notexample.com/")
    assert not pattern.match("https://example.com.evil.net/")


# ---- R-8: Bot が外部から切断されたら状態を片付ける


async def test_internal_voice_reconnect_keeps_listen_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """discord.py の内部再接続（VC から抜けて入り直す）で読み上げチャンネルを消さない"""
    import channel_store
    from bot import YomiageBot

    monkeypatch.setattr(channel_store, "_CHANNELS_FILE", tmp_path / "channels.json")
    bot = SimpleNamespace(
        user_voice_store=SimpleNamespace(get=lambda _uid: 3), user=SimpleNamespace(id=999),
        word_dict=None, guild_settings=None,
    )
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    cog.channel_store.add(1, 100)

    def event(before: object, after: object):
        member = SimpleNamespace(id=999, bot=True, guild=SimpleNamespace(id=1))
        return (
            cast(discord.Member, member),
            cast(discord.VoiceState, SimpleNamespace(channel=before)),
            cast(discord.VoiceState, SimpleNamespace(channel=after)),
        )

    vc = SimpleNamespace(id=10)
    await cog.on_voice_state_update(*event(vc, None))  # _voice_disconnect() による一時的な退出
    await cog.on_voice_state_update(*event(None, vc))  # 同じ VC に入り直す
    assert cog.channel_store.is_watched(1, 100)
    await cog.cog_unload()


def _fake_voice_client_args(removed: list[int]) -> tuple[discord.Client, discord.abc.Connectable]:
    import asyncio

    client = SimpleNamespace(_connection=SimpleNamespace(
        loop=asyncio.get_running_loop(), _remove_voice_client=removed.append,
    ))
    channel = SimpleNamespace(guild=SimpleNamespace(id=1), _get_voice_client_key=lambda: (1, "guild_id"))
    return cast(discord.Client, client), cast(discord.abc.Connectable, channel)


async def test_voice_client_cleanup_resets_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """切断が確定したとき（VoiceClient.cleanup）に後片付けする。接続前・unload 後は何もしない"""
    from bot import YomiageBot

    bot = SimpleNamespace(user_voice_store=SimpleNamespace(get=lambda _uid: 3), word_dict=None, guild_settings=None)
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    reset: list[int] = []
    monkeypatch.setattr(cog, "_reset_guild_session", reset.append)
    removed: list[int] = []

    # 最初の接続に失敗したときの cleanup（on_cleanup 未設定）では後片付けしない
    tts_mod._TrackedVoiceClient(*_fake_voice_client_args(removed)).cleanup()
    assert removed == [1] and reset == []

    vc = tts_mod._TrackedVoiceClient(*_fake_voice_client_args(removed))
    vc.on_cleanup = cog._on_voice_cleanup
    vc.cleanup()
    assert reset == [1]

    await cog.cog_unload()
    vc.cleanup()
    assert reset == [1]


async def test_failed_join_keeps_listen_channels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """/join の接続がタイムアウトしても、事前に /listen add したチャンネルを消さない"""
    import channel_store
    from bot import YomiageBot

    monkeypatch.setattr(channel_store, "_CHANNELS_FILE", tmp_path / "channels.json")
    bot = SimpleNamespace(user_voice_store=SimpleNamespace(get=lambda _uid: 3), word_dict=None, guild_settings=None)
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    cog.channel_store.add(1, 100)
    voice_channel = SimpleNamespace(guild=SimpleNamespace(id=1))

    async def connect(*, self_deaf: bool, cls: type[tts_mod._TrackedVoiceClient]) -> object:
        # discord.py の Connectable.connect と同じく、タイムアウト時は cleanup してから送出する
        cls(*_fake_voice_client_args([])).cleanup()
        raise TimeoutError

    voice_channel.connect = connect  # type: ignore[attr-defined]
    monkeypatch.setattr(tts_mod, "_voice_client", lambda _g: None)
    with pytest.raises(TimeoutError):
        await cog._join_vc(cast(discord.VoiceChannel, voice_channel))
    assert cog.channel_store.is_watched(1, 100)
    await cog.cog_unload()


async def test_join_reconnects_dead_voice_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """音声接続が切れたまま VoiceClient が残っていたら、/join でつなぎ直す"""
    from bot import YomiageBot

    bot = SimpleNamespace(
        user_voice_store=SimpleNamespace(get=lambda _uid: 3), word_dict=None, guild_settings=None,
        get_guild=lambda _gid: None,
    )
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    calls: list[str] = []
    voice_channel = SimpleNamespace(guild=SimpleNamespace(id=1), members=[])

    async def disconnect(*, force: bool = False) -> None:
        calls.append(f"disconnect(force={force})")

    stale = SimpleNamespace(is_connected=lambda: False, channel=voice_channel, disconnect=disconnect)
    fresh = SimpleNamespace(is_connected=lambda: True, channel=voice_channel)

    async def connect(*, self_deaf: bool, cls: object) -> object:
        calls.append("connect")
        assert self_deaf and cls is tts_mod._TrackedVoiceClient
        return fresh

    voice_channel.connect = connect  # type: ignore[attr-defined]
    monkeypatch.setattr(tts_mod, "_voice_client", lambda _g: stale)
    vc, joined = await cog._join_vc(cast(discord.VoiceChannel, voice_channel))
    assert calls == ["disconnect(force=False)", "connect"]
    assert vc is fresh and joined
    # 接続に成功したので、切断が確定したら後片付けする
    assert fresh.on_cleanup == cog._on_voice_cleanup  # type: ignore[attr-defined]
    await cog.cog_unload()


# ---- L-2 / L-3: 利用中のクレジット一覧と ALLOWED_SPEAKERS


async def test_credits_in_use_and_allowed_speakers(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot import YomiageBot
    from config import load_config

    voices = {"1": 20, "2": 29, "3": 3}
    bot = SimpleNamespace(
        word_dict=None,
        guild_settings=None,
        user_voice_store=SimpleNamespace(
            get=lambda uid: voices.get(str(uid), 3),
            export_all=lambda: dict(voices),
        )
    )
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    cog._config = load_config({"ALLOWED_SPEAKERS": "3,20"})
    cog.speakers.set_speakers([
        {"name": "ずんだもん", "styles": [{"id": 3, "name": "ノーマル"}]},
        {"name": "もち子さん", "styles": [{"id": 20, "name": "ノーマル"}]},
        {"name": "No.7", "styles": [{"id": 29, "name": "ノーマル"}]},
    ])

    # 許可されていない No.7 はクレジットにも選択肢にも出ない
    assert await cog.credits_in_use() == ["VOICEVOX:ずんだもん", "VOICEVOX:もち子(cv 明日葉よもぎ)"]
    assert await cog.speakers.valid_ids() == {3, 20}
    assert cog.speakers.listing() == ["**ずんだもん**\n　ノーマル: `3`", "**もち子さん**\n　ノーマル: `20`"]
    # 許可外の ID を設定済みのユーザーはデフォルトで読み上げる
    assert cog._effective_speaker(2) == cog.default_speaker
    assert cog._effective_speaker(1) == 20
    await cog.cog_unload()


# ---- コードレビュー（2026-10-11）: 全置換インポートで辞書を空にしない / 拡張子の大文字小文字


def test_replace_import_with_no_entries_is_rejected() -> None:
    assert Dictionary._check_dict_import({}, {}, replace=True) is not None
    # マージでは既存の辞書が残るため拒否しない
    assert Dictionary._check_dict_import({}, {"cat": "ねこ"}, replace=False) is None
    assert Dictionary._check_dict_import({"cat": "ねこ"}, {}, replace=True) is None


class _FakeAttachment:
    def __init__(self, filename: str, body: bytes, size: int | None = None) -> None:
        self.filename = filename
        self.size = len(body) if size is None else size
        self._body = body

    async def read(self) -> bytes:
        return self._body


async def test_read_json_attachment() -> None:
    read = discord_helpers.read_json_attachment

    def att(filename: str, body: bytes, size: int | None = None) -> discord.Attachment:
        return cast(discord.Attachment, _FakeAttachment(filename, body, size))

    assert await read(att("DICT.JSON", b'{"a": "b"}')) == ({"a": "b"}, None)
    for bad in (
        att("dict.txt", b"{}"),
        att("dict.json", b"{}", size=discord_helpers.JSON_IMPORT_MAX_BYTES + 1),
        att("dict.json", b"not json"),
    ):
        data, error = await read(bad)
        assert data is None and error is not None


# ---- コードレビュー（2026-10-11）: /autojoin add も読み上げ先の閲覧権限を確認する


class _FakeCtx:
    def __init__(self, guild: object, author: object) -> None:
        self.guild = guild
        self.author = author
        self.sent: list[str] = []

    async def send(self, msg: str, **_kwargs: object) -> None:
        self.sent.append(msg)

    async def defer(self, **_kwargs: object) -> None:
        pass


async def test_autojoin_add_rejects_channel_invisible_to_author(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from guild_settings import GuildSettingsStore

    monkeypatch.setattr(discord_helpers, "voice_client_of", lambda _g: None)
    store = GuildSettingsStore(tmp_path / "gs.json")
    cog = ServerSettings(cast("YomiageBot", SimpleNamespace(guild_settings=store)))
    channel, members = _FakeChannel({1}), {1: _member(1), 2: _member(2)}
    guild = SimpleNamespace(
        id=1,
        me=_member(99, bot=True),
        get_channel_or_thread=lambda _cid: channel,
        get_member=lambda uid: members.get(uid),
    )
    vc = SimpleNamespace(id=20, permissions_for=lambda _m: SimpleNamespace(connect=True, speak=True))
    text = SimpleNamespace(id=10)
    # Cog を bot に登録していないため、コマンドの本体を直接呼ぶ
    add = cast(Callable[..., Awaitable[None]], ServerSettings.autojoin_add_prefix.callback)

    ctx = _FakeCtx(guild, _member(2))
    await add(cog, ctx, vc, text)
    assert store.autojoin_all(1) == {} and "閲覧できない" in ctx.sent[0]

    ctx = _FakeCtx(guild, _member(1))
    await add(cog, ctx, vc, text)
    assert store.autojoin_all(1) == {20: 10}


# ---- コードレビュー（2026-10-11 その2）


async def test_hybrid_no_private_message_is_reported_to_user() -> None:
    """DM でスラッシュ実行した hybrid コマンドは、案内を返し、エラー通知は送らない"""
    from discord import app_commands
    from discord.ext import commands

    from bot import YomiageBot

    notified: list[object] = []

    async def notify(*args: object, **_kwargs: object) -> None:
        notified.append(args)

    bot = cast(YomiageBot, SimpleNamespace(webhook=SimpleNamespace(send=notify)))
    ctx = _FakeCtx(None, _member(1))
    error = commands.HybridCommandError(app_commands.NoPrivateMessage())
    await YomiageBot.on_command_error(bot, cast(commands.Context, ctx), error)
    assert ctx.sent == ["⛔ このコマンドはサーバー内でのみ使えます。"]
    assert notified == []


def test_listen_accepts_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_channel が引けないスレッドも、閲覧できれば読み上げ対象にできる"""
    monkeypatch.setattr(discord_helpers, "voice_client_of", lambda _g: None)
    thread = _FakeChannel({1})
    guild = cast(discord.Guild, SimpleNamespace(
        get_channel=lambda _cid: None,
        get_channel_or_thread=lambda _cid: thread,
        get_member=lambda uid: {1: _member(1)}.get(uid),
    ))
    assert tts_mod._listen_permission_error(guild, 10, _user(1)) is None


def test_listen_rejects_private_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """非公開スレッドは、親チャンネルを閲覧できても招待されていないメンバーがいるため拒否する"""
    monkeypatch.setattr(discord_helpers, "voice_client_of", lambda _g: None)
    thread = discord.Thread.__new__(discord.Thread)
    thread._type = discord.ChannelType.private_thread
    guild = cast(discord.Guild, SimpleNamespace(
        get_channel_or_thread=lambda _cid: thread,
        get_member=lambda uid: {1: _member(1)}.get(uid),
    ))
    error = discord_helpers.listen_permission_error(guild, 10, _user(1))
    assert error is not None and "非公開スレッド" in error


def test_listen_permission_can_skip_voice_members(monkeypatch: pytest.MonkeyPatch) -> None:
    """/autojoin add 用: 接続中の VC のメンバーは確認しない"""
    members = {1: _member(1), 2: _member(2)}
    monkeypatch.setattr(
        discord_helpers, "voice_client_of",
        lambda _g: SimpleNamespace(channel=SimpleNamespace(members=[_member(2)])),
    )
    guild = _guild(_FakeChannel({1}), members)
    assert discord_helpers.listen_permission_error(guild, 10, _user(1)) is not None
    assert discord_helpers.listen_permission_error(guild, 10, _user(1), check_voice_members=False) is None


async def test_autojoin_add_ignores_members_of_current_vc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from guild_settings import GuildSettingsStore

    # Bot が接続中の別の VC に、読み上げ先を閲覧できないメンバー 2 がいる
    monkeypatch.setattr(
        discord_helpers, "voice_client_of",
        lambda _g: SimpleNamespace(channel=SimpleNamespace(members=[_member(2)])),
    )
    store = GuildSettingsStore(tmp_path / "gs.json")
    cog = ServerSettings(cast("YomiageBot", SimpleNamespace(guild_settings=store)))
    channel, members = _FakeChannel({1}), {1: _member(1), 2: _member(2)}
    guild = SimpleNamespace(
        id=1,
        me=_member(99, bot=True),
        get_channel_or_thread=lambda _cid: channel,
        get_member=lambda uid: members.get(uid),
    )
    vc = SimpleNamespace(id=20, permissions_for=lambda _m: SimpleNamespace(connect=True, speak=True))
    add = cast(Callable[..., Awaitable[None]], ServerSettings.autojoin_add_prefix.callback)
    await add(cog, _FakeCtx(guild, _member(1)), vc, SimpleNamespace(id=10))
    assert store.autojoin_all(1) == {20: 10}


async def test_myvoice_set_respects_allowed_speakers_when_engine_down() -> None:
    from bot import YomiageBot
    from config import load_config

    saved: dict[int, int] = {}
    bot = SimpleNamespace(
        word_dict=None,
        guild_settings=None,
        user_voice_store=SimpleNamespace(set=lambda uid, sid: saved.__setitem__(uid, sid)),
    )
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    cog._config = load_config({"ALLOWED_SPEAKERS": "3"})

    async def engine_down() -> bool:
        return False

    cog.speakers.ensure_loaded = engine_down  # type: ignore[method-assign]
    ctx = cast(commands.Context, _FakeCtx(SimpleNamespace(id=1), _member(1)))
    await cog._set_voice(ctx, 29)
    assert saved == {} and "存在しません" in cast(_FakeCtx, ctx).sent[0]
    await cog._set_voice(ctx, 3)
    assert saved == {1: 3}
    await cog.cog_unload()


async def test_myvoice_info_shows_effective_voice() -> None:
    """許可外の ID を設定済みなら、実際に使うデフォルトのボイスとそのクレジットを表示する"""
    from bot import YomiageBot
    from config import load_config

    bot = SimpleNamespace(
        word_dict=None,
        guild_settings=None,
        user_voice_store=SimpleNamespace(get=lambda _uid: 29),
    )
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    cog._config = load_config({"ALLOWED_SPEAKERS": "3"})
    cog.speakers.set_speakers([
        {"name": "ずんだもん", "styles": [{"id": 3, "name": "ノーマル"}]},
        {"name": "No.7", "styles": [{"id": 29, "name": "ノーマル"}]},
    ])
    ctx = _FakeCtx(SimpleNamespace(id=1), _member(1))
    # Cog を bot に登録していないため、コマンドの本体を直接呼ぶ
    info = cast(Callable[..., Awaitable[None]], tts_mod.TTS.myvoice_info_prefix.callback)
    await info(cog, ctx)
    assert "ずんだもん / ノーマル" in ctx.sent[0] and "VOICEVOX:ずんだもん" in ctx.sent[0]
    assert "No.7" not in ctx.sent[0] and "`29`" in ctx.sent[0]
    await cog.cog_unload()


# ---- /join の接続失敗


def _join_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> tuple["tts_mod.TTS", "_FakeCtx", list[tuple[str, str]]]:
    """_join_vc が error を送出する状態の TTS と、/join を実行するユーザーの Context を作る"""
    import channel_store
    from bot import YomiageBot

    monkeypatch.setattr(channel_store, "_CHANNELS_FILE", tmp_path / "channels.json")

    notified: list[tuple[str, str]] = []

    async def webhook_send(level: str, title: str, *_args: object, **_kwargs: object) -> None:
        notified.append((level, title))

    bot = SimpleNamespace(
        user_voice_store=SimpleNamespace(get=lambda _uid: 3), word_dict=None, guild_settings=None,
        webhook=SimpleNamespace(send=webhook_send),
    )
    cog = tts_mod.TTS(cast(YomiageBot, bot))

    async def failing_join(_channel: object) -> object:
        raise error

    monkeypatch.setattr(cog, "_join_vc", failing_join)
    guild = SimpleNamespace(id=1)
    voice_channel = SimpleNamespace(id=20, guild=guild)
    # join は ctx.author が discord.Member かどうかで VC を調べるため、本物の Member を最小限で作る
    author = discord.Member.__new__(discord.Member)
    author._user = SimpleNamespace(id=7)  # type: ignore[assignment]
    author.guild = SimpleNamespace(_voice_state_for=lambda _uid: SimpleNamespace(channel=voice_channel))  # type: ignore[assignment]
    ctx = _FakeCtx(guild, author)
    ctx.interaction = None  # type: ignore[attr-defined]
    ctx.channel = SimpleNamespace(id=10)  # type: ignore[attr-defined]
    return cog, ctx, notified


async def test_join_unexpected_error_is_notified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """/join の想定外のエラーは利用者に伝えたうえで運用者にも通知する"""
    cog, ctx, notified = _join_fixture(tmp_path, monkeypatch, RuntimeError("boom"))
    join = cast(Callable[..., Awaitable[None]], tts_mod.TTS.join.callback)
    await join(cog, ctx)
    assert ctx.sent == ["⚠️ 予期しないエラーが発生しました: boom"]
    assert notified == [("error", "VC 参加エラー")]
    assert not cog.channel_store.is_watched(1, 10)
    await cog.cog_unload()


async def test_join_timeout_says_it_timed_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """接続タイムアウトは文言が空のため、タイムアウトしたと伝える（運用者への通知はしない）"""
    cog, ctx, notified = _join_fixture(tmp_path, monkeypatch, TimeoutError())
    join = cast(Callable[..., Awaitable[None]], tts_mod.TTS.join.callback)
    await join(cog, ctx)
    assert ctx.sent == ["⚠️ VC への接続がタイムアウトしました。しばらくしてからもう一度お試しください。"]
    assert notified == []
    await cog.cog_unload()


# ---- owner export_users（prefix）はチャンネルに全ユーザーの ID を出さない


class _ExportUser:
    def __init__(self, fail: bool = False) -> None:
        self.id = 1
        self.fail = fail
        self.dms: list[tuple[str, object]] = []

    async def send(self, msg: str, *, file: object = None) -> None:
        if self.fail:
            raise discord.Forbidden(cast(Any, SimpleNamespace(status=403, reason="Forbidden")), "Cannot send messages to this user")
        self.dms.append((msg, file))


class _ExportCtx(commands.Context):
    """export_users の送り先を記録する Context（チャンネルへの送信は sent に残す）"""

    def __init__(self, guild: object, author: _ExportUser) -> None:
        self._guild = guild
        self._author = author
        self.sent: list[tuple[str, object]] = []

    @property
    def guild(self) -> Any:  # type: ignore[override]
        return self._guild

    @property
    def author(self) -> Any:  # type: ignore[override]
        return self._author

    async def send(self, content: Any = None, **kwargs: Any) -> Any:  # type: ignore[override]
        self.sent.append((content, kwargs.get("file")))


def _export_owner() -> Owner:
    store = SimpleNamespace(export_all=lambda: {"111": 3, "222": 8})
    return Owner(cast("YomiageBot", SimpleNamespace(user_voice_store=store, owner_ids=frozenset({1}))))


async def test_export_users_in_guild_goes_to_dm() -> None:
    user = _ExportUser()
    ctx = _ExportCtx(SimpleNamespace(id=1), user)
    await _export_owner()._export_users(ctx)
    assert len(user.dms) == 1 and isinstance(user.dms[0][1], discord.File)
    # チャンネルにはファイルを出さず、DM に送ったことだけを伝える
    assert ctx.sent == [("📤 エクスポートしたファイルを DM で送りました。", None)]


async def test_export_users_dm_closed_posts_nothing_to_channel() -> None:
    user = _ExportUser(fail=True)
    ctx = _ExportCtx(SimpleNamespace(id=1), user)
    await _export_owner()._export_users(ctx)
    assert user.dms == []
    assert ctx.sent == [("⚠️ DM を送れませんでした。サーバーメンバーからの DM を許可してから、もう一度実行してください。", None)]


async def test_export_users_in_dm_replies_there() -> None:
    user = _ExportUser()
    ctx = _ExportCtx(None, user)
    await _export_owner()._export_users(ctx)
    assert user.dms == []
    assert len(ctx.sent) == 1 and isinstance(ctx.sent[0][1], discord.File)


# ---- 空の VC に移されたときの自動退出


def _move_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple["tts_mod.TTS", Any, list[str], Callable[[list[Any]], Any]]:
    """Bot（id=99）が VC に接続している TTS と、VC・メンバーを作る関数を用意する"""
    import channel_store
    from bot import YomiageBot

    monkeypatch.setattr(channel_store, "_CHANNELS_FILE", tmp_path / "channels.json")
    guild = SimpleNamespace(id=1)
    events: list[str] = []

    async def disconnect(**_kwargs: object) -> None:
        events.append("disconnect")

    vc = SimpleNamespace(channel=None, disconnect=disconnect)
    bot = SimpleNamespace(
        user_voice_store=SimpleNamespace(get=lambda _uid: 3), word_dict=None, guild_settings=None,
        user=SimpleNamespace(id=99), get_guild=lambda _gid: guild,
    )
    cog = tts_mod.TTS(cast(YomiageBot, bot))
    cog.channel_store.add(1, 10)
    monkeypatch.setattr(tts_mod, "_voice_client", lambda _g: vc)

    def channel(members: list[Any]) -> Any:
        return SimpleNamespace(members=members)

    return cog, SimpleNamespace(guild=guild, vc=vc), events, channel


def _state(channel: Any) -> discord.VoiceState:
    return cast(discord.VoiceState, SimpleNamespace(channel=channel))


async def test_moved_to_empty_vc_leaves_like_when_everyone_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bot が人のいない VC に移されたら、人が全員退室したときと同じく自動退出して後片付けする"""
    cog, env, events, channel = _move_fixture(tmp_path, monkeypatch)
    me = cast(discord.Member, SimpleNamespace(id=99, bot=True, guild=env.guild))
    human = SimpleNamespace(bot=False)
    empty = channel([me])
    env.vc.channel = empty

    await cog.on_voice_state_update(me, _state(channel([human])), _state(empty))
    task = cog._auto_leave_tasks[1]
    real_sleep = asyncio.sleep
    monkeypatch.setattr(tts_mod.asyncio, "sleep", lambda _s: real_sleep(0))
    await task
    assert events == ["disconnect"]
    assert not cog.channel_store.is_watched(1, 10)
    await cog.cog_unload()


async def test_moved_to_vc_with_people_cancels_auto_leave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cog, env, _events, channel = _move_fixture(tmp_path, monkeypatch)
    me = cast(discord.Member, SimpleNamespace(id=99, bot=True, guild=env.guild))
    human = SimpleNamespace(bot=False)
    empty, occupied = channel([me]), channel([me, human])

    await cog.on_voice_state_update(me, _state(occupied), _state(empty))
    assert 1 in cog._auto_leave_tasks
    await cog.on_voice_state_update(me, _state(empty), _state(occupied))
    assert 1 not in cog._auto_leave_tasks
    await cog.cog_unload()


async def test_reconnect_and_other_bots_do_not_schedule_auto_leave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """再接続（いったん抜けて入り直す）や、ほかの Bot の移動では自動退出を予約しない"""
    cog, env, _events, channel = _move_fixture(tmp_path, monkeypatch)
    me = cast(discord.Member, SimpleNamespace(id=99, bot=True, guild=env.guild))
    other_bot = cast(discord.Member, SimpleNamespace(id=50, bot=True, guild=env.guild))
    empty = channel([me])

    await cog.on_voice_state_update(me, _state(empty), _state(None))
    await cog.on_voice_state_update(me, _state(None), _state(empty))
    await cog.on_voice_state_update(other_bot, _state(channel([])), _state(empty))
    assert cog._auto_leave_tasks == {}
    await cog.cog_unload()
