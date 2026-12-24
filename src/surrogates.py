"""片割れのサロゲート（"\ud83d" だけ等）を、文字列から取り除く。

壊れた PDF の文字や、途中で切れた JSON の \\uXXXX から、片割れのサロゲートが文字列に入ることがある。UTF-8 に
できないため、そのまま送る・保存すると UnicodeEncodeError になる。会話に1つ入ると、以後そのスレッドの LLM への
送信がすべて失敗する。
"""

from __future__ import annotations

from typing import Any


def clean_surrogates(text: str) -> str:
    """片割れのサロゲートを U+FFFD に置き換える（正しい組になっているものは1文字に戻す）。無ければそのまま返す。"""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def clean_surrogates_deep(value: Any) -> Any:
    """dict・list の中の文字列にも clean_surrogates を適用した値を返す（変わらなければ元のオブジェクトを返す）。"""
    if isinstance(value, str):
        return clean_surrogates(value)
    if isinstance(value, dict):
        cleaned = {clean_surrogates_deep(k): clean_surrogates_deep(v) for k, v in value.items()}
        same = all(a is c and b is d for (a, b), (c, d) in zip(value.items(), cleaned.items()))
        return value if same and len(cleaned) == len(value) else cleaned
    if isinstance(value, list):
        items = [clean_surrogates_deep(v) for v in value]
        return value if all(a is b for a, b in zip(value, items)) else items
    return value
