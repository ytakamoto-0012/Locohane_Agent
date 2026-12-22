"""画面の設定（.chainlit/config.toml のうち使う項目）と、アプリが登録した関数の置き場。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import util
from pathlib import Path
from typing import Any

APP_ROOT = Path(os.getcwd())
FILES_DIRECTORY = APP_ROOT / ".files"
PUBLIC_DIR = APP_ROOT / "public"
CONFIG_FILE = APP_ROOT / ".chainlit" / "config.toml"


@dataclass
class RunSettings:
    module_name: str | None = None
    host: str = "127.0.0.1"
    port: int = 8000
    https: bool = False
    headless: bool = False
    watch: bool = False
    # 終了処理の後にプロセスを確実に終わらせるか（起動コマンドだけが True にする。テストでは False のまま）
    exit_on_shutdown: bool = False


@dataclass
class UISettings:
    name: str = "Assistant"
    custom_css: str | None = None
    custom_build: str = "public/build"


@dataclass
class UploadSettings:
    enabled: bool = True
    accept: list[str] | dict[str, list[str]] | None = None
    max_files: int | None = None
    max_size_mb: int | None = None


@dataclass
class ProjectSettings:
    allow_origins: list[str] = field(default_factory=lambda: ["*"])
    # 切断したセッションを残しておく秒数
    session_timeout: int = 300
    # ログインの有効期間（秒）
    user_session_timeout: int = 1296000


@dataclass
class CodeSettings:
    """app.py のデコレータ（callbacks.py）が登録する関数。"""

    action_callbacks: dict[str, Callable] = field(default_factory=dict)
    on_app_startup: Callable | None = None
    on_app_shutdown: Callable | None = None
    on_connected: Callable | None = None
    on_chat_start: Callable | None = None
    on_chat_end: Callable | None = None
    on_chat_resume: Callable | None = None
    on_message: Callable | None = None
    on_stop: Callable | None = None
    on_settings_update: Callable | None = None
    password_auth_callback: Callable | None = None
    signin_revoked_check: Callable | None = None
    data_layer: Callable | None = None


def _pick(cls: type, values: dict[str, Any]) -> Any:
    """values のうち cls が持つ項目だけで作る（使わない項目は無視する）。"""
    return cls(**{k: v for k, v in values.items() if k in cls.__dataclass_fields__})


class Config:
    def __init__(self) -> None:
        self.run = RunSettings()
        self.code = CodeSettings()
        self.load()

    def load(self) -> None:
        raw = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8-sig")) if CONFIG_FILE.is_file() else {}
        self.ui: UISettings = _pick(UISettings, raw.get("UI", {}))
        self.project: ProjectSettings = _pick(ProjectSettings, raw.get("project", {}))
        self.upload: UploadSettings = _pick(UploadSettings, raw.get("features", {}).get("spontaneous_file_upload", {}))


FILES_DIRECTORY.mkdir(exist_ok=True)
config = Config()


def load_module(target: str, *, reload: bool = False) -> None:
    """アプリのスクリプト（app.py）を読み込む。

    sys.modules には "app" ではなくファイル名で登録される（src/ask_relay.py の説明を参照）。
    reload: アプリのモジュールを読み直す（--watch）。この UI の実装自身は、待ち受け中のサーバーを持つので残す。
    """
    target_dir = os.path.dirname(os.path.abspath(target))
    sys.path.insert(0, target_dir)
    try:
        if reload:
            packages = tuple(p for p in sys.path if "site-packages" in p)
            for name, module in list(sys.modules.items()):
                path = getattr(module, "__file__", None) or ""
                if name in ("__main__", "src", "src.ui", "src.ask_reconnect") or name.startswith("src.ui."):
                    continue
                if path.startswith(target_dir) and not path.startswith(packages):
                    sys.modules.pop(name, None)
        spec = util.spec_from_file_location(target, target)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load {target}")
        module = util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[target] = module
    finally:
        sys.path.remove(target_dir)
