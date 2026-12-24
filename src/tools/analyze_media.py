"""analyze_media ツール（動画・音声をモデルへそのまま渡す）。"""

from __future__ import annotations

import logging

from langchain_core.tools import tool

from .. import media
from . import _state
from ._duplicate_guard import _record_and_check_duplicate, mtime_ns
from ._state import _duplicate_guard_session_key
from .analyze_image import file_ref, resolve_readable_file

logger = logging.getLogger(__name__)


@tool(response_format="content_and_artifact")
def analyze_media(path: str) -> tuple[str, dict | None]:
    """Show a video file or play an audio file to the LLM so that you (the LLM) can watch/listen to it and describe,
    transcribe, summarize or judge its content. The file is passed to the model as is.
    Use it for videos and audio provided by the user or found in the working directory (use analyze_image for images).
    The return value is only a confirmation text; the content itself reaches you on the next model call.

    Args:
        path: Absolute path of the file, or a path memory reference (`@N` form) as is.
            Video: mp4/m4v/mov/webm/mkv/avi/wmv/mpg/mpeg. Audio: wav/mp3/flac/ogg/opus/m4a/aac/wma.

    Returns:
        A tuple (confirmation text, artifact). If the file cannot be used, it returns an "Error: ..." text and None.
    """
    file_path, error = resolve_readable_file(path)
    if file_path is None:
        return error, None
    kind = media.media_kind(file_path)
    if kind is None:
        return f"Error: unsupported video/audio format ({media.SUPPORTED_EXTENSIONS_TEXT} only): {path}", None
    max_mb = getattr(_state._LLM_CONFIG, "media_max_file_mb", 0)
    size_mb = file_path.stat().st_size / (1024 * 1024)
    if max_mb > 0 and size_mb > max_mb:
        return (
            f"Error: the file is too large ({size_mb:.1f} MB; the limit is {max_mb} MB, config.ini [media] max_file_mb): {path}",
            None,
        )
    # 記録は画像と同じ場所に置く（圧縮後のリセット等を共用する）。モデルのサーバーに断られたファイルは、
    # 設定を直した後にもう一度試せるように通す。
    rejected = media.was_rejected(file_path)
    duplicate = _record_and_check_duplicate(_duplicate_guard_session_key("analyze_image_call_signatures"), f"{file_path}\x00{mtime_ns(file_path)}")
    if duplicate and not rejected:
        return (
            f"Error: this {kind} has already been loaded once: {path}. It is still in the conversation; refer to it there.",
            None,
        )
    media.forget_rejection(file_path)
    logger.info("analyze_media: %s kind=%s size_mb=%.1f", path, kind, size_mb)
    return (
        f"Loaded the {kind}: {path}",
        {"media": media.media_block(file_path), "ref": file_ref(file_path, path, description="analyze_media")},
    )
