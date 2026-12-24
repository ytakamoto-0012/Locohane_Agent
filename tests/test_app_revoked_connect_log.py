"""削除・パスワード変更したユーザーのログインを、HTTP と WebSocket の両方で断ることのテスト。

開いたままのタブは断られても繋ぎ直し続ける。想定どおりの拒否が ERROR で並ぶと monitor-app-log が
issue として起票してしまうため、INFO の 1 行だけにする。
"""

from __future__ import annotations

import logging

import pytest
from fastapi import HTTPException
from socketio.exceptions import ConnectionRefusedError

from src.ui import User, auth, socket


@pytest.fixture
def signed_in(monkeypatch):
    """ログイン済みの Cookie と、「使えなくなった」に切り替えるスイッチ。"""
    revoked = {"value": False}
    monkeypatch.setenv("LOCOHANE_AUTH_SECRET", "k" * 48)
    monkeypatch.setattr(auth, "get_data_layer", lambda: None)
    monkeypatch.setattr(auth.config.code, "password_auth_callback", lambda *a: None)
    monkeypatch.setattr(auth.config.code, "signin_revoked_check", lambda identifier, token: revoked["value"])
    token = auth.create_jwt(User(identifier="user_a"))
    return token, revoked


@pytest.mark.asyncio
async def test_revoked_sign_in_is_refused_over_http(signed_in) -> None:
    token, revoked = signed_in
    assert (await auth.authenticate_user(token)).identifier == "user_a"
    revoked["value"] = True
    with pytest.raises(HTTPException) as error:
        await auth.authenticate_user(token)
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_revoked_sign_in_is_refused_with_one_info_line(signed_in, caplog) -> None:
    token, revoked = signed_in
    environ = {"HTTP_COOKIE": f"access_token={token}"}
    assert (await socket._authenticate(environ, None))[0].identifier == "user_a"
    revoked["value"] = True
    with caplog.at_level(logging.INFO, logger="locohane.ui"), pytest.raises(ConnectionRefusedError):
        await socket._authenticate(environ, None)
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "no longer valid" in caplog.text


@pytest.mark.asyncio
async def test_other_authentication_failures_stay_errors(signed_in, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="locohane.ui"), pytest.raises(ConnectionRefusedError):
        await socket._authenticate({"HTTP_COOKIE": "access_token=broken"}, None)
    assert {r.levelno for r in caplog.records} == {logging.ERROR}
