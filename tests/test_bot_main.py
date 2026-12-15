"""起動処理（bot.main）"""

import dataclasses

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import bot as bot_mod
from config import load_config


async def test_startup_failure_notifies_and_closes_webhook_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """起動に失敗したら通知を送り、通知のために開いたセッションも閉じる"""
    received: list[object] = []

    async def handler(request: web.Request) -> web.Response:
        received.append(await request.json())
        return web.Response(status=204)

    app = web.Application()
    app.router.add_post("/hook", handler)
    server = TestServer(app)
    await server.start_server()

    config = dataclasses.replace(load_config({}), discord_token="dummy")
    monkeypatch.setattr(bot_mod, "get_config", lambda: config)
    bots: list[bot_mod.YomiageBot] = []

    async def failing_start(self: bot_mod.YomiageBot, token: str) -> None:
        bots.append(self)
        self.webhook.url = str(server.make_url("/hook"))
        raise RuntimeError("起動失敗")

    monkeypatch.setattr(bot_mod.YomiageBot, "start", failing_start)
    try:
        with pytest.raises(RuntimeError):
            await bot_mod.main()
        assert len(received) == 1
        session = bots[0].webhook._session
        assert session is not None and session.closed
    finally:
        await server.close()
