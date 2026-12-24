"""動画・音声ファイルを、対応するモデルへそのまま渡すための仕組み。

会話履歴（チェックポイント）にはファイルの参照だけを持つ content 要素
`{"type": "locohane_media", "kind": "video" | "audio", "path": "<絶対パス>"}` を置き、
ChatLlamaCpp._get_request_payload が送信の直前に OpenAI 互換の形式へ展開する
（動画 = video_url の data URL、音声 = input_audio の base64）。画像と違って1件が数十 MB に
なるため、中身を履歴へ入れるとチェックポイントのDBへステップごとに書かれてしまう。

モデルが受け取れないとき（ChatLlamaCpp._astream_with_media が使う）:
- 推論サーバーの `/v1/models` が入力の種類（architecture.input_modalities）を返し、そこに無い種類は送らない。
  未対応の要素を黙って捨てて 200 を返すサーバーがあり、送ってしまうとモデルが見ていない動画について答えるため。
- 返さないサーバー（vLLM 等）には送ってみて、拒否されたらその動画・音声だけを理由の文に置き換えて送り直す。
  置き換えないと、履歴に残った要素のせいでそのスレッドの以降の発言がすべて失敗する。
"""

from __future__ import annotations

import base64
import logging
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx
from langchain_core.messages import BaseMessage

from .http_tls import shared_ssl_context

logger = logging.getLogger(__name__)

MEDIA_BLOCK_TYPE = "locohane_media"

_VIDEO_MIME_BY_EXT = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".wmv": "video/x-ms-wmv",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
}
_AUDIO_EXTS = frozenset({".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wma"})

SUPPORTED_EXTENSIONS_TEXT = "/".join(ext[1:] for ext in [*_VIDEO_MIME_BY_EXT, *sorted(_AUDIO_EXTS)])

# 動画・音声を含むリクエストがこの状態コードで失敗したら、動画・音声が原因とみなして置き換える。
# llama-server は未対応・読み込み失敗を 500 で返す。認証（401/403）・混雑（429/503）は対象外。
REJECTED_STATUS_CODES = frozenset({400, 404, 413, 415, 422, 500, 501})

_MODALITIES_TTL_SECONDS = 300.0
_ERROR_TEXT_MAX_CHARS = 300

_Endpoint = tuple[str, str]  # (base_url, model)
_FileKey = tuple[str, int, int]  # (パス, 更新時刻, サイズ)

# (取得時刻, 入力の種類。サーバーが返さなければ None)
_modalities: dict[_Endpoint, tuple[float, frozenset[str] | None]] = {}
# 接続先が受け取ったファイル・拒否したファイル（値は拒否の理由）。プロセスの中だけで覚える。
_accepted: set[tuple[_Endpoint, _FileKey]] = set()
_rejected: dict[tuple[_Endpoint, _FileKey], str] = {}


def media_kind(path: str | Path) -> str | None:
    """拡張子から "video" / "audio" を返す（どちらでもなければ None）。"""
    ext = Path(path).suffix.lower()
    if ext in _VIDEO_MIME_BY_EXT:
        return "video"
    return "audio" if ext in _AUDIO_EXTS else None


def media_block(path: Path) -> dict[str, str]:
    """会話履歴に置く、ファイルの参照だけの content 要素。"""
    return {"type": MEDIA_BLOCK_TYPE, "kind": media_kind(path) or "video", "path": str(path)}


def is_media_block(block: object) -> bool:
    return isinstance(block, dict) and block.get("type") == MEDIA_BLOCK_TYPE


def find_media_blocks(messages: Iterable[BaseMessage]) -> list[dict]:
    """メッセージ列にある動画・音声の参照を、出てくる順に返す。"""
    return [b for m in messages if isinstance(m.content, list) for b in m.content if is_media_block(b)]


def _file_key(path: str) -> _FileKey | None:
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return path, stat.st_mtime_ns, stat.st_size


def was_rejected(path: str | Path) -> bool:
    """いずれかの接続先がこのファイル（今の中身）を拒否したか。"""
    key = _file_key(str(path))
    return any(file_key == key for _, file_key in _rejected)


def forget_rejection(path: str | Path) -> None:
    """拒否の記録を消し、次のリクエストでもう一度送る。"""
    for key in [k for k in _rejected if k[1][0] == str(path)]:
        del _rejected[key]


