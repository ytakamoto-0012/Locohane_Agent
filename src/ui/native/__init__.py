"""画面とのやり取りの自前の実装。src/ui がここから公開する（直接 import しない）。

元は Chainlit の必要な部分。通信・保存の形式、Cookie は Chainlit と同じ（src/ui/DESIGN.md）。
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
    on_message,
    on_settings_update,
    on_stop,
    password_auth_callback,
)
from .context import context, user_session
from .element import Action, CustomElement, File, Image
from .message import AskActionMessage, AskElementMessage, AskUserMessage, Message
from .settings_panel import ChatSettings, TextInput
from .step import Step
from .types import User
