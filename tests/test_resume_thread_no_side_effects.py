"""スレッド再開（サイドバーの会話をクリックして開く）・その後のセッション
切断が、updated_at を書き換えてしまわないことの回帰テスト。

背景（2026-08-19 ユーザー報告）: 生成中でなくても会話履歴をクリックすると
（＝別スレッドへ切り替えるたびに）一覧の並び順が入れ替わるという報告が
あった。list_threads_summary は updated_at DESC でソートするため、
「開く」という読み取り専用のはずの操作がどこかで書き込みを起こしている
ことになる。

resume_thread() 自体（→ app.on_chat_resume()）は書き込みを行わない
（test_resuming_a_thread_does_not_change_its_sort_position で確認）。
真犯人は disconnect だった: 別のスレッドを開くと直前のセッションが切断され、
以前の実装（Chainlit）はそのとき data_layer.update_thread() でセッションの値を
保存して updated_at を動かしていた。会話の状態は on_message がターンごとに
保存しているので、いまの src/ui/socket.py の disconnect() は何も保存しない。
"""

from src.ui import data as cl_data
from src.ui import socket as cl_socket
import pytest
from src.ui.context import Context, context_var
from src.ui.session import WebsocketSession

import app
from src import thread_store


@pytest.mark.asyncio
async def test_resuming_a_thread_does_not_change_its_sort_position(tmp_path, monkeypatch) -> None:
    conn = await thread_store.init_db(tmp_path / "chat_threads.sqlite")
    try:
        # 2スレッド作る。t1 が先(古い) / t2 が後(新しい) = 一覧では t2, t1 の順。
        await thread_store.save_thread(conn, "t1", owner="anonymous", name="first")
        await thread_store.save_thread(conn, "t2", owner="anonymous", name="second")
        items_before, _ = await thread_store.list_threads_summary(conn, "anonymous", limit=10)
        assert [i["id"] for i in items_before] == ["t2", "t1"]

        layer = thread_store.ChatThreadDataLayer(conn, tmp_path / "elements")
        monkeypatch.setattr(app, "_thread_data_layer", layer)
        monkeypatch.setattr(app, "_thread_store_conn", conn)
        monkeypatch.setattr(cl_data, "_data_layer", layer)
        monkeypatch.setattr(cl_data, "_data_layer_initialized", True)
        # グラフ構築（LLMクライアント等）はこのテストの関心事ではないため無効化する。
        async def _noop_rebuild_graph(thread_id, **kwargs):
            return None

        monkeypatch.setattr(app, "_rebuild_graph", _noop_rebuild_graph)
        monkeypatch.setattr(app, "_setup", _noop_setup)

        session = WebsocketSession(
            id="resume-test-session",
            socket_id="resume-test-sid",
            emit=_noop_emit,
            emit_call=_noop_emit,
            client_type="webapp",
            user_env={},
            user=None,
            token=None,
            chat_profile=None,
            thread_id="t1",  # 古い方(=一覧の下側)を開く
            environ={},
        )
        context_var.set(Context(session))

        thread = await cl_socket.resume_thread(session)
        assert thread is not None, "resume_thread が None を返した（前提が崩れている）"

        await app.on_chat_resume(thread)

        items_after, _ = await thread_store.list_threads_summary(conn, "anonymous", limit=10)
        assert [i["id"] for i in items_after] == ["t2", "t1"], (
            "t1 を開いただけで並び順が変わった（updated_at が書き換わっている）"
        )
    finally:
        await conn.close()


async def _resume_and_disconnect(conn, thread_id: str, socket_id: str) -> None:
    """resume_thread() → disconnect() を、実際のブラウザナビゲーション
    （goToThread のハードリロード）と同じ順序で実行するヘルパー。
    """
    session = WebsocketSession(
        id=f"resume-test-session-{socket_id}",
        socket_id=socket_id,
        emit=_noop_emit,
        emit_call=_noop_emit,
        client_type="webapp",
        user_env={},
        user=None,
        token=None,
        chat_profile=None,
        thread_id=thread_id,
        environ={},
    )
    context_var.set(Context(session))

    thread = await cl_socket.resume_thread(session)
    assert thread is not None
    # connection_successful()（src/ui/socket.py）が resume_thread() 成功後に
    # 行う処理そのもの（このテストは on_message 等のsocketイベント配線を
    # 経由せず直接呼んでいるため、ここで明示的に再現する）。
    session.has_first_interaction = True
    await app.on_chat_resume(thread)

    await cl_socket.disconnect(socket_id)


@pytest.mark.asyncio
async def test_disconnect_does_not_bump_thread_order(tmp_path, monkeypatch) -> None:
    """開いて離れるだけでは並び順が変わらないこと。"""
    conn = await thread_store.init_db(tmp_path / "chat_threads.sqlite")
    try:
        await thread_store.save_thread(conn, "t1", owner="anonymous", name="first")
        await thread_store.save_thread(conn, "t2", owner="anonymous", name="second")

        layer = thread_store.ChatThreadDataLayer(conn, tmp_path / "elements")
        monkeypatch.setattr(app, "_thread_data_layer", layer)
        monkeypatch.setattr(app, "_thread_store_conn", conn)
        monkeypatch.setattr(cl_data, "_data_layer", layer)
        monkeypatch.setattr(cl_data, "_data_layer_initialized", True)
        async def _noop_rebuild_graph(thread_id, **kwargs):
            return None

        monkeypatch.setattr(app, "_rebuild_graph", _noop_rebuild_graph)
        monkeypatch.setattr(app, "_setup", _noop_setup)

        await _resume_and_disconnect(conn, "t1", "disconnect-test-sid-2")

        items_after, _ = await thread_store.list_threads_summary(conn, "anonymous", limit=10)
        assert [i["id"] for i in items_after] == ["t2", "t1"]
    finally:
        await conn.close()


async def _noop_setup() -> None:
    return None


async def _noop_emit(*args, **kwargs):
    return None
