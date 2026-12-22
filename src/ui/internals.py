"""UI の実装（自前・Chainlit）の内部に踏み込む参照の一覧。

挙動を直すパッチ・接続中のセッションの一覧・HTTP ルートの追加など、公開 API では足りないものだけを置く。
自前の実装へ置き換えるときは、ここの名前を 1 つずつ無くしていく（src/ui/DESIGN.md）。新しい名前はなるべく増やさない。

値はモジュールに持たず、参照されるたびに元のモジュールから取り出す（__getattr__）。app.py のパッチやテストが
元のモジュールの属性を差し替えた後でも、`from src.ui.internals import 名前` で差し替え後のものが得られる。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .backend import NATIVE

# 自前の実装で、Chainlit とモジュールの分け方・名前が違うもの。無いものは「chainlit.X」→「src.ui.native.X」。
_NATIVE_MODULES = {"chainlit.logger": "common", "chainlit.utils": "common"}

# 公開する名前 -> (元のモジュール, 属性名)。属性名が None ならモジュールそのもの（中の関数を差し替えるパッチ用）。
_SOURCES: dict[str, tuple[str, str | None]] = {
    # パッチで中の関数を差し替えるモジュール
    "context_module": ("chainlit.context", None),
    "data_module": ("chainlit.data", None),
    "auth_module": ("chainlit.auth", None),
    "emitter_module": ("chainlit.emitter", None),
    "socket_module": ("chainlit.socket", None),
    # HTTP サーバーと認証
    "asgi_app": ("chainlit.server", "app"),
    "get_current_user": ("chainlit.auth", "get_current_user"),
    # Socket.IO の接続
    "sio": ("chainlit.socket", "sio"),
    "connect": ("chainlit.socket", "connect"),
    "connection_successful": ("chainlit.socket", "connection_successful"),
    "disconnect": ("chainlit.socket", "disconnect"),
    # セッションと文脈
    "WebsocketSession": ("chainlit.session", "WebsocketSession"),
    "ws_sessions_id": ("chainlit.session", "ws_sessions_id"),
    "ws_sessions_sid": ("chainlit.session", "ws_sessions_sid"),
    "init_ws_context": ("chainlit.context", "init_ws_context"),
    "ChainlitContext": ("chainlit.context", "ChainlitContext"),
    "context_var": ("chainlit.context", "context_var"),
    # その他
    "logger": ("chainlit.logger", "logger"),
    "ChainlitEmitter": ("chainlit.emitter", "ChainlitEmitter"),
    "FILES_DIRECTORY": ("chainlit.config", "FILES_DIRECTORY"),
    "get_data_layer": ("chainlit.data", "get_data_layer"),
    "utc_now": ("chainlit.utils", "utc_now"),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute = _SOURCES[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    if NATIVE:
        name_in_native = _NATIVE_MODULES.get(module_name) or module_name.removeprefix("chainlit.")
        module_name = f"{__package__}.native.{name_in_native}"
    module = import_module(module_name)
    return module if attribute is None else getattr(module, attribute)
