"""初期セットアップの後半: 管理者のパスワードと LLM の接続先を聞いて保存し、動くか確かめる。

setup_locohane.py が、用意した Python 環境で起動する。保存は設定ダッシュボードと同じ処理を使うので、後から画面で変えられる。
"""

from __future__ import annotations

import ast
import getpass
import importlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _setup_common import PROJECT_ROOT, SetupError, ask, main_guard, t, yes  # noqa: E402

sys.path.insert(0, str(PROJECT_ROOT))
ENV_FILE = PROJECT_ROOT / ".env"
CONFIG_INI = PROJECT_ROOT / "config.ini"
CHECKS = ("onnxruntime", "tokenizers", "cv2", "PIL", "cadquery", "win32com.client", "langgraph", "fastapi")


def ask_password(question: str) -> str:
    # 画面に出さずに聞く。入力が画面からでないとき（自動テスト）は普通に読む。
    return getpass.getpass(f"{question}: ") if sys.stdin.isatty() else ask(question)


def set_admin(path: Path) -> None:
    """管理画面にログインするユーザーを .env に書く。設定済みなら聞かない。"""
    from admin import env_files

    if not path.is_file():
        text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        path.write_text(text.replace('AUTH_USERS=[["alice", "password1"]]', "AUTH_USERS=[]"), encoding="utf-8")
    raw = env_files.read_values(path).get("ADMIN_USERS") or ""
    if raw and "change-me" not in raw:
        print(t("管理者のログインは設定済みです。", "The administrator login is already set."))
        return
    print(t("\n[1/3] 管理画面（設定ダッシュボード）にログインする、管理者の名前とパスワードを決めてください。", "\n[1/3] Choose the administrator name and password for the settings dashboard."))
    name = ask(t("管理者の名前", "Administrator name"), "admin")
    while True:
        password = ask_password(t("パスワード（画面には出ません）", "Password (not shown)"))
        if len(password) < 8:
            print(t("8 文字以上にしてください。", "Use at least 8 characters."))
        elif password != ask_password(t("もう一度", "Again")):
            print(t("2 回の入力が違います。", "The two entries do not match."))
        else:
            break
    env_files._set_value(path, "ADMIN_USERS", env_files._serialize_users({name: password}))


def server_models(base_url: str, api_key: str) -> list[str] | None:
    """推論サーバーが答えたモデル名。つながらなければ None。"""
    import httpx

    try:
        response = httpx.get(base_url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {api_key}"}, timeout=10, trust_env=False)
        response.raise_for_status()
        return [str(m["id"]) for m in response.json()["data"]]
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError) as e:
        print(t(f"  つながりませんでした: {e}", f"  Could not connect: {e}"))
        return None


def ask_llm() -> dict[str, str]:
    print(t("\n[2/3] AI（LLM）を動かしている推論サーバーを教えてください。別の PC でもかまいません。", "\n[2/3] Tell us about the server that runs the AI (LLM). It may be on another PC."))
    print(t("  1: llama.cpp（llama-server）\n  2: vLLM\n  3: そのほかの OpenAI 互換サーバー", "  1: llama.cpp (llama-server)\n  2: vLLM\n  3: another OpenAI-compatible server"))
    while (kind := ask(t("番号", "Number"), "1")) not in ("1", "2", "3"):
        pass
    while True:
        url = ask(t("接続先の URL", "Server URL"), "http://localhost:8000/v1" if kind == "2" else "http://localhost:8080/v1").rstrip("/")
        if not url.startswith(("http://", "https://")):
            print(t("http:// か https:// で始まる URL を入れてください。", "Enter a URL that starts with http:// or https://."))
            continue
        key = "dummy-not-used"
        if kind != "1":
            key = ask(t("API キー（無ければ Enter）", "API key (Enter if none)")) or key
        print(t("  接続を確かめています…", "  Checking the connection..."))
        models = server_models(url, key)
        if models is not None or not yes(t("URL を入れ直しますか？（n: サーバーを後で起動するので、このまま進む）", "Enter the URL again? (n: go on, the server will be started later)"), True):
            break
    if models:
        print(t("  つながりました。使えるモデル:", "  Connected. Available models:"))
        for i, name in enumerate(models, 1):
            print(f"    {i}: {name}")
        answer = ask(t("使うモデルの番号", "Number of the model to use"), "1")
        model = models[int(answer) - 1] if answer.isdecimal() and 1 <= int(answer) <= len(models) else answer
    else:
        model = ask(t("モデル名（llama-server の --alias、vLLM の --served-model-name の値）", "Model name (--alias of llama-server, --served-model-name of vLLM)"), "local-model")
    server = {"base_url": url, "api_key": key, "model": model}
    if kind != "3":
        server["provider"] = {"1": "llama_cpp", "2": "vllm"}[kind]
    return server


