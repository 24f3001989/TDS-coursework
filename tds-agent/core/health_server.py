"""Lightweight aiohttp health endpoint so Hugging Face Spaces / Koyeb keep the worker alive."""

from __future__ import annotations

import time
from typing import Callable, Optional

from aiohttp import web


class HealthServer:
    """Exposes GET / and GET /health with basic runtime status (zero secrets)."""

    def __init__(self, port: int, status_provider: Optional[Callable[[], dict]] = None) -> None:
        self.port = port
        self.status_provider = status_provider
        self.started_at = time.time()
        self._runner: Optional[web.AppRunner] = None

    async def _handle_health(self, request: web.Request) -> web.Response:
        payload = {
            "status": "ok",
            "uptime_seconds": round(time.time() - self.started_at, 1),
        }
        if self.status_provider is not None:
            try:
                payload.update(self.status_provider())
            except Exception as exc:
                payload["detail_error"] = type(exc).__name__
        return web.json_response(payload)

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/", self._handle_health)
        app.router.add_get("/health", self._handle_health)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host="0.0.0.0", port=self.port)
        await site.start()

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
