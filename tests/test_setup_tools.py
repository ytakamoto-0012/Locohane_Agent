"""初期セットアップ（setup.bat）とオフライン用の一式（make_offline_kit.bat）。通信と実際のインストールはしない。"""

from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import _setup_common as common  # noqa: E402
import _take_over as over  # noqa: E402
import configure_locohane as configure  # noqa: E402
import make_offline_kit as kit  # noqa: E402
import setup_locohane as setup  # noqa: E402


def _answers(monkeypatch, *lines: str) -> None:
    left = iter(lines)
    monkeypatch.setattr("builtins.input", lambda _="": next(left))


def test_every_top_level_name_is_packed_or_left_out_on_purpose():
    if not (ROOT / ".git").exists():
        pytest.skip("needs the git repository")
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    names = {line.strip('"').split("/", 1)[0] for line in tracked}
    assert names - set(kit.APP_ITEMS) - set(kit.NOT_PACKED) == set()


def test_pack_leaves_out_private_files(tmp_path, monkeypatch):
    app = tmp_path / "app"
    for name in kit.APP_ITEMS:
        path = app / name
        if (ROOT / name).is_dir():
            path.mkdir(parents=True)
            (path / "keep.py").write_text("", encoding="utf-8")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")
    private = (".env", "python_env.bat", ".mcp.json", "data/chat.db", ".locohane/settings.json", ".locohane/LOCOHANE.md", "skills/web-search/scripts/.env",
               "evals/cases/a.yaml", "evals/fixtures/b.md", "evals/history/c.md", "models/embedding/m.onnx", "src/__pycache__/x.pyc")  # fmt: skip
    for name in (*private, ".locohane/settings.json.example"):
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_text("secret", encoding="utf-8")
    monkeypatch.setattr(kit, "PROJECT_ROOT", app)
    kit.pack_app(tmp_path / "out")
    packed = {p.relative_to(tmp_path / "out").as_posix() for p in (tmp_path / "out").rglob("*") if p.is_file()}
    assert packed.isdisjoint(private)
    assert {"app.py", "src/keep.py", "evals/keep.py", ".locohane/settings.json.example"} <= packed


def test_pack_reports_missing_app_files(tmp_path, monkeypatch):
    monkeypatch.setattr(kit, "PROJECT_ROOT", tmp_path)
    with pytest.raises(common.SetupError, match="app.py"):
        kit.pack_app(tmp_path / "out")


def test_wheel_info_reads_license(tmp_path):
    path = tmp_path / "a.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("a-1.dist-info/METADATA", "Name: a\nVersion: 1\nLicense: long\n text\nClassifier: License :: OSI Approved :: MIT License\n\nbody")
    assert kit.wheel_info(path) == ("a", "1", "MIT License")


def test_manifest_finds_changed_and_missing_files(tmp_path):
    for name in ("offline/a", "offline/b", "other"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(name, encoding="utf-8")
    assert common.write_manifest(tmp_path) == 3
    assert common.broken_files(tmp_path) == []
    (tmp_path / "offline/a").write_text("changed", encoding="utf-8")
    (tmp_path / "offline/b").unlink()
    (tmp_path / "other").unlink()
    assert common.broken_files(tmp_path, "offline/") == ["offline/a", "offline/b"]


def test_python_env_bat_points_to_the_bundled_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "PYTHON_ENV_BAT", tmp_path / "python_env.bat")
    assert setup.python_env_dir() == ""
    setup.write_python_env_bat()
    assert setup.python_env_dir() == setup.OUR_PYTHON_DIR
    raw = (tmp_path / "python_env.bat").read_bytes()
    assert b"\r\n" in raw and b"\r\r\n" not in raw and b"PYTHONUTF8=1" in raw


def test_set_admin_asks_until_the_password_is_good(tmp_path, monkeypatch):
    from admin import env_files

    monkeypatch.setattr(sys, "stdin", open(__file__, encoding="utf-8"))  # 画面ではない入力
    _answers(monkeypatch, "boss", "short", "pass$word1", "different", "pass$word1", "pass$word1")
    path = tmp_path / ".env"
    configure.set_admin(path)
    values = env_files.read_values(path)
    assert env_files._parse_auth_users(values["ADMIN_USERS"]) == {"boss": "pass$word1"}
    assert values["AUTH_USERS"] == "[]"
    before = path.read_bytes()
    _answers(monkeypatch)  # 2 回目は何も聞かない
    configure.set_admin(path)
    assert path.read_bytes() == before


def test_ask_llm_lets_the_user_choose_from_the_server(monkeypatch):
    monkeypatch.setattr(configure, "server_models", lambda url, key: ["a", "b"])
    _answers(monkeypatch, "1", "http://pc:8080/v1/", "2")
    assert configure.ask_llm() == {"base_url": "http://pc:8080/v1", "api_key": "dummy-not-used", "model": "b", "provider": "llama_cpp"}


