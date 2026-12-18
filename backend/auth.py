from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Optional

import bcrypt
from fastapi import HTTPException, Request, Response

from .config import AppConfig, BCRYPT_MAX_BYTES, UserConfig, is_valid_bcrypt_hash

COOKIE_NAME = "colab_studio_session"


def verify_password(plain: str, hashed: str) -> bool:
    if not isinstance(plain, str) or not plain:
        return False
    raw = plain.encode("utf-8")
    if len(raw) > BCRYPT_MAX_BYTES:
        return False
    if not is_valid_bcrypt_hash(hashed):
        return False
    try:
        return bcrypt.checkpw(raw, hashed.encode("ascii"))
    except Exception:
        return False


def create_session_token(username: str, secret: str, max_age_days: int) -> str:
    payload = {
        "sub": username,
        "exp": int(time.time()) + max_age_days * 86400,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    sig = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_token(token: str, secret: str) -> Optional[str]:
    if not token or "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    expected = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub:
        return None
    if int(payload.get("exp", 0)) <= int(time.time()):
        return None
    return sub


def set_session_cookie(request: Request, response: Response, cfg: AppConfig, username: str) -> None:
    token = create_session_token(username, cfg.server.session_secret, cfg.auth.cookie_max_age_days)
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=cfg.auth.cookie_max_age_days * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=COOKIE_NAME, path="/")


def get_current_user(request: Request, cfg: AppConfig) -> Optional[UserConfig]:
    token = request.cookies.get(COOKIE_NAME, "")
    username = verify_session_token(token, cfg.server.session_secret)
    if not username:
        return None
    return cfg.auth.get_user(username)


def is_authenticated(request: Request, cfg: AppConfig) -> bool:
    return get_current_user(request, cfg) is not None


def require_auth(request: Request) -> UserConfig:
    cfg: AppConfig = request.app.state.config
    user = get_current_user(request, cfg)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return user


def require_admin(request: Request) -> UserConfig:
    user = require_auth(request)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可执行此操作")
    return user
