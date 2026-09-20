"""
MCP 工具加载模块

使用 MCP SDK 原生客户端（mcp.client.sse）连接 MCP Server，
把 MCP 工具包装成 LangChain BaseTool，供 deepagents 使用。

为什么不用 langchain-mcp-adapters：
    fastmcp 4.x 依赖 MCP SDK v2（mcp>=2.0），而 langchain-mcp-adapters 0.3.2
    仍要求 mcp<2.0，两者在依赖上无法共存。项目需要 fastmcp 作为 MCP Server，
    所以客户端侧改用 SDK 原生 API（ClientSession + sse_client），
    自行完成 tool schema → LangChain StructuredTool 的转换。

生产级实现：
- 连接重试（指数退避）
- 工具列表缓存（TTL）
- 优雅降级（MCP 不可用时返回空工具列表，Agent 仍可对话）
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import Field, create_model

from ..config import MCP_SSE_URL
from ..log_utils import mcp_logger

# 重试配置
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0
RETRY_BACKOFF_FACTOR = 2.0

# 缓存
_cached_tools: List[BaseTool] | None = None
_cache_time: float = 0
CACHE_TTL = 300  # 5 分钟

# JSON Schema 类型 → Python 类型
_JSON_TYPE_MAP: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}


def _build_args_schema(tool_name: str, input_schema: dict) -> type:
    """把 MCP 工具的 inputSchema 转成 pydantic 模型，供 LangChain 工具使用。

    MCP 工具描述形如：
        {"type": "object",
         "properties": {"current": {"type": "integer", "description": "页码"}},
         "required": ["current"]}

    需要转成 pydantic 模型，否则 LLM 无法正确生成参数。
    """
    props = (input_schema or {}).get("properties", {}) or {}
    required = set((input_schema or {}).get("required", []) or [])

    fields: dict[str, Any] = {}
    for name, spec in props.items():
        spec = spec or {}
        py_type = _JSON_TYPE_MAP.get(spec.get("type"), str)
        desc = spec.get("description", "")

        # 可选参数必须有默认值，否则 pydantic 会强制要求
        if name in required:
            fields[name] = (py_type, Field(..., description=desc))
        else:
            fields[name] = (py_type | None, Field(None, description=desc))

    model_name = "".join(p.capitalize() for p in tool_name.split("_")) + "Args"
    if not fields:
        # 无参数工具
        return create_model(model_name)
    return create_model(model_name, **fields)


def _make_langchain_tool(mcp_tool: Any, session_factory) -> BaseTool:
    """把单个 MCP 工具包装为 LangChain StructuredTool。"""
    name = mcp_tool.name
    description = mcp_tool.description or f"MCP tool: {name}"
    input_schema = getattr(mcp_tool, "inputSchema", None) or \
        getattr(mcp_tool, "input_schema", None) or {}

    args_schema = _build_args_schema(name, input_schema)

    async def _run(**kwargs) -> str:
        # 过滤 None 值（可选参数未传时不发给服务端）
        arguments = {k: v for k, v in kwargs.items() if v is not None}

        # ★ P0：写操作自动注入审批令牌。
        #   审批令牌来自请求上下文（用户点"批准"后由 resume 流程写入），
        #   不暴露给 LLM，也不接受 LLM 传入的值（强制覆盖）。
        #   若上下文里没有令牌（绕过 HITL 直接调工具），
        #   mock-erp 会返回 403 —— 这就是"服务端强制审批"的落点。
        from .approval_client import is_write_tool
        if is_write_tool(name):
            from ..request_context import get_approval_id
            approval_id = get_approval_id(name)
            # 无论 LLM 传了什么，都以服务端上下文为准
            arguments.pop("approval_id", None)
            if approval_id:
                arguments["approval_id"] = approval_id

        async with session_factory() as session:
            result = await session.call_tool(name, arguments)
        # MCP 返回 CallToolResult，content 是内容块列表
        parts: list[str] = []
        for block in getattr(result, "content", []) or []:
            text = getattr(block, "text", None)
            if text is not None:
                parts.append(text)
        return "\n".join(parts) if parts else ""

    return StructuredTool(
        name=name,
        description=description,
        args_schema=args_schema,
        coroutine=_run,
        func=lambda **kw: asyncio.run(_run(**kw)),
    )


def _mcp_auth_headers() -> dict:
    """MCP 服务间认证头（配置了 MCP_AUTH_TOKEN 才返回）。"""
    import os
    token = os.getenv("MCP_AUTH_TOKEN", "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


async def _list_tools_once(url: str) -> List[Any]:
    """连接一次 MCP Server，列出所有工具。"""
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    headers = _mcp_auth_headers()
    kwargs = {"headers": headers} if headers else {}
    async with sse_client(url, **kwargs) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            resp = await session.list_tools()
            return list(resp.tools)


async def load_mcp_tools(force_refresh: bool = False) -> List[BaseTool]:
    """异步加载 MCP 工具列表（带重试和缓存）。"""
    global _cached_tools, _cache_time

    if not force_refresh and _cached_tools is not None:
        if time.time() - _cache_time < CACHE_TTL:
            return _cached_tools

    mcp_logger.info(f"Connecting to MCP Server: {MCP_SSE_URL}")

    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            raw_tools = await _list_tools_once(MCP_SSE_URL)
            if not raw_tools:
                mcp_logger.warning("MCP Server returned 0 tools")
                return []

            from mcp import ClientSession
            from mcp.client.sse import sse_client

            _headers = _mcp_auth_headers()

            def session_factory():
                return _SessionCtx(MCP_SSE_URL, sse_client, ClientSession,
                                   headers=_headers)

            tools = [_make_langchain_tool(t, session_factory) for t in raw_tools]
            _cached_tools = tools
            _cache_time = time.time()
            mcp_logger.info(
                f"Loaded {len(tools)} MCP tools: {[t.name for t in tools]}"
            )
            return tools

        except Exception as e:
            last_error = e
            delay = RETRY_BASE_DELAY * (RETRY_BACKOFF_FACTOR ** attempt)
            mcp_logger.warning(
                f"MCP connection attempt {attempt + 1}/{MAX_RETRIES} failed: {e}. "
                f"Retrying in {delay:.1f}s..."
            )
            if attempt < MAX_RETRIES - 1:
                await asyncio.sleep(delay)

    mcp_logger.error(
        f"All {MAX_RETRIES} MCP connection attempts failed. Last error: {last_error}. "
        f"Agent will operate without ERP tools."
    )
    return []


class _SessionCtx:
    """每次工具调用建立独立 SSE 会话（MCP SSE 连接不适合跨调用复用）。"""

    def __init__(self, url: str, sse_client_fn, session_cls,
                 headers: dict | None = None):
        self._url = url
        self._sse_client = sse_client_fn
        self._session_cls = session_cls
        self._headers = headers or {}
        self._stack = None
        self._session = None

    async def __aenter__(self):
        # P0：携带服务间认证令牌（MCP_AUTH_TOKEN）
        kwargs = {"headers": self._headers} if self._headers else {}
        self._sse_ctx = self._sse_client(self._url, **kwargs)
        read, write = await self._sse_ctx.__aenter__()
        self._session_ctx = self._session_cls(read, write)
        self._session = await self._session_ctx.__aenter__()
        await self._session.initialize()
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        try:
            await self._session_ctx.__aexit__(exc_type, exc, tb)
        finally:
            await self._sse_ctx.__aexit__(exc_type, exc, tb)
        return False


def load_mcp_tools_sync(force_refresh: bool = False) -> List[BaseTool]:
    """同步包装：加载 MCP 工具列表。

    - 无事件循环 → asyncio.run()
    - 有运行中的事件循环 → 新线程 + asyncio.run()
    """
    global _cached_tools, _cache_time
    if not force_refresh and _cached_tools is not None:
        if time.time() - _cache_time < CACHE_TTL:
            return _cached_tools

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(asyncio.run, load_mcp_tools(force_refresh))
            return future.result(timeout=30)
    return asyncio.run(load_mcp_tools(force_refresh))


def invalidate_cache() -> None:
    global _cached_tools, _cache_time
    _cached_tools = None
    _cache_time = 0
    mcp_logger.info("MCP tools cache invalidated")