def test_ask_llm_goes_on_when_the_server_is_not_running(monkeypatch):
    monkeypatch.setattr(configure, "server_models", lambda url, key: None)
    _answers(monkeypatch, "3", "pc:1", "http://pc:1/v1", "secret", "n", "my-model")
    assert configure.ask_llm() == {"base_url": "http://pc:1/v1", "api_key": "secret", "model": "my-model"}


def test_configure_saves_where_the_dashboard_reads(tmp_path, monkeypatch):
    from src.config import load_config

    monkeypatch.setenv("INSTANCES_DIR", str(tmp_path / "instances"))
    monkeypatch.setenv("COMMON_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LLM_MAIN_URL", raising=False)
    monkeypatch.delenv("VECTOR_DB_LOCAL_EMBEDDING_MODEL", raising=False)
    monkeypatch.setattr(configure, "set_admin", lambda path: None)
    server = {"base_url": "http://pc:8080/v1", "api_key": "dummy-not-used", "model": "b", "provider": "llama_cpp"}
    monkeypatch.setattr(configure, "ask_llm", lambda: server)
    monkeypatch.setattr(configure, "yes", lambda question, default: default)
    configure.configure()
    saved = json.loads((tmp_path / "instances/default/config_overrides.json").read_text(encoding="utf-8"))
    assert json.loads(saved["llm"]["main_url"]) == [server]
    assert load_config(instance_name="default", register_memory_policy=False).main_endpoints[0].base_url == "http://pc:8080/v1"
    # もう一度実行しても、既定（変更しない）なら何も変わらない。
    monkeypatch.setattr(configure, "ask_llm", lambda: pytest.fail("asked again"))
    configure.configure()


def test_launchers_can_be_read_by_windows():
    for name in ("setup.bat", "make_offline_kit.bat"):
        raw = (ROOT / name).read_bytes()
        raw.decode("ascii")  # cmd は日本語の .bat を文字コード次第で読み違える
        assert raw.count(b"\n") == raw.count(b"\r\n")
    # Windows PowerShell 5.1 は BOM が無いと日本語を読み違える。
    assert (ROOT / "tools" / "get_python.ps1").read_bytes().startswith(b"\xef\xbb\xbf")


def test_models_are_chosen_one_by_one(monkeypatch):
    _answers(monkeypatch, "n", "")
    assert [m[0] for m in kit.choose_models()] == ["models/vision"]


INI = """# 説明
[llm]
# 接続先
main_url = [
    {"base_url": "http://a/v1", "api_key": "k", "model": "m"},
    ]
temperature = 1.0
timeout = 10

[admin]
port = 7999
ssl_certfile =
"""


def _folders(tmp_path: Path, record: bool = True) -> tuple[Path, Path]:
    """(新しい版, 前の版)。前の版は、配布時の設定を控えた後に利用者が変えたもの。"""
    new, old = tmp_path / "Locohane_Agent", tmp_path / "Locohane_Agent-old"
    for root, version in ((old, "0.18.0"), (new, "0.19.0")):
        (root / "public/settings").mkdir(parents=True)
        for name, text in (("app.py", ""), ("VERSION", version), ("config.ini", INI), ("public/settings/header.md", "Header"), ("public/settings/welcome.md", "Hi")):
            (root / name).write_text(text, encoding="utf-8")
    if record:
        over.keep_defaults(old)
    mine = INI.replace("http://a/v1", "http://mine/v1").replace('"k"', '"TOPSECRET"').replace("ssl_certfile =", "ssl_certfile = ./certs/a.crt")
    (old / "config.ini").write_text(mine + "\n[old]\ngone = 5\n", encoding="utf-8")
    (old / "public/settings/header.md").write_text("うちの会社\n", encoding="utf-8")
    for name in (".env", "models/embedding/m/model.onnx", "certs/a.crt", "skills/mine/SKILL.md"):
        (old / name).parent.mkdir(parents=True, exist_ok=True)
        (old / name).write_text("old", encoding="utf-8")
    # 新しい版では、既定値が変わり、項目が増え、説明も変わっている。改行は CRLF。
    text = INI.replace("timeout = 10", "timeout = 30\n# 新しい項目\nextra = 1").replace("# 接続先", "# 新しい説明")
    (new / "config.ini").write_bytes(text.replace("\n", "\r\n").encode())
    return new, old


