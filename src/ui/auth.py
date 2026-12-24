"""ログイン（署名付きの Cookie）。

Cookie の名前・中身・署名は、以前使っていた Chainlit と同じ（更新してもログインしたままになる）。
"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import jwt
from fastapi import Depends, HTTPException, Request, Response

from .common import logger
from .config import config
from .data import get_data_layer
from .types import PersistedUser, User

_COOKIE_NAME = os.environ.get("LOCOHANE_AUTH_COOKIE_NAME", "access_token")
_SAMESITE: Any = os.environ.get("LOCOHANE_COOKIE_SAMESITE", "lax")
if _SAMESITE not in ("lax", "strict", "none"):
    raise ValueError("LOCOHANE_COOKIE_SAMESITE must be one of lax, strict or none")
_SECURE = _SAMESITE == "none"
# ブラウザの 1 つの Cookie の上限（約 4KB）を超えないよう、長いものはこの文字数ごとに分ける
_CHUNK_SIZE = 3000


def require_login() -> bool:
    return config.code.password_auth_callback is not None


def get_configuration() -> dict[str, Any]:
    login = require_login()
    return {"requireLogin": login, "passwordAuth": login, "headerAuth": False, "oauthProviders": []}


def _secret() -> str:
    secret = os.environ.get("LOCOHANE_AUTH_SECRET")
    if not secret:
        raise ValueError("LOCOHANE_AUTH_SECRET is not set")
    return secret


def create_jwt(user: User) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "identifier": user.identifier,
        "display_name": user.display_name,
        "metadata": user.metadata,
        "exp": now + timedelta(seconds=config.project.user_session_timeout),
        "iat": now,
    }
    return jwt.encode(claims, _secret(), algorithm="HS256")


def decode_jwt(token: str) -> User:
    claims = jwt.decode(token, _secret(), algorithms=["HS256"], options={"require": ["exp"]})
    return User(
        identifier=claims["identifier"],
        display_name=claims.get("display_name"),
        metadata=claims.get("metadata") or {},
    )


def get_token_from_cookies(cookies: dict[str, str]) -> str | None:
    if value := cookies.get(_COOKIE_NAME):
        return value
    chunks = []
    while (key := f"{_COOKIE_NAME}_{len(chunks)}") in cookies:
        chunks.append(cookies[key])
    return "".join(chunks) or None


def _auth_cookie_names(request: Request) -> set[str]:
    return {k for k in request.cookies if k == _COOKIE_NAME or k.startswith(f"{_COOKIE_NAME}_")}


def _delete_cookies(response: Response, names: set[str]) -> None:
    for name in names:
        response.delete_cookie(name, path="/", secure=_SECURE, httponly=True, samesite=_SAMESITE)


def set_auth_cookie(request: Request, response: Response, token: str) -> None:
    if len(token) > _CHUNK_SIZE:
        parts = [token[i : i + _CHUNK_SIZE] for i in range(0, len(token), _CHUNK_SIZE)]
        cookies = {f"{_COOKIE_NAME}_{i}": part for i, part in enumerate(parts)}
    else:
        cookies = {_COOKIE_NAME: token}
    for name, value in cookies.items():
        response.set_cookie(
            name,
            value,
            httponly=True,
            secure=_SECURE,
            samesite=_SAMESITE,
            max_age=config.project.user_session_timeout,
        )
    # 前の Cookie の方が長かったときの残り
    _delete_cookies(response, _auth_cookie_names(request) - cookies.keys())


def clear_auth_cookie(request: Request, response: Response) -> None:
    _delete_cookies(response, _auth_cookie_names(request))


def _token_from_request(request: Request) -> Optional[str]:
    if token := get_token_from_cookies(request.cookies):
        return token
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token.strip() or None if scheme.lower() == "bearer" else None


class SigninRevoked(HTTPException):
    """署名は正しいが、利用者が削除された・パスワードが変わったために使えなくなったログイン。"""

    def __init__(self) -> None:
        super().__init__(status_code=401, detail="Sign in again")


async def authenticate_user(token: Optional[str]) -> User | PersistedUser:
    try:
        user = decode_jwt(token or "")
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid authentication token") from exc
    if config.code.signin_revoked_check and config.code.signin_revoked_check(user.identifier, token):
        raise SigninRevoked()

    data_layer = get_data_layer()
    if data_layer is None:
        return user
    try:
        persisted = await data_layer.get_user(user.identifier) or await data_layer.create_user(user)
    except Exception:  # noqa: BLE001 - 利用者の表を読めなくても、署名が正しければ使える
        logger.exception("Unable to read the user from the data layer")
        return user
    if persisted is None:
        return user
    if user.display_name:
        persisted.display_name = user.display_name
    return persisted


async def get_current_user(token: Optional[str] = Depends(_token_from_request)) -> User | PersistedUser | None:
    """ログイン中の利用者。ログインを使わない設定なら None。使えないログインなら 401。"""
    if not require_login():
        return None
    return await authenticate_user(token)
