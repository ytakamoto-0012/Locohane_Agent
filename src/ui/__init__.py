"""チャット画面とのやり取り。アプリのコード（app.py・src/・evals/）はここから使う。

元は Chainlit 2.12.0 の必要な部分で、通信・保存の形式と Cookie は同じ（src/ui/DESIGN.md）。

使う側は `from src import ui as cl`（src の中では `from . import ui as cl`）で読み込み、`cl.Message` のように
属性で参照する。テストと evals/headless_ui.py がこのモジュールの属性を差し替えるため、
`from src.ui import Message` のように名前を直接取り込まない。

注意: import した時点でプロジェクト直下の .env を読む。app.py ではインスタンスの .env を読んだ後に import すること。
"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

import os

from dotenv import load_dotenv

# 設定・ログインの部品が環境変数を読む前に読む。既にある環境変数は上書きしない。
load_dotenv(os.path.join(os.getcwd(), ".env"))

# ruff: noqa: E402
from .callbacks import (
    action_callback,
    data_layer,
    on_app_shutdown,
    on_app_startup,
    on_chat_end,
    on_chat_resume,
    on_chat_start,
    on_connected,
    on_message,
    on_settings_update,
    on_stop,
    password_auth_callback,
    signin_revoked_check,
)
from .context import ContextNotFound, context, user_session
from .element import Action, CustomElement, File, Image
from .message import AskActionMessage, AskElementMessage, AskUserMessage, Message
from .settings_panel import ChatSettings, TextInput
from .step import Step
from .types import User

__all__ = [
    "Action",
    "AskActionMessage",
    "AskElementMessage",
    "AskUserMessage",
    "ChatSettings",
    "ContextNotFound",
    "CustomElement",
    "File",
    "Image",
    "Message",
    "Step",
    "TextInput",
    "User",
    "action_callback",
    "context",
    "data_layer",
    "on_app_shutdown",
    "on_app_startup",
    "on_chat_end",
    "on_chat_resume",
    "on_chat_start",
    "on_connected",
    "on_message",
    "on_settings_update",
    "on_stop",
    "password_auth_callback",
    "signin_revoked_check",
    "user_session",
]
