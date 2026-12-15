import json
from pathlib import Path

from channel_store import _validate_channels, _validate_dict
from json_store import load_json, save_json
from user_store import _validate_users


def test_save_then_load_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "users.json"
    save_json(path, {"1": 3})
    assert load_json(path, _validate_users, {}) == {"1": 3}


def test_save_rotates_backups(tmp_path: Path) -> None:
    path = tmp_path / "users.json"
    for i in range(5):
        save_json(path, {"1": i})
    assert json.loads(path.read_text(encoding="utf-8")) == {"1": 4}
    assert json.loads(path.with_suffix(".bak1").read_text(encoding="utf-8")) == {"1": 3}
    assert json.loads(path.with_suffix(".bak3").read_text(encoding="utf-8")) == {"1": 1}
    assert not path.with_suffix(".bak4").exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_broken_json_falls_back_to_backup(tmp_path: Path) -> None:
    path = tmp_path / "users.json"
    save_json(path, {"1": 3})
    save_json(path, {"1": 5})
    path.write_text("{broken", encoding="utf-8")
    assert load_json(path, _validate_users, {}) == {"1": 3}


def test_schema_mismatch_falls_back_to_backup(tmp_path: Path) -> None:
    path = tmp_path / "users.json"
    save_json(path, {"1": 3})
    save_json(path, {"1": "not-int"})
    assert load_json(path, _validate_users, {}) == {"1": 3}


def test_missing_files_return_default(tmp_path: Path) -> None:
    assert load_json(tmp_path / "none.json", _validate_users, {}) == {}


def test_validate_channels() -> None:
    assert _validate_channels({"10": [1, 2]}) == {10: {1, 2}}
    assert _validate_channels({"abc": [1]}) is None
    assert _validate_channels({"10": ["1"]}) is None
    assert _validate_channels([]) is None


def test_validate_dict() -> None:
    assert _validate_dict({"10": {"a": "b"}}) == {10: {"a": "b"}}
    assert _validate_dict({"10": {"a": 1}}) is None
    assert _validate_dict({"x": {}}) is None


def test_validate_users_rejects_bool() -> None:
    assert _validate_users({"1": True}) is None


def test_channel_clear_without_entries_keeps_backups(tmp_path: Path) -> None:
    """登録のないギルドの clear（/leave のたびに呼ばれる）で保存せず、バックアップを押し出さない"""
    from channel_store import ChannelStore

    path = tmp_path / "channels.json"
    store = ChannelStore(path)
    store.add(1, 10)
    store.add(1, 11)
    backup = path.with_suffix(".bak1").read_text(encoding="utf-8")

    store.clear(2)
    assert path.with_suffix(".bak1").read_text(encoding="utf-8") == backup
    assert not path.with_suffix(".bak2").exists()

    store.clear(1)
    assert ChannelStore(path).get(1) == set()


def test_setting_same_value_does_not_save(tmp_path: Path) -> None:
    """同じ値を設定し直しても保存しない（バックアップの世代を押し出さない）"""
    from channel_store import WordDict
    from guild_settings import GuildSettingsStore
    from user_store import UserVoiceStore

    users = UserVoiceStore(path=tmp_path / "users.json")
    words = WordDict(tmp_path / "dict.json")
    settings = GuildSettingsStore(tmp_path / "gs.json")
    users.set(1, 8)
    words.add(1, "cat", "ねこ")
    settings.set_autojoin(1, 20, 10)
    settings.set_read_name(1, True)
    files = sorted(tmp_path.iterdir())
    mtimes = {p: p.stat().st_mtime_ns for p in files}

    users.set(1, 8)
    words.add(1, "cat", "ねこ")
    settings.set_autojoin(1, 20, 10)
    settings.set_read_name(1, True)
    settings.set_read_name(2, False)  # 未設定のサーバーで既定値（オフ）にしても保存しない
    assert sorted(tmp_path.iterdir()) == files
    assert {p: p.stat().st_mtime_ns for p in files} == mtimes

    # 値が変われば保存する
    users.set(1, 3)
    words.add(1, "cat", "ネコ")
    settings.set_autojoin(1, 20, 11)
    settings.set_read_name(1, False)
    assert users.get(1) == 3
    assert UserVoiceStore(path=tmp_path / "users.json").get(1) == 3
    assert WordDict(tmp_path / "dict.json").all(1) == {"cat": "ネコ"}
    reloaded = GuildSettingsStore(tmp_path / "gs.json")
    assert reloaded.autojoin_text(1, 20) == 11
    assert not reloaded.read_name(1)
