"""WebSocket の 1 回のメッセージの上限の回帰テスト。

3D ビューアの確定の答え（履歴と画像を含む）は大きく、Socket.IO（既定 1MB）と uvicorn（既定 16MiB）の
どちらかの上限が低いままだと接続ごと切れて、確定が届かない。
"""

from __future__ import annotations

import uvicorn

from src.ui import cli, config, socket


def test_both_limits_allow_large_messages(monkeypatch, tmp_path) -> None:
    started: dict = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: started.update(kwargs))
    monkeypatch.setattr(config, "load_module", lambda target: None)
    monkeypatch.setattr(config.config, "run", config.config.run)
    monkeypatch.setattr(config.config.code, "password_auth_callback", None)
    cli.main(["app.py", "--headless"])
    assert started["ws_max_size"] == socket.MAX_MESSAGE_BYTES >= 32 * 1024 * 1024
    assert socket.sio.eio.max_http_buffer_size == socket.MAX_MESSAGE_BYTES
