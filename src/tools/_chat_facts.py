"""チャットで利用者が書いたこと・添付したファイル（スキルのスクリプトと 3D ビューアの AI に渡すため）。"""

from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path

from .. import ui as cl

logger = logging.getLogger(__name__)

# 評価（evals/run_case.py）など、会話を保存しない実行で、利用者の発言を渡すためのセッションのキー。
USER_TEXTS_KEY = "user_texts"
# 利用者が書いた数値を run_script のスクリプトへ渡す環境変数（空白区切り）。発言を調べられないときは渡さない。
USER_NUMBERS_ENV = "AGENT_USER_NUMBERS"
_MAX_NUMBERS = 500
# 同じく、利用者が書いた文そのもの（古い順、1 発言 1 行以上）。利用者が何を選んだかを、スクリプトが確かめるため。
USER_TEXT_ENV = "AGENT_USER_TEXT"
_MAX_TEXT = 8000  # 環境変数の長さには上限があるので、新しい方だけを渡す


async def user_texts() -> list[str] | None:
    """この会話で利用者が書いた文（質問への答え・ビューアの AI への指示を含む。古い順）。調べられなければ None。"""
    given = cl.user_session.get(USER_TEXTS_KEY)
    if given is not None:
        return list(given)
    try:
        from ..ui.data import get_data_layer

        read = getattr(get_data_layer(), "get_user_texts", None)
        thread_id = cl.user_session.get("thread_id")
        return await read(thread_id) if read is not None and thread_id else None
    except Exception:  # noqa: BLE001 - 分からないだけなら、スクリプトもビューアも動かす
        logger.debug("Could not read what the user wrote", exc_info=True)
        return None


def numbers_in(texts: list[str]) -> list[str]:
    """文に書かれた数値（全角も。重なりを除く）。"""
    found = re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", unicodedata.normalize("NFKC", "\n".join(texts))))
    return list(dict.fromkeys(found))[-_MAX_NUMBERS:]


async def user_env() -> dict[str, str]:
    """run_script のスクリプトへ渡す、利用者が書いた数値と文の環境変数。"""
    texts = await user_texts()
    if texts is None:
        return {}
    return {USER_NUMBERS_ENV: " ".join(numbers_in(texts)), USER_TEXT_ENV: "\n".join(texts).replace("\0", "")[-_MAX_TEXT:]}


def uploaded_files(workdir: Path) -> list[Path]:
    """利用者がこの会話に添付したファイル（app.py の _save_uploads が uploads/<送信日時>/ に置いたもの）。"""
    return sorted((p for p in (workdir / "uploads").glob("*/*") if p.is_file()), key=lambda p: (p.parent.name, p.name))
