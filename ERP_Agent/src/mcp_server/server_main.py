"""MCP Server 入口（P0：服务间认证 + 默认本机监听）

FastMCP 实例创建，注册所有 tools，SSE 传输协议

P0 安全变更：
1. 默认监听 127.0.0.1（不再 0.0.0.0）
2. 配置 MCP_AUTH_TOKEN 后，所有请求必须携带
   Authorization: Bearer <token>，否则 401
3. agent 后端（mcp_client.py）连接时自动带上该令牌

工具总数：26（既有 23 + 新增替代料域 3）
业务域：供应商 / 物料 / 订单 / 库存 / 替代料（五大域）
"""
import sys
import os
import hmac

# 确保项目根目录在 path 中
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from fastmcp import FastMCP
from src.mcp_server.server_config import MCP_AUTH_TOKEN, MCP_HOST, MCP_PORT
from src.mcp_server.tools.suppliers_tools import register_supplier_tools
from src.mcp_server.tools.parts_tools import register_parts_tools
from src.mcp_server.tools.order_tools import register_order_tools
from src.mcp_server.tools.inventory_tools import register_inventory_tools
from src.mcp_server.tools.alternatives_tools import register_alternative_tools

# 创建 MCP Server 实例
mcp = FastMCP(
    name="ERP-Procurement-MCP",
    instructions=(
        "3C 电子元器件采购管理系统 MCP 网关，共 26 个工具，覆盖五大域："
        "供应商(5) / 物料(5) / 订单(7) / 库存(6) / 替代料(3)。"
        "替代料域提供宽召回、确定性校验与写入能力，用于处理停产(EOL)、"
        "不推荐新设计(NRND)及缺货物料的替换场景。"
    ),
)

# 注册所有工具
register_supplier_tools(mcp)
register_parts_tools(mcp)
register_order_tools(mcp)
register_inventory_tools(mcp)
register_alternative_tools(mcp)


def _wrap_with_auth(app):
    """用纯 ASGI 包装器给 app 加认证（不依赖中间件框架）。"""
    if not MCP_AUTH_TOKEN:
        return app

    async def wrapper(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            auth = (headers.get(b"authorization") or b"").decode(
                "latin-1", errors="replace").strip()
            expected = f"Bearer {MCP_AUTH_TOKEN}"
            if not hmac.compare_digest(auth, expected):
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json")],
                })
                await send({
                    "type": "http.response.body",
                    "body": b'{"error": "unauthorized"}',
                })
                return
        await app(scope, receive, send)

    return wrapper


def _is_loopback_host(host: str) -> bool:
    return (host or "").strip().lower() in {"127.0.0.1", "localhost", "::1"}


def _validate_bind_security() -> None:
    """非回环监听必须启用服务间认证，否则拒绝启动（fail closed）。"""
    if _is_loopback_host(MCP_HOST):
        return
    if not MCP_AUTH_TOKEN or len(MCP_AUTH_TOKEN) < 16:
        raise SystemExit(
            f"拒绝启动：MCP 绑定在非回环地址 {MCP_HOST}，必须配置长度 >= 16 "
            "的 MCP_AUTH_TOKEN（或仅监听 127.0.0.1）。"
        )


if __name__ == "__main__":
    _validate_bind_security()
    print(f"[MCP] Starting MCP Server on {MCP_HOST}:{MCP_PORT} (SSE transport)")
    print("   Tools: suppliers(5) + parts(5) + orders(7) + inventory(6) + alternatives(3) = 26")
    print(f"   Auth: {'enabled (Bearer token)' if MCP_AUTH_TOKEN else 'disabled (local only)'}")

    if MCP_AUTH_TOKEN:
        # 用 http_app + ASGI 包装器的方式启动（支持 SSE 传输）
        app = mcp.http_app(transport="sse")
        app = _wrap_with_auth(app)
        import uvicorn
        uvicorn.run(app, host=MCP_HOST, port=MCP_PORT)
    else:
        mcp.run(transport="sse", host=MCP_HOST, port=MCP_PORT)
