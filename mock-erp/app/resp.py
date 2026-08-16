"""统一响应包装 —— 与 MCP 工具层、前端约定的返回格式保持一致。

返回结构：
{"code":200,"message":"操作成功","data":{...},"timestamp":1797157338435}

MCP 工具层直接 json.dumps(result)，前端也按这个结构解析，所以格式不能改。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi.responses import JSONResponse


def ok(data: Any = None, message: str = "操作成功") -> dict:
    return {
        "code": 200,
        "message": message,
        "data": data,
        "timestamp": int(time.time() * 1000),
    }


def err(message: str, code: int = 500, data: Any = None) -> dict:
    return {
        "code": code,
        "message": message,
        "data": data,
        "timestamp": int(time.time() * 1000),
    }


def not_found(what: str, ident: Any) -> dict:
    return err(f"{what}不存在: {ident}", code=404)
