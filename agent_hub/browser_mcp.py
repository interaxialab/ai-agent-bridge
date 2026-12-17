"""
MCP-сервер bridge_browser: браузер для фоновых задач Antigravity, отдельный на каждую задачу.

Antigravity держит один процесс MCP-сервера на все чаты, а у @playwright/mcp одна активная вкладка на процесс:
параллельные задачи переключали её друг другу. Здесь на каждый чат поднимается свой @playwright/mcp со своим
Chrome без окна и пустым профилем: вкладки, cookie и размер окна у задач раздельные. Чат определяется по
_meta["antigravity.google/conversation_id"], который Antigravity ставит в каждый вызов сам, — модель его не выбирает.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from typing import Any, Optional

import mcp.types as types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bridge_config as cfg  # noqa: E402

MAX_SESSIONS = 6          # одновременно открытых браузеров (каждый — свой Chrome)
IDLE_CLOSE_S = 600.0      # закрыть браузер задачи после простоя
CALL_TIMEOUT_S = 150.0    # Antigravity рвёт вызов MCP через 180 с
CONVERSATION_META_KEY = "antigravity.google/conversation_id"
NO_CHAT = "без чата"      # клиент не передал номер чата: у такого клиента один общий браузер


def chat_of(meta: Any) -> str:
    return str((getattr(meta, "model_extra", None) or {}).get(CONVERSATION_META_KEY) or NO_CHAT)


def playwright_params() -> StdioServerParameters:
    return StdioServerParameters(command=str(cfg.NODE_JS_EXE), args=[
        str(cfg.PLAYWRIGHT_MCP_JS), "--browser", "chrome", "--headless", "--isolated",
        "--viewport-size", "1280x800", "--codegen", "none", "--file-paths", "absolute",
        "--output-dir", str(cfg.SCREENSHOT_DIR / "browser")])


class BrowserSession:
    """Один @playwright/mcp. Открывается, работает и закрывается в одной asyncio-задаче (требование anyio)."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.last_used = time.monotonic()
        self.pending = 0
        self.tools: list[types.Tool] = []
        self.ready: asyncio.Future = asyncio.get_running_loop().create_future()
        self.worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        fut: Optional[asyncio.Future] = None
        try:
            async with stdio_client(playwright_params()) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    self.tools = (await s.list_tools()).tools
                    self.ready.set_result(True)
                    while True:
                        item = await self.queue.get()
                        if item is None:
                            return
                        name, args, fut = item
                        try:
                            res: Any = await asyncio.wait_for(s.call_tool(name, args), CALL_TIMEOUT_S)
                        except asyncio.TimeoutError:
                            res = RuntimeError(f"{name}: браузер не ответил за {CALL_TIMEOUT_S:.0f} с")
                        if not fut.done():
                            fut.set_exception(res) if isinstance(res, Exception) else fut.set_result(res)
        except Exception as e:  # noqa: BLE001
            err = RuntimeError(f"Браузер задачи остановился: {type(e).__name__}: {e}")
            for f in (self.ready, fut):
                if f is not None and not f.done():
                    f.set_exception(err)
        finally:
            while not self.queue.empty():
                item = self.queue.get_nowait()
                if item and not item[2].done():
                    item[2].set_exception(RuntimeError("Браузер задачи закрыт; повторите вызов."))

    @property
    def alive(self) -> bool:
        return not self.worker.done()

    async def call(self, name: str, args: dict) -> types.CallToolResult:
        self.pending += 1
        try:
            await asyncio.shield(self.ready)
            fut = asyncio.get_running_loop().create_future()
            await self.queue.put((name, args, fut))
            return await fut
        finally:
            self.pending -= 1
            self.last_used = time.monotonic()

    async def close(self) -> None:
        await self.queue.put(None)
        done, _ = await asyncio.wait([self.worker], timeout=15)
        if not done:
            self.worker.cancel()


class Pool:
    def __init__(self) -> None:
        self.sessions: dict[str, BrowserSession] = {}
        self._tools: Optional[list[types.Tool]] = None
        self._spare: Optional[BrowserSession] = None
        self._lock = asyncio.Lock()

    async def list_tools(self) -> list[types.Tool]:
        async with self._lock:
            if self._tools is None:
                spare = BrowserSession()  # Chrome ещё не запущен: он стартует при первом действии
                await spare.ready
                self._spare = spare
                self._tools = spare.tools
            return self._tools

    async def get(self, task: str) -> BrowserSession:
        async with self._lock:
            s = self.sessions.get(task)
            if s and s.alive:
                s.last_used = time.monotonic()
                return s
            self.sessions.pop(task, None)
            live = {k: v for k, v in self.sessions.items() if v.alive}
            if len(live) >= MAX_SESSIONS:
                idle = [k for k, v in live.items() if not v.pending and time.monotonic() - v.last_used > 120]
                if not idle:
                    raise RuntimeError(f"Заняты все браузеры ({MAX_SESSIONS} задач). Подождите минуту и повторите вызов.")
                oldest = min(idle, key=lambda k: live[k].last_used)
                await self.sessions.pop(oldest).close()
            s, self._spare = self._spare, None
            if s is None or not s.alive:
                s = BrowserSession()
            s.last_used = time.monotonic()
            self.sessions[task] = s
            return s

    async def call(self, task: str, name: str, args: dict) -> types.CallToolResult:
        s = await self.get(task)
        res = await s.call(name, args)
        if name == "browser_close":
            async with self._lock:
                if self.sessions.get(task) is s:
                    self.sessions.pop(task)
            await s.close()
        return res

    async def reap(self) -> None:
        while True:
            await asyncio.sleep(30)
            await self.reap_once()

    async def reap_once(self) -> None:
        async with self._lock:
            old = [k for k, v in self.sessions.items()
                   if not v.alive or (not v.pending and time.monotonic() - v.last_used > IDLE_CLOSE_S)]
            closing = [self.sessions.pop(k) for k in old]
        for s in closing:
            if s.alive:
                await s.close()

    async def close_all(self) -> None:
        for s in [*self.sessions.values(), *([self._spare] if self._spare else [])]:
            if s.alive:
                await s.close()


async def main() -> None:
    server: Server = Server("bridge_browser")
    pool = Pool()

    @server.list_tools()
    async def _list() -> list[types.Tool]:
        return await pool.list_tools()

    @server.call_tool()
    async def _call(name: str, arguments: dict) -> types.CallToolResult:
        return await pool.call(chat_of(server.request_context.meta), name, arguments or {})

    reaper = asyncio.create_task(pool.reap())
    try:
        async with stdio_server() as (r, w):
            await server.run(r, w, server.create_initialization_options())
    finally:
        reaper.cancel()
        await pool.close_all()


if __name__ == "__main__":
    asyncio.run(main())
