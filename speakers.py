"""VOICEVOX のスピーカー一覧（/speakers）のキャッシュと、クレジット表記の解決"""

import asyncio
from collections.abc import Callable
from typing import Protocol

from voicevox import VoicevoxError

# キャラクター名だけでは足りない、規約で指定されたクレジット表記
# 出典: https://github.com/VOICEVOX/voicevox_blog/tree/main/src/assets/library-term-intro-markdowns （2026-10-02 確認）
_CREDIT_OVERRIDES = {
    "もち子さん": "VOICEVOX:もち子(cv 明日葉よもぎ)",
    "Voidoll": "VOICEVOX:Voidoll(CV:丹下桜)",
    "ユーレイちゃん": "VOICEVOX:ユーレイちゃん(CV:神崎零)",
    "里石ユカ": "VOICEVOX:里石ユカ（つぼみ）",
}


def credit_for(character: str) -> str:
    """キャラクター名から VOICEVOX のクレジット表記を返す"""
    return _CREDIT_OVERRIDES.get(character, f"VOICEVOX:{character}")


class SpeakerSource(Protocol):
    """スピーカー一覧を返す ENGINE（VoicevoxClient が満たす）"""

    async def get_speakers(self) -> list[dict]: ...


class SpeakerCatalog:
    """ENGINE のスピーカー一覧を初回取得後に保持し、ID から名前・クレジットを引く。

    is_allowed は運用者の ALLOWED_SPEAKERS による制限（Config.is_speaker_allowed）。
    取得に失敗したときは各メソッドが None を返し、次の呼び出しで取得し直す。
    """

    def __init__(self, source: SpeakerSource, is_allowed: Callable[[int], bool]):
        self._source = source
        self.is_allowed = is_allowed
        # /speakers の応答そのもの（/myvoice list の並び順を保つ）
        self.speakers: list[dict] | None = None
        # style_id → (キャラクター名, スタイル名)
        self.id_map: dict[int, tuple[str, str]] | None = None
        self._lock = asyncio.Lock()

    def set_speakers(self, speakers: list[dict]) -> None:
        self.speakers = speakers
        self.id_map = {
            style["id"]: (sp["name"], style["name"])
            for sp in speakers
            for style in sp["styles"]
        }

    async def ensure_loaded(self) -> bool:
        """一覧を初回のみ取得する。成功で True、ENGINE に接続できなければ False"""
        if self.id_map is not None:
            return True
        async with self._lock:
            if self.id_map is not None:
                return True
            try:
                self.set_speakers(await self._source.get_speakers())
            except VoicevoxError:
                return False
            return True

    async def reload(self) -> bool:
        """キャッシュを捨てて取得し直す（/reload_speakers）"""
        async with self._lock:
            self.speakers = None
            self.id_map = None
        return await self.ensure_loaded()

    async def _entry(self, speaker_id: int) -> tuple[str, str] | None:
        if not await self.ensure_loaded() or self.id_map is None:
            return None
        return self.id_map.get(speaker_id)

    async def valid_ids(self) -> set[int] | None:
        """使用を許可された実在の speaker_id。ENGINE に接続できなければ None"""
        if not await self.ensure_loaded() or self.id_map is None:
            return None
        return {sid for sid in self.id_map if self.is_allowed(sid)}

    async def display_name(self, speaker_id: int) -> str | None:
        """「キャラ名 / スタイル名」。不明なら None"""
        entry = await self._entry(speaker_id)
        return f"{entry[0]} / {entry[1]}" if entry else None

    async def credit(self, speaker_id: int) -> str | None:
        """クレジット表記（例: VOICEVOX:ずんだもん）。不明なら None"""
        entry = await self._entry(speaker_id)
        return credit_for(entry[0]) if entry else None

    async def credits(self, speaker_ids: set[int]) -> list[str] | None:
        """指定 ID のうち許可されたもののクレジット一覧（キャラクター単位・重複なし）。接続できなければ None"""
        if not await self.ensure_loaded() or self.id_map is None:
            return None
        characters = {
            self.id_map[sid][0]
            for sid in speaker_ids
            if sid in self.id_map and self.is_allowed(sid)
        }
        return sorted(credit_for(c) for c in characters)

    def listing(self) -> list[str]:
        """/myvoice list 用の行（許可されたスタイルを持つキャラクターだけ）。ensure_loaded の後に呼ぶ"""
        lines: list[str] = []
        for sp in self.speakers or []:
            styles = [s for s in sp["styles"] if self.is_allowed(s["id"])]
            if not styles:
                continue
            text = " | ".join(f"{s['name']}: `{s['id']}`" for s in styles)
            lines.append(f"**{sp['name']}**\n　{text}")
        return lines
