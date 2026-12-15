"""SpeakerCatalog（スピーカー一覧のキャッシュとクレジット表記）のテスト"""

from speakers import SpeakerCatalog
from voicevox import VoicevoxError

_SPEAKERS = [
    {"name": "ずんだもん", "styles": [{"id": 3, "name": "ノーマル"}, {"id": 1, "name": "あまあま"}]},
    {"name": "もち子さん", "styles": [{"id": 20, "name": "ノーマル"}]},
]


class _FakeEngine:
    def __init__(self) -> None:
        self.calls = 0
        self.down = False

    async def get_speakers(self) -> list[dict]:
        self.calls += 1
        if self.down:
            raise VoicevoxError("down")
        return _SPEAKERS


async def test_fetches_once_and_resolves_names() -> None:
    engine = _FakeEngine()
    catalog = SpeakerCatalog(engine, lambda _sid: True)
    assert await catalog.display_name(1) == "ずんだもん / あまあま"
    assert await catalog.credit(20) == "VOICEVOX:もち子(cv 明日葉よもぎ)"
    assert await catalog.credit(999) is None
    assert await catalog.valid_ids() == {1, 3, 20}
    assert engine.calls == 1


async def test_engine_down_returns_none_and_retries_later() -> None:
    engine = _FakeEngine()
    engine.down = True
    catalog = SpeakerCatalog(engine, lambda _sid: True)
    assert await catalog.ensure_loaded() is False
    assert await catalog.valid_ids() is None
    assert await catalog.credits({3}) is None
    engine.down = False
    assert await catalog.credits({3, 1}) == ["VOICEVOX:ずんだもん"]


async def test_reload_fetches_again_and_respects_allowed() -> None:
    engine = _FakeEngine()
    catalog = SpeakerCatalog(engine, lambda sid: sid != 1)
    assert await catalog.reload() and await catalog.reload()
    assert engine.calls == 2
    assert catalog.listing() == ["**ずんだもん**\n　ノーマル: `3`", "**もち子さん**\n　ノーマル: `20`"]
    assert await catalog.credits({1}) == []