def changed_in_config_ini(section: str, key: str) -> str | None:
    """config.ini に書かれている値（配布時のままなら None）。前の版の config.ini から引き継いだ接続先を、もう一度聞かないため。"""
    from _take_over import _defaults, _same, _text, _values

    value = _values(_text(CONFIG_INI)).get((section, key))
    default = _values(_text(_defaults(PROJECT_ROOT) / "config.ini")).get((section, key))
    return value if value and default is not None and not _same(value, default) else None


def configure() -> None:
    from admin import instances, overrides
    from admin.ini_catalog import parse_file
    from src.config import load_config, resolve_instances_root

    set_admin(ENV_FILE)
    root = resolve_instances_root()
    name = instances.DEFAULT_INSTANCE_NAME
    path = instances.overrides_path(root, name)
    saved = overrides.read(path)
    updates: dict[tuple[str, str], str] = {}
    current = saved.get("llm", {}).get("main_url") or changed_in_config_ini("llm", "main_url")
    if not current or yes(t(f"\nLLM の接続先は設定済みです: {_server_names(current)}\n変更しますか？", f"\nThe LLM server is already set: {_server_names(current)}\nChange it?"), False):
        updates["llm", "main_url"] = json.dumps([ask_llm()], ensure_ascii=False)
    model = PROJECT_ROOT / "models" / "embedding" / "granite-embedding-97m-multilingual-r2" / "onnx" / "model.onnx"
    if model.is_file() and "enabled" not in saved.get("vector_db", {}):
        print(t("\n[3/3] ナレッジ（登録した文書を、意味で検索して答えに使う機能）", "\n[3/3] Knowledge (searches registered documents by meaning and uses them in answers)"))
        if yes(t("使いますか？（後から管理画面で変えられます）", "Use it? (You can change this later in the dashboard)"), True):
            updates["vector_db", "enabled"] = "true"
    if updates:
        overrides.save(
            path=path,
            updates=updates,
            resets=[],
            base_mtime=overrides.mtime_or_none(path),
            ini_catalog=parse_file(CONFIG_INI),
            config_ini_path=CONFIG_INI,
            backup_dir=instances.backups_dir(root, name),
            backup_keep=load_config(instance_name=name, register_memory_policy=False).admin_backup_keep,
            audit_log_path=root / "admin_changes.log",
            instance_name=name,
            actor="setup",
            remote_addr="",
            instances_root=root,
        )


def _server_names(raw: str) -> str:
    """接続先の表示（API キーは出さない）。"""
    try:
        return ", ".join(f"{s['base_url']} ({s.get('model', '')})" for s in ast.literal_eval(raw))
    except (ValueError, SyntaxError, KeyError, TypeError, AttributeError):
        return t("（表示できない形式）", "(cannot be shown)")


def check() -> bool:
    """部品と設定が読めるか確かめる。"""
    from src.config import load_config

    print(t("\n動作を確かめています…", "\nChecking that everything works..."))
    ok = True
    for name in CHECKS:
        try:
            importlib.import_module(name)
        except Exception as e:  # noqa: BLE001 - 何が動かないかを全部見せる
            ok = False
            print(f"  NG {name}: {e}")
    load_config()
    if ok:
        print("  OK")
    return ok


def main() -> int:
    from admin.overrides import OverridesError
    from src.config import load_config

    try:
        configure()
        ok = check()
        config = load_config()
    except (OverridesError, ValueError) as e:  # ValueError は設定の間違い（ナレッジを使う設定なのにモデルが無い等）
        hint = t(
            "引き継いだ設定が新しい版に合わないことがあります。記録は runtime\\take_over.txt、配布時の config.ini は runtime\\defaults にあります。",
            "A setting taken over may not fit the new version. See runtime\\take_over.txt; the original config.ini is in runtime\\defaults.",
        )
        raise SetupError(f"{e}\n{hint}" if (PROJECT_ROOT / "runtime" / "take_over.txt").is_file() else str(e)) from e
    print(t("\nセットアップが終わりました。" if ok else "\n設定は保存しましたが、動かない部品があります（上の NG）。", "\nSetup is complete." if ok else "\nThe settings were saved, but some parts do not work (NG above)."))
    print(
        t(
            f"  起動     : admin.bat をダブルクリック（推論サーバーを先に起動しておく）\n  管理画面 : http://{config.admin_host}:{config.admin_port}\n  チャット : http://127.0.0.1:8000",
            f"  Start    : double-click admin.bat (start the LLM server first)\n  Dashboard: http://{config.admin_host}:{config.admin_port}\n  Chat     : http://127.0.0.1:8000",
        )
    )
    if ok and sys.stdin.isatty() and yes(t("今すぐ起動しますか？", "Start now?"), True):
        os.startfile(PROJECT_ROOT / "admin.bat")  # noqa: S606 - 同じフォルダの起動用ファイル
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main_guard(main))
