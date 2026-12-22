"""チャット画面とのやり取りの窓口。アプリのコードは Chainlit を直接 import せず、必ずここを通す。

Chainlit は 2026-10-15 に開発が終了した（リポジトリがアーカイブされ、修正が出ない）。中身を自前の実装へ
入れ替えられるよう、使っている機能をこのパッケージに集めてある。設計と進め方は src/ui/DESIGN.md を参照。

- src/ui/__init__.py  : メッセージ・Step・質問・セッションなど、ツールや app.py が普通に使うもの
- src/ui/data.py      : 会話の保存（src/thread_store.py）が使う基底クラスと型
- src/ui/internals.py : 内部の関数・接続の一覧など、いまの実装の中身に踏み込むもの（置き換えると無くなる）

使う側は `from src import ui as cl`（src の中では `from . import ui as cl`）で読み込み、`cl.Message` のように
属性で参照する。テストと evals/headless_chainlit.py がこのモジュールの属性を差し替えるため、
`from src.ui import Message` のように名前を直接取り込まない。

注意: Chainlit は import した時点でプロジェクト直下の .env を読む。app.py ではインスタンスの .env を読んだ後に
このパッケージを import すること。
"""

from chainlit import (
    Action,
    AskActionMessage,
    AskElementMessage,
    AskUserMessage,
    ChatSettings,
    CustomElement,
    File,
    Image,
    Message,
    Step,
    User,
    action_callback,
    context,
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
    user_session,
)
from chainlit.context import ChainlitContextException
from chainlit.input_widget import TextInput

__all__ = [
    "Action",
    "AskActionMessage",
    "AskElementMessage",
    "AskUserMessage",
    "ChainlitContextException",
    "ChatSettings",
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
    "on_message",
    "on_settings_update",
    "on_stop",
    "password_auth_callback",
    "user_session",
]