def test_update_takes_over_only_what_the_user_changed(tmp_path, monkeypatch, capsys):
    new, old = _folders(tmp_path)
    before = {p: p.read_bytes() for p in old.rglob("*") if p.is_file()}
    _answers(monkeypatch, "", "", "")
    over.take_over(new)
    raw = (new / "config.ini").read_bytes()
    text = raw.decode().replace("\r\n", "\n")
    assert raw.count(b"\n") == raw.count(b"\r\n")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    assert "http://mine/v1" in parser["llm"]["main_url"] and "http://a/v1" not in text
    assert (parser["llm"]["timeout"], parser["llm"]["extra"], parser["admin"]["ssl_certfile"]) == ("30", "1", "./certs/a.crt")
    assert "# 新しい説明" in text and "gone" not in text
    assert (new / "public/settings/header.md").read_text(encoding="utf-8") == "うちの会社\n"
    assert (new / "public/settings/welcome.md").read_text(encoding="utf-8") == "Hi"
    assert (new / ".env").is_file() and (new / "models/embedding/m/model.onnx").is_file()
    shown = capsys.readouterr().out + (new / over.REPORT).read_text(encoding="utf-8")
    assert "TOPSECRET" not in shown
    assert all(name in shown for name in ("[old] gone", "certs", "skills/mine", "[admin] ssl_certfile = ./certs/a.crt"))
    assert {p: p.read_bytes() for p in old.rglob("*") if p.is_file()} == before
    _answers(monkeypatch)  # 2 回目は何も聞かない
    over.take_over(new)
    # 次の更新のために控えたのは、引き継ぐ前の配布時の設定。
    assert b"http://a/v1" in (new / "runtime/defaults/0.19.0/config.ini").read_bytes()


def test_update_without_a_record_lets_the_user_choose(tmp_path, monkeypatch):
    new, _ = _folders(tmp_path, record=False)
    # main_url はい、timeout（版の違い）いいえ、ssl_certfile いいえ、header.md はい
    _answers(monkeypatch, "1", "n", "1", "y", "n", "", "y")
    over.take_over(new)
    values = over._values(over._text(new / "config.ini"))
    assert "http://mine/v1" in values["llm", "main_url"] and values["llm", "timeout"] == "30" and values["admin", "ssl_certfile"] == ""
    assert (new / "public/settings/header.md").read_text(encoding="utf-8") == "うちの会社\n"
    assert not (new / ".env").exists()


def test_update_can_be_declined(tmp_path, monkeypatch):
    new, _ = _folders(tmp_path)
    (new / ".env").write_text("new", encoding="utf-8")
    before = (new / "config.ini").read_bytes()
    _answers(monkeypatch, "1", "n", "n")
    over.take_over(new)
    assert (new / "config.ini").read_bytes() == before
    assert (new / ".env").read_text(encoding="utf-8") == "new" and not (new / "models").exists()


def test_candidates_are_found_by_content_not_by_name(tmp_path):
    new, old = _folders(tmp_path)
    assert over.candidates(new) == [old]
    assert over.candidates(old) == []  # 新しい版からは引き継がない
    # もっと古い版が後から触られていても、直前の版が先頭（Enter で選ばれる）。
    oldest = tmp_path / "_前の 前"
    shutil.copytree(old, oldest)
    (oldest / "VERSION").write_text("0.9.0", encoding="utf-8")
    os.utime(oldest / "config.ini", (4e9, 4e9))
    assert over.candidates(new) == [old, oldest]


def test_every_value_of_the_real_config_ini_can_be_replaced():
    text = over._text(ROOT / "config.ini")
    values = over._values(text)
    assert over._values(over.set_values(text, values)) == values
    changed = {key: f"x{i}" for i, key in enumerate(values)}
    assert over._values(over.set_values(text, changed)) == changed


def test_long_values_show_where_they_differ():
    same = "[" + "a, " * 80
    shown = over.Change("[x] y", same + "OLD]", same + "NEW]", ("x", "y")).show()
    assert "OLD]" in shown and "NEW]" in shown and max(map(len, shown.splitlines())) < 150
    assert "k1" not in over.Change("[x] api_key", "k1", "", ("x", "api_key")).show()


def test_first_use_is_asked_only_once(tmp_path, monkeypatch):
    new, old = _folders(tmp_path)
    shutil.rmtree(old)
    _answers(monkeypatch, "")
    over.take_over(new)
    _answers(monkeypatch)
    over.take_over(new)
    assert not (new / ".env").exists()


def test_a_folder_somewhere_else_brings_its_conversations(tmp_path, monkeypatch, capsys):
    new, old = _folders(tmp_path)
    away = tmp_path / "別の 場所" / "Locohane_Agent_"
    shutil.copytree(old, away)
    shutil.rmtree(old)
    data = away.parent / over.DATA / "data/chat.db"
    data.parent.mkdir(parents=True)
    data.write_text("chat", encoding="utf-8")
    # 違う場所・新しいほう自身を入れると理由を見せて聞き直す。ドラッグすると引用符が付く。
    _answers(monkeypatch, str(tmp_path), str(new), f'"{away}"', "", "")
    over.take_over(new)
    assert (tmp_path / over.DATA / "data/chat.db").read_text(encoding="utf-8") == "chat"
    assert data.is_file() and (new / ".env").is_file()
    assert "app.py" in capsys.readouterr().out


def test_existing_conversations_are_never_overwritten(tmp_path, monkeypatch):
    new, _ = _folders(tmp_path)
    data = tmp_path / over.DATA / "chat.db"
    data.parent.mkdir()
    data.write_text("now", encoding="utf-8")
    _answers(monkeypatch, "", "", "")
    over.take_over(new)
    assert data.read_text(encoding="utf-8") == "now"
