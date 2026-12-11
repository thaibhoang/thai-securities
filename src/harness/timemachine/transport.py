"""Kết nối TCBS MCP. Chỉ module timemachine được gọi; agent không bao giờ gọi trực tiếp."""

import json
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Protocol

from anyio.from_thread import BlockingPortal, start_blocking_portal

from harness.config import Settings


class TcbsError(RuntimeError):
    pass


class Transport(Protocol):
    def call(self, tool: str, params: dict[str, Any]) -> Any: ...
    def close(self) -> None: ...


class _RateLimiter:
    def __init__(self, min_interval_ms: int, max_concurrency: int):
        self._min = min_interval_ms / 1000
        self._lock = threading.Lock()
        self._last = 0.0
        self._sem = threading.BoundedSemaphore(max_concurrency)

    def __enter__(self):
        self._sem.acquire()
        with self._lock:
            wait = self._last + self._min - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def __exit__(self, *exc):
        self._sem.release()


def _parse_result(result: Any) -> Any:
    if getattr(result, "isError", False):
        texts = [getattr(c, "text", "") for c in result.content]
        raise TcbsError("; ".join(t for t in texts if t) or "TCBS tool error")
    if getattr(result, "structuredContent", None):
        return result.structuredContent
    texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    raw = "".join(texts)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise TcbsError(f"Không đọc được JSON từ TCBS: {raw[:200]}") from e


class McpTransport:
    """Giữ một phiên MCP (streamable HTTP) trên event loop riêng; gọi đồng bộ, an toàn đa luồng."""

    def __init__(self, settings: Settings):
        if not settings.tcbs_mcp_url:
            raise TcbsError("Chưa cấu hình TCBS_MCP_URL trong .env")
        self._s = settings
        self._limiter = _RateLimiter(settings.tcbs_min_interval_ms, settings.tcbs_max_concurrency)
        self._portal_cm: AbstractContextManager[BlockingPortal] = start_blocking_portal()
        self._portal = self._portal_cm.__enter__()
        try:
            self._session_cm = self._portal.wrap_async_context_manager(self._open())
            self._session = self._session_cm.__enter__()
        except BaseException:
            self._portal_cm.__exit__(None, None, None)
            raise

    def __enter__(self) -> "McpTransport":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _open(self):
        from contextlib import asynccontextmanager

        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        headers = {"Authorization": f"Bearer {self._s.tcbs_mcp_token}"} if self._s.tcbs_mcp_token else {}

        @asynccontextmanager
        async def cm():
            async with create_mcp_http_client(headers=headers) as http:
                async with streamable_http_client(self._s.tcbs_mcp_url, http_client=http) as (r, w):
                    async with ClientSession(r, w) as session:
                        await session.initialize()
                        yield session

        return cm()

    def call(self, tool: str, params: dict[str, Any]) -> Any:
        name = f"{self._s.tcbs_tool_prefix}{tool}"
        with self._limiter:
            result = self._portal.call(
                lambda: self._session.call_tool(name, params, read_timeout_seconds=self._s.tcbs_timeout_s)
            )
        return _parse_result(result)

    def list_tools(self) -> list[str]:
        res = self._portal.call(self._session.list_tools)
        return [t.name for t in res.tools]

    def close(self) -> None:
        try:
            self._session_cm.__exit__(None, None, None)
        finally:
            self._portal_cm.__exit__(None, None, None)


class FakeTransport:
    """Transport giả cho test: trả lời bằng hàm handler(tool, params), đếm số lần gọi."""

    def __init__(self, handler: Callable[[str, dict[str, Any]], Any]):
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._lock = threading.Lock()

    def call(self, tool: str, params: dict[str, Any]) -> Any:
        with self._lock:
            self.calls.append((tool, dict(params)))
        return self._handler(tool, params)

    def close(self) -> None:
        pass
