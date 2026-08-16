"""Mock ERP 主应用

启动：
    cd mock-erp
    pip install -r requirements.txt
    python seed.py            # 幂等，重复运行不产生重复数据
    uvicorn app.main:app --port 8081

默认端口 8081，与 ERP_Agent/.env 中 ERP_BASE_URL 的默认值保持一致。
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .db import init_db
from .resp import ok
from .routers import alternatives, approvals, inventory, orders, parts, suppliers


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Mock ERP — 3C 电子元器件采购",
    description="自建 ERP 后端，对齐 23 个既有 MCP 工具契约 + 新增替代料域（含推荐编排接口）",
    version="1.0.0",
    lifespan=lifespan,
)

_cors_origins = [
    o.strip() for o in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if o.strip()
]
if any(origin == "*" for origin in _cors_origins):
    raise RuntimeError("CORS_ORIGINS 不允许通配符 '*'")

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "X-Approval-Id", "X-Service-Token"],
)

app.include_router(suppliers.router)
app.include_router(parts.router)
app.include_router(orders.router)
app.include_router(inventory.router)
app.include_router(alternatives.router)
app.include_router(approvals.router)


@app.get("/health")
def health():
    return ok({"status": "up", "domain": "3C 电子元器件采购"})


@app.get("/api/ping")
def ping():
    return ok("pong")


if __name__ == "__main__":
    import uvicorn

    # P0：默认只绑定 127.0.0.1，不监听 0.0.0.0
    host = os.getenv("HOST", "127.0.0.1")
    from .approvals import using_default_service_token
    if host not in {"127.0.0.1", "localhost", "::1"} and using_default_service_token():
        raise SystemExit(
            "拒绝启动：mock-erp 监听非回环地址时必须配置随机的 SERVICE_TOKEN，"
            "不能使用源码默认值 dev-service-token。"
        )
    uvicorn.run(app, host=host, port=8081)
