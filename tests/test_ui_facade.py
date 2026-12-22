"""Chainlit への依存を src/ui に閉じ込めておくためのテスト（src/ui/DESIGN.md）。"""

import ast
import importlib
from pathlib import Path

import pytest

from src import ui
from src.ui import data, internals

_ROOT = Path(__file__).resolve().parent.parent
_UI_DIR = _ROOT / "src" / "ui"


def _app_files() -> list[Path]:
    files = [_ROOT / "app.py", *(_ROOT / "evals").glob("*.py")]
    for folder in ("src", "admin", "mcp_server"):
        files += (_ROOT / folder).rglob("*.py")
    return [f for f in files if _UI_DIR not in f.parents]


def _imported_modules(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.lineno, node.module or ""


def test_only_src_ui_imports_chainlit():
    found = [
        f"{path.relative_to(_ROOT).as_posix()}:{line}"
        for path in _app_files()
        for line, module in _imported_modules(path)
        if module.split(".")[0] == "chainlit"
    ]
    assert found == [], "chainlit を直接 import せず src/ui を通す"


@pytest.mark.parametrize("module", [ui, data], ids=["ui", "data"])
def test_public_names_resolve(module):
    for name in module.__all__:
        assert getattr(module, name) is not None


def test_internal_names_resolve():
    for name in internals._SOURCES:
        assert getattr(internals, name) is not None
    with pytest.raises(AttributeError):
        internals.no_such_name


def test_internals_follow_patches_of_the_original_module(monkeypatch):
    """app.py のパッチで元のモジュールの関数を差し替えた後は、差し替え後のものが得られる。"""
    # chainlit/__init__.py が chainlit.context を別のオブジェクトで上書きしているため import_module で取る
    context_module = importlib.import_module(internals.context_module.__name__)

    def replaced(session):
        return None

    monkeypatch.setattr(context_module, "init_ws_context", replaced)
    from src.ui.internals import init_ws_context

    assert init_ws_context is replaced
