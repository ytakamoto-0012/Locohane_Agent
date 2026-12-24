"""大きな JSON（ビューア用データ。STL では数百 MB）の読み書きを速くする。

meteorjson（orjson の互換フォーク。orjson には直っていない脆弱性がある）があればそれを使い（標準の json の数倍速い）、無ければ標準の json で同じ結果を返す。変換のサブプロセスは
[scripts] の Python で動き、そちらに meteorjson が入っているとは限らないので、どちらでも動くようにする。

標準の json と違う点（読み戻した値は同じ）:
- NaN・無限大は null にする（標準の json の allow_nan=False で書けなかったときに mesh_data._finite で置き換えるのと同じ）。
- 小数の書き方が少し違うことがある（1e-07 と 1e-7 など）。
"""

from __future__ import annotations

import json
import math
from typing import Any

try:
    import meteorjson as _fast
except ImportError:  # pragma: no cover - meteorjson の無い Python（[scripts] の Python 等）
    _fast = None

_OPTIONS = 0
if _fast is not None:
    # numpy の配列・スカラー（np.float64 等）と、文字列以外のキー（数。標準の json と同じく文字列にする）も書く。
    _OPTIONS = _fast.OPT_SERIALIZE_NUMPY | _fast.OPT_NON_STR_KEYS


def dumps(value: Any) -> bytes:
    """value を区切りの空白の無い UTF-8 の JSON にする（NaN・無限大は null）。"""
    if _fast is not None:
        try:
            return _fast.dumps(value, option=_OPTIONS)
        except TypeError:
            # meteorjson が扱えない値（64 ビットを超える整数等）は標準の json で書く。
            pass
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError:
        text = json.dumps(_finite(value), ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8")


def loads(raw: bytes | str) -> Any:
    """JSON を読む。"""
    if _fast is not None:
        try:
            return _fast.loads(raw)
        except _fast.JSONDecodeError:
            # 標準の json だけが読めるもの（NaN と書かれた値等）は標準の json で読み直す（読めなければその例外を出す）。
            pass
    return json.loads(raw)


def _finite(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_finite(v) for v in value]
    return value