def mark_accepted(endpoint: _Endpoint, blocks: Iterable[dict]) -> None:
    """応答が返り始めたリクエストに入っていたファイルを、受け取られたものとして覚える。"""
    for block in blocks:
        key = _file_key(block["path"])
        if key is not None and (endpoint, key) not in _rejected:
            _accepted.add((endpoint, key))


def reject_unaccepted(endpoint: _Endpoint, blocks: Iterable[dict], reason: str) -> bool:
    """まだ受け取られたことのないファイルを拒否されたものとして覚える。

    Returns:
        新しく拒否にしたものがあれば True（置き換えて送り直す意味がある）。
    """
    added = False
    for block in blocks:
        key = _file_key(block["path"])
        if key is None or (endpoint, key) in _accepted or (endpoint, key) in _rejected:
            continue
        _rejected[(endpoint, key)] = reason[:_ERROR_TEXT_MAX_CHARS]
        added = True
    return added


def _parse_input_modalities(data: Any, model: str) -> frozenset[str] | None:
    """/v1/models の応答から、model の入力の種類を読む（分からなければ None）。"""
    entries = [e for e in (data.get("data") if isinstance(data, dict) else None) or [] if isinstance(e, dict)]
    entry = next((e for e in entries if model == e.get("id") or model in (e.get("aliases") or [])), None)
    if entry is None and len(entries) == 1:
        entry = entries[0]
    if entry is None:
        return None
    # llama-server のルーターは、読み込んでいないモデルの video を申告しない。
    status = entry.get("status")
    if isinstance(status, dict) and status.get("value") not in (None, "loaded"):
        return None
    architecture = entry.get("architecture")
    modalities = architecture.get("input_modalities") if isinstance(architecture, dict) else None
    return frozenset(str(m) for m in modalities) if isinstance(modalities, list) and modalities else None


async def refresh_input_modalities(endpoint: _Endpoint, api_key: str | None) -> None:
    """接続先が申告する入力の種類を取り直す（TTL の間は使い回す）。取れなくても例外にしない。"""
    cached = _modalities.get(endpoint)
    if cached is not None and time.monotonic() - cached[0] < _MODALITIES_TTL_SECONDS:
        return
    base_url, model = endpoint
    modalities = None
    try:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=5.0) as client:
            response = await client.get(f"{base_url.rstrip('/')}/models", headers=headers)
            response.raise_for_status()
            modalities = _parse_input_modalities(response.json(), model)
    except Exception as exc:  # noqa: BLE001 - 分からないときは送ってみる
        logger.info("Could not read the input modalities of %s: %s", base_url, exc)
    _modalities[endpoint] = (time.monotonic(), modalities)


def _to_request_block(block: dict, endpoint: _Endpoint) -> dict:
    """参照を送信用の content 要素にする。送れなければ理由を書いた text 要素にする。"""
    kind, path = block["kind"], block["path"]

    def unavailable(reason: str) -> dict:
        text = (
            f"[This {kind} file was not delivered to you: {path}. Reason: {reason} "
            "You have not seen or heard its content. Tell the user this reason; do not guess the content.]"
        )
        return {"type": "text", "text": text}

    modalities = _modalities.get(endpoint, (0.0, None))[1]
    if modalities is not None and kind not in modalities:
        return unavailable(f"the connected model server accepts only these inputs: {', '.join(sorted(modalities))}.")
    key = _file_key(path)
    if key is None:
        return unavailable("the file no longer exists.")
    if (reason := _rejected.get((endpoint, key))) is not None:
        return unavailable(f"the model server refused it: {reason}")
    try:
        data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    except OSError as exc:
        return unavailable(f"the file could not be read: {exc}")
    ext = Path(path).suffix.lower()
    if kind == "video":
        return {"type": "video_url", "video_url": {"url": f"data:{_VIDEO_MIME_BY_EXT[ext]};base64,{data}"}}
    return {"type": "input_audio", "input_audio": {"data": data, "format": ext[1:]}}


def expand_media_blocks(payload_messages: Any, endpoint: _Endpoint) -> None:
    """リクエストの messages にある参照を送信用の要素へ置き換える。

    content のリストは作り直す（要素の dict は会話履歴と共有しているため書き換えない）。
    """
    if not isinstance(payload_messages, list):
        return
    for message in payload_messages:
        content = message.get("content")
        if isinstance(content, list) and any(is_media_block(b) for b in content):
            message["content"] = [_to_request_block(b, endpoint) if is_media_block(b) else b for b in content]
