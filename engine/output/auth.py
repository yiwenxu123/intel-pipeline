"""API 写操作鉴权。"""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException

from engine.config import settings


def verify_write_token(authorization: str | None = Header(default=None)) -> None:
    """POST 端点依赖：未配置 Token 时禁用写操作；配置后要求正确 Bearer Token。"""
    token = settings.api_token
    if not token:
        raise HTTPException(status_code=503, detail="写 API 未启用：未配置 INTEL_API_TOKEN")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="需要 Authorization: Bearer <token>")
    provided = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(provided, token):
        raise HTTPException(status_code=401, detail="Token 无效")
