"""认证与授权基础模块

设计目标（P0）：
1. 所有 API 必须校验登录身份 —— 身份来自服务端，不信任请求体里的 user_id
2. 资源归属校验 —— 会话/消息/成本查询只能访问属于自己的资源
3. 开发环境默认只绑定 127.0.0.1，不监听 0.0.0.0

认证方式：
    Authorization: Bearer <token>

Token 配置（环境变量 AUTH_TOKENS）：
    AUTH_TOKENS=token1:user_a:Alice;token2:user_b:Bob
    分号分隔多个用户，冒号分隔 token:user_id:username

开发模式：
    未配置 AUTH_TOKENS 时自动生成一个 dev token，写入 .dev_token 文件
    （已 gitignore），并在启动日志打印。前端开发时从 /api/auth/dev-token 获取。
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from fastapi import Depends, Header, HTTPException, status

# dev token 文件位置（项目根目录）
_ROOT = Path(__file__).resolve().parent.parent.parent
_DEV_TOKEN_FILE = _ROOT / ".dev_token"

# 内存中的 token → 用户映射（启动时加载）
_tokens: dict[str, "AuthUser"] = {}
_dev_mode: bool = False


@dataclass(frozen=True)
class AuthUser:
    user_id: str
    username: str
    token: str = ""


def _load_tokens() -> None:
    """从环境变量加载 token 映射；未配置则生成 dev token。"""
    global _tokens, _dev_mode
    _tokens = {}
    raw = os.getenv("AUTH_TOKENS", "").strip()

    if raw:
        _dev_mode = False
        for item in raw.split(";"):
            item = item.strip()
            if not item:
                continue
            parts = item.split(":")
            if len(parts) < 2:
                continue
            token, user_id = parts[0].strip(), parts[1].strip()
            username = parts[2].strip() if len(parts) > 2 else user_id
            if token and user_id:
                _tokens[token] = AuthUser(user_id, username, token)
        return

    # 开发模式：生成/复用 dev token
    _dev_mode = True
    dev_token = os.getenv("DEV_AUTH_TOKEN", "").strip()
    if not dev_token:
        if _DEV_TOKEN_FILE.exists():
            try:
                dev_token = _DEV_TOKEN_FILE.read_text(encoding="utf-8").strip()
            except OSError:
                dev_token = ""
        if not dev_token:
            dev_token = "dev-" + secrets.token_urlsafe(24)
            try:
                _DEV_TOKEN_FILE.write_text(dev_token, encoding="utf-8")
                try:
                    os.chmod(_DEV_TOKEN_FILE, 0o600)
                except OSError:
                    pass
            except OSError:
                pass
    _tokens[dev_token] = AuthUser("dev_user", "开发用户", dev_token)


def is_dev_mode() -> bool:
    return _dev_mode


def get_dev_token() -> Optional[str]:
    """开发模式下返回 dev token（仅当 _dev_mode=True 时有值）。"""
    if not _dev_mode:
        return None
    for token in _tokens:
        return token
    return None


def reload_tokens() -> None:
    """重新加载 token（测试用）。"""
    _load_tokens()


# 启动时加载一次
_load_tokens()


def resolve_token(token: str) -> Optional[AuthUser]:
    return _tokens.get(token)


async def get_current_user(
    authorization: str | None = Header(default=None),
) -> AuthUser:
    """FastAPI 依赖：从 Authorization header 解析当前用户。

    失败一律返回 401，不泄露 token 是否存在。
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或缺少 Authorization: Bearer <token>",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    user = resolve_token(token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的登录凭证",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def get_optional_user(
    authorization: str | None = Header(default=None),
) -> Optional[AuthUser]:
    """可选认证：用于同时支持 Bearer 与短期签名下载 URL 的接口。

    无 Authorization 或 token 无效时返回 None，由接口决定是否用签名 URL
    作为能力凭证；不会像 get_current_user 一样直接 401。
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    return resolve_token(token)


def require_owner(resource_user_id: str | None, user: AuthUser,
                  what: str = "资源") -> None:
    """资源归属校验：资源不属于当前用户则 404（不暴露存在性）。"""
    if not resource_user_id or resource_user_id != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{what}不存在",
        )
