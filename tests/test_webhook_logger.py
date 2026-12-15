"""Webhook 通知（エラー・警告の運用者向け通知）"""

from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import webhook_logger
from webhook_logger import WebhookLogger


async def _server(statuses: list[int]) -> tuple[TestServer, list[dict[str, Any]]]:
    """受け取った JSON を記録し、statuses の順に HTTP ステータスを返す Webhook の代用品"""
    received: list[dict[str, Any]] = []

    async def handler(request: web.Request) -> web.Response:
        received.append(await request.json())
        status = statuses.pop(0) if statuses else 204
        return web.Response(status=status)

    app = web.Application()
    app.router.add_post("/hook", handler)
    server = TestServer(app)
    await server.start_server()
    return server, received


def _logger(url: str | None) -> WebhookLogger:
    logger = WebhookLogger()
    logger.url = url
    return logger


async def test_disabled_without_url() -> None:
    logger = _logger(None)
    assert not logger.enabled
    await logger.send("error", "x")
    assert logger._session is None


async def test_same_title_is_sent_once_within_cooldown() -> None:
    server, received = await _server([204, 204])
    logger = _logger(str(server.make_url("/hook")))
    try:
        await logger.send("error", "同じ通知")
        await logger.send("error", "同じ通知")
        await logger.send("warning", "同じ通知")  # レベルが違えば別の通知
        assert len(received) == 2
    finally:
        await logger.close()
        await server.close()


async def test_failed_send_is_retried_without_cooldown() -> None:
    server, received = await _server([500, 204])
    logger = _logger(str(server.make_url("/hook")))
    try:
        await logger.send("error", "失敗する通知")
        await logger.send("error", "失敗する通知")
        assert len(received) == 2
    finally:
        await logger.close()
        await server.close()


async def test_embed_contents_are_truncated() -> None:
    server, received = await _server([204])
    logger = _logger(str(server.make_url("/hook")))
    try:
        try:
            raise RuntimeError("boom")
        except RuntimeError as e:
            exc = e
        await logger.send("error", "長い通知", "あ" * 3000, exc=exc, context={"k": "v" * 2000})
        embed = received[0]["embeds"][0]
        assert embed["title"] == "🔴 長い通知"
        assert len(embed["description"]) == 2000
        names = [f["name"] for f in embed["fields"]]
        assert names == ["📋 トレースバック", "🔍 コンテキスト"]
        assert "RuntimeError: boom" in embed["fields"][0]["value"]
        assert len(embed["fields"][1]["value"]) == 1024
    finally:
        await logger.close()
        await server.close()


async def test_first_send_right_after_boot_is_not_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    # 起動直後のマシンでは time.monotonic() が 30 秒未満になる（CI の新しい VM など）
    monkeypatch.setattr(webhook_logger.time, "monotonic", lambda: 5.0)
    server, received = await _server([204])
    logger = _logger(str(server.make_url("/hook")))
    try:
        await logger.send("error", "起動直後の通知")
        assert len(received) == 1
    finally:
        await logger.close()
        await server.close()
