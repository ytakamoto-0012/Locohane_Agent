"""動画・音声をモデルへそのまま渡す仕組み（src/media.py・analyze_media・ChatLlamaCpp）のテスト。

ローカルに小さな OpenAI 互換サーバーを立て、実際に送られたリクエストの中身で確かめる。
"""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src import media
from src.context_compaction import message_content_to_text
from src.images import image_followup_message, is_image_followup_message
from src.llm.chat_model import ChatLlamaCpp
from src.tools import _state
from src.tools.registry import analyze_media, get_all_tools


@pytest.fixture(autouse=True)
def _clean_media_state():
    for store in (media._modalities, media._accepted, media._rejected):
        store.clear()
    yield
    for store in (media._modalities, media._accepted, media._rejected):
        store.clear()


@pytest.fixture
def server():
    """modalities（None なら申告しない）と refuse（要素の種類 → 状態コード）で動作を変えられるサーバー。"""
    state = SimpleNamespace(modalities=None, refuse={}, requests=[], model_gets=0)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            state.model_gets += 1
            entry = {"id": "m"}
            if state.modalities is not None:
                entry["architecture"] = {"input_modalities": state.modalities}
            self._send(200, json.dumps({"data": [entry]}).encode())

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.requests.append(body)
            types = {p["type"] for m in body["messages"] if isinstance(m["content"], list) for p in m["content"]}
            for kind, status in state.refuse.items():
                if kind in types:
                    self._send(status, json.dumps({"error": {"message": f"{kind} is not supported"}}).encode())
                    return
            chunk = {"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "m"}
            chunk["choices"] = [{"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]
            self._send(200, f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{httpd.server_port}/v1"
    yield state
    httpd.shutdown()
    httpd.server_close()


def _model(server) -> ChatLlamaCpp:
    return ChatLlamaCpp(model="m", api_key="k", base_url=server.url, streaming=True, max_retries=0)


def _history(*paths) -> list:
    messages = [HumanMessage(content="見て")]
    for i, path in enumerate(paths):
        call_id = f"c{i}"
        messages.append(AIMessage(content="", tool_calls=[{"name": "analyze_media", "args": {}, "id": call_id}]))
        messages.append(ToolMessage(content="Loaded", tool_call_id=call_id))
        messages.append(image_followup_message({"media": media.media_block(path), "ref": f"@{i + 1} {path}"}))
    return messages


def _parts(body: dict) -> list[dict]:
    return [p for m in body["messages"] if isinstance(m["content"], list) for p in m["content"]]


@pytest.fixture
def files(tmp_path):
    video, audio = tmp_path / "a.MP4", tmp_path / "b.mp3"
    video.write_bytes(b"video-bytes")
    audio.write_bytes(b"audio-bytes")
    return video, audio


@pytest.mark.asyncio
async def test_video_and_audio_are_sent_as_is(server, files) -> None:
    server.modalities = ["text", "image", "video", "audio"]
    history = _history(*files)

    assert (await _model(server).ainvoke(history)).content == "ok"

    video, audio = _parts(server.requests[0])
    assert video == {
        "type": "video_url",
        "video_url": {"url": "data:video/mp4;base64," + base64.b64encode(b"video-bytes").decode()},
    }
    assert audio == {"type": "input_audio", "input_audio": {"data": base64.b64encode(b"audio-bytes").decode(), "format": "mp3"}}
    # 履歴（チェックポイントへ保存される側）には中身が入らない
    assert "base64" not in str(history)


@pytest.mark.asyncio
async def test_undeclared_modality_is_not_sent(server, files) -> None:
    server.modalities = ["text", "image"]
    model = _model(server)

    await model.ainvoke(_history(files[0]))
    await model.ainvoke(_history(files[0]))

    for request in server.requests:
        (part,) = _parts(request)
        assert part["type"] == "text"
        assert "accepts only these inputs: image, text" in part["text"]
    assert len(server.requests) == 2
    assert server.model_gets == 1


@pytest.mark.parametrize("status", [400, 500])
@pytest.mark.asyncio
async def test_refused_file_is_replaced_and_later_turns_keep_working(server, files, status) -> None:
    server.refuse = {"video_url": status}
    model = _model(server)

    assert (await model.ainvoke(_history(files[0]))).content == "ok"
    assert [_parts(r)[0]["type"] for r in server.requests] == ["video_url", "text"]
    assert "video_url is not supported" in _parts(server.requests[1])[0]["text"]

    # 次の発言では最初から送らない
    await model.ainvoke(_history(files[0]))
    assert len(server.requests) == 3
    assert _parts(server.requests[2])[0]["type"] == "text"


@pytest.mark.asyncio
async def test_only_the_new_file_is_dropped(server, files) -> None:
    video, audio = files
    model = _model(server)
    await model.ainvoke(_history(audio))
    server.refuse = {"video_url": 500}

    await model.ainvoke(_history(audio, video))

    assert [p["type"] for p in _parts(server.requests[-1])] == ["input_audio", "text"]


@pytest.mark.asyncio
async def test_errors_unrelated_to_media_are_raised(server, files) -> None:
    import openai

    server.refuse = {"video_url": 401}
    with pytest.raises(openai.AuthenticationError):
        await _model(server).ainvoke(_history(files[0]))
    assert len(server.requests) == 1


@pytest.mark.asyncio
async def test_deleted_file_becomes_text(server, files) -> None:
    history = _history(files[0])
    files[0].unlink()

    await _model(server).ainvoke(history)

    assert "no longer exists" in _parts(server.requests[0])[0]["text"]


def test_followup_is_treated_like_an_image(files) -> None:
    message = _history(files[1])[-1]
    assert is_image_followup_message(message)
    assert message_content_to_text(message) == f"[audio: @1 {files[1]}]"


def test_router_entry_that_is_not_loaded_is_unknown() -> None:
    entry = {"id": "m", "status": {"value": "unloaded"}, "architecture": {"input_modalities": ["text"]}}
    assert media._parse_input_modalities({"data": [entry]}, "m") is None


@pytest.fixture
def tool_env(tmp_path, monkeypatch):
    monkeypatch.setattr(_state, "current_skills_roots", lambda: [tmp_path])
    monkeypatch.setattr(_state, "_LLM_CONFIG", SimpleNamespace(media_max_file_mb=1))
    seen: set[str] = set()

    def record(_key, signature):
        duplicate = signature in seen
        seen.add(signature)
        return duplicate

    import sys

    module = sys.modules["src.tools.analyze_media"]
    monkeypatch.setattr(module, "_record_and_check_duplicate", record)
    monkeypatch.setattr(sys.modules["src.tools.analyze_image"], "_foreign_tmp_dir_error", lambda path: None)
    monkeypatch.setattr(sys.modules["src.tools.analyze_image"].skill_drafts, "access_error", lambda *a: None)


def _call(path) -> ToolMessage:
    return analyze_media.invoke({"name": "analyze_media", "args": {"path": str(path)}, "id": "1", "type": "tool_call"})


def test_tool_returns_reference(tool_env, files) -> None:
    result = _call(files[0])
    assert result.content.startswith("Loaded the video")
    assert result.artifact["media"] == {"type": media.MEDIA_BLOCK_TYPE, "kind": "video", "path": str(files[0].resolve())}


def test_tool_refuses_wrong_type_and_large_file(tool_env, tmp_path) -> None:
    text = tmp_path / "a.txt"
    text.write_text("x")
    big = tmp_path / "big.wav"
    big.write_bytes(b"0" * (1024 * 1024 + 1))
    assert "unsupported video/audio format" in _call(text).content
    assert "too large" in _call(big).content
    assert _call(big).artifact is None


def test_tool_can_retry_a_refused_file(tool_env, files) -> None:
    path = files[0].resolve()
    assert _call(path).artifact
    assert "already been loaded" in _call(path).content
    media.reject_unaccepted(("u", "m"), [media.media_block(path)], "ffmpeg missing")
    assert _call(path).artifact
    assert not media.was_rejected(path)


def test_tool_is_registered() -> None:
    assert "analyze_media" in {t.name for t in get_all_tools()}
