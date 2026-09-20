"""
FastAPI 应用入口（P0 安全加固版）

P0 变更：
1. CORS 改为白名单（来自环境变量 CORS_ORIGINS，默认只允许本地前端）
2. 所有接口需要认证（/health、/、/api/auth/dev-token 除外）
3. 下载接口做路径穿越防护（basename + 解析后路径必须在下载目录内）
4. 默认只绑定 127.0.0.1，不监听 0.0.0.0
5. 成本查询按用户隔离（成本记录带 user_id）
"""
import sys
import os
from pathlib import Path
from contextlib import asynccontextmanager

# 确保项目根目录在 path 中
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from .api.chat import router as chat_router
from .api.history import router as history_router
from .auth import (
    AuthUser,
    get_current_user,
    get_dev_token,
    get_optional_user,
    is_dev_mode,
    require_owner,
)
from .web_config import close_mongo_client
from ..agent.log_utils import web_logger
from ..agent.download_signing import verify_download_token
from ..agent.path_safety import (
    UnsafePathError,
    is_within,
    safe_join,
    sanitize_filename,
    user_download_dir,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    web_logger.info("Starting ERP Agent Web Server...")
    if is_dev_mode():
        web_logger.warning(
            "AUTH: 开发模式 —— 已生成 dev token（见项目根 .dev_token）。"
            "生产环境请配置 AUTH_TOKENS 环境变量。")
    else:
        from ..agent.config import SERVICE_TOKEN
        if SERVICE_TOKEN == "dev-service-token":
            web_logger.warning(
                "SERVICE_TOKEN 仍为源码默认值 dev-service-token："
                "非本机 mock-erp 会拒绝用它登记审批。请配置随机 SERVICE_TOKEN。")
    yield
    # Shutdown
    web_logger.info("Shutting down ERP Agent Web Server...")
    await close_mongo_client()


app = FastAPI(
    title="DeepAgent 智能采购助手",
    description="基于 Harness Engineering 架构的3C 电子元器件采购智能助手 API",
    version="1.0.0",
    lifespan=lifespan,
)

# P0：CORS 白名单（不再允许 "*"）
_cors_origins = [
    o.strip() for o in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if o.strip()
]
if any(origin == "*" for origin in _cors_origins):
    raise RuntimeError(
        "CORS_ORIGINS 不允许通配符 '*'，请配置明确的前端来源白名单"
    )
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

# 注册路由
app.include_router(chat_router)
app.include_router(history_router)

# 文件下载目录（图表等生成文件）
# 实际文件按用户隔离存放在 DOWNLOAD_DIR/users/<user_scope>/ 下。
DOWNLOAD_DIR = Path(__file__).resolve().parent.parent / "download"
DOWNLOAD_DIR.mkdir(exist_ok=True)


def _is_loopback_client(host: str | None) -> bool:
    """仅回环地址（以及测试客户端）可以读取开发模式 token。"""
    return (host or "") in {"127.0.0.1", "::1", "localhost", "testclient"}


@app.get("/api/auth/dev-token")
async def dev_token(request: Request):
    """开发模式专用：返回 dev token。

    P0：仅当 AUTH_TOKENS 未配置（开发模式）时可用；
    生产模式返回 404，防止泄露真实 token。
    """
    token = get_dev_token()
    # 开发模式 token 不能被公网/反向代理客户端拿走：只允许本机直接访问。
    client_host = request.client.host if request.client else None
    if not token or not _is_loopback_client(client_host):
        raise HTTPException(status_code=404, detail="Not Found")
    return {"token": token, "user_id": "dev_user", "dev_mode": True}


@app.get("/api/download/{filename}")
async def download_file(filename: str,
                        exp: str | None = Query(default=None),
                        uid: str | None = Query(default=None),
                        sig: str | None = Query(default=None),
                        user: AuthUser | None = Depends(get_optional_user)):
    """提供生成文件的 HTTP 下载。

    支持两种凭证：
    1. Authorization: Bearer <token>（API 客户端）；
    2. 工具生成的短期签名 URL（浏览器直接点击，不需要 Authorization）。
    两者都必须通过路径净化 + resolve 后的用户目录归属校验。
    """
    signed_user = verify_download_token(
        filename, uid=uid, expires=exp, signature=sig)
    target_user_id = signed_user or (user.user_id if user else None)
    if not target_user_id:
        raise HTTPException(
            status_code=401,
            detail="未登录或下载链接无效/已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        # 只允许访问凭证对应用户自己的下载目录。
        # 净化文件名（basename）+ resolve 后确认仍在该用户目录内。
        user_dir = user_download_dir(target_user_id, create=False)
        safe_name = sanitize_filename(filename)
        file_path = safe_join(user_dir, safe_name)
    except UnsafePathError as e:
        raise HTTPException(status_code=400, detail=f"非法文件名: {e}")

    # 最后一道防线：resolve 后的真实路径必须在当前用户目录内
    if not is_within(user_dir, file_path):
        raise HTTPException(status_code=400, detail="非法路径")

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    return FileResponse(
        path=str(file_path),
        filename=safe_name,
        media_type="application/octet-stream",
    )


@app.get("/")
async def root():
    return {"message": "DeepAgent 智能采购助手 API", "version": "1.0.0"}


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/api/cost/{thread_id}")
async def cost_summary(thread_id: str,
                       user: AuthUser = Depends(get_current_user)):
    """查询某会话的 token 消耗与成本估算（P0：归属校验）。

    ⚠️ 返回的 cost 是【估算值】（单价按公开价目表量级），不是账单金额。
    """
    from ..agent.token_cost import get_tracker
    from .agent_loader import agent_loader

    owner = await agent_loader.get_thread_owner(thread_id)
    require_owner(owner, user, "会话")

    return {
        "code": 200,
        "message": "操作成功",
        "data": get_tracker().summary(thread_id, user_id=user.user_id),
    }


@app.get("/api/cost")
async def cost_all(user: AuthUser = Depends(get_current_user)):
    """查询当前用户的成本聚合（P0：只返回自己的数据）。"""
    from ..agent.token_cost import get_tracker
    return {
        "code": 200,
        "message": "操作成功",
        "data": get_tracker().all_summaries(user_id=user.user_id),
    }


@app.get("/api/llm-routes")
async def llm_routes(user: AuthUser = Depends(get_current_user)):
    """查看当前模型路由表（按任务类型，非智能路由）。"""
    from ..agent.llm_routes import DEFAULT_ROUTES, EVAL_MODE
    return {
        "code": 200,
        "data": {
            "eval_mode": EVAL_MODE,
            "routes": {
                role: {
                    "model": r.model,
                    "inputPricePer1k": r.input_price_per_1k,
                    "outputPricePer1k": r.output_price_per_1k,
                    "note": r.note,
                }
                for role, r in DEFAULT_ROUTES.items()
            },
        },
    }


if __name__ == "__main__":
    import uvicorn

    # P0：默认只绑定 127.0.0.1，不监听 0.0.0.0
    host = os.getenv("HOST", "127.0.0.1")
    if is_dev_mode() and host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit(
            "拒绝启动：开发模式未配置 AUTH_TOKENS，不能监听非回环地址 "
            f"{host}。请配置 AUTH_TOKENS，或仅绑定 127.0.0.1。"
        )
    uvicorn.run(app, host=host, port=8000)
