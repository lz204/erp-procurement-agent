"""短期签名下载 URL（P0 回归修复）

下载接口要求登录身份，但工具返回的普通 URL 在浏览器中直接点击不会携带
Authorization 头，导致 401。这里生成带过期时间 + HMAC 签名的下载 URL：

    /api/download/<filename>?exp=<unix秒>&uid=<user_id>&sig=<hmac>

- 签名绑定 user_id + filename + 过期时间；
- 默认 300 秒有效（DOWNLOAD_URL_TTL_SECONDS 可调，上限 3600）；
- 客户端无需 Bearer token，但 URL 一旦被篡改或过期立即失效；
- 仍保留 Bearer 认证路径供 API 客户端使用。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path
from urllib.parse import quote

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SECRET_FILE = _PROJECT_ROOT / ".download_secret"
_PROCESS_SECRET: str | None = None

DEFAULT_TTL_SECONDS = 300
MAX_TTL_SECONDS = 3600


def _get_secret() -> str:
    """获取签名密钥：环境变量优先，否则读写仅本机可见的 .download_secret。"""
    global _PROCESS_SECRET
    env_secret = os.getenv("DOWNLOAD_URL_SECRET", "").strip()
    if env_secret:
        return env_secret
    if _PROCESS_SECRET:
        return _PROCESS_SECRET
    if _SECRET_FILE.exists():
        try:
            stored = _SECRET_FILE.read_text(encoding="utf-8").strip()
            if stored:
                _PROCESS_SECRET = stored
                return stored
        except OSError:
            pass
    generated = secrets.token_urlsafe(32)
    try:
        _SECRET_FILE.write_text(generated, encoding="utf-8")
        try:
            os.chmod(_SECRET_FILE, 0o600)
        except OSError:
            pass
    except OSError:
        pass
    _PROCESS_SECRET = generated
    return generated


def _ttl_seconds(ttl: int | None = None) -> int:
    if ttl is None:
        try:
            ttl = int(os.getenv(
                "DOWNLOAD_URL_TTL_SECONDS", str(DEFAULT_TTL_SECONDS)))
        except ValueError:
            ttl = DEFAULT_TTL_SECONDS
    return max(1, min(int(ttl), MAX_TTL_SECONDS))


def _sign(user_id: str, filename: str, expires: int) -> str:
    message = f"download:v1\n{user_id}\n{filename}\n{expires}".encode("utf-8")
    return hmac.new(
        _get_secret().encode("utf-8"), message, hashlib.sha256
    ).hexdigest()


def build_download_url(
    user_id: str,
    filename: str,
    *,
    base_url: str | None = None,
    ttl: int | None = None,
    now: int | None = None,
) -> str:
    """为当前用户的文件生成短期签名下载 URL。"""
    if not user_id or not filename:
        raise ValueError("user_id and filename are required")
    expires = int(now if now is not None else time.time()) + _ttl_seconds(ttl)
    signature = _sign(user_id, filename, expires)
    base = (
        base_url
        or os.getenv("PUBLIC_BASE_URL", "http://localhost:8000")
    ).rstrip("/")
    return (
        f"{base}/api/download/{quote(filename, safe='')}"
        f"?exp={expires}&uid={quote(user_id, safe='')}&sig={signature}"
    )


def verify_download_token(
    filename: str,
    *,
    uid: str | None,
    expires: str | int | None,
    signature: str | None,
    now: int | None = None,
) -> str | None:
    """校验签名 URL，返回签名中的 user_id；无效/过期返回 None。"""
    if not filename or not uid or not signature or expires is None:
        return None
    try:
        exp = int(expires)
    except (TypeError, ValueError):
        return None
    current = int(now if now is not None else time.time())
    if exp < current:
        return None
    expected = _sign(uid, filename, exp)
    if not hmac.compare_digest(str(signature), expected):
        return None
    return uid
