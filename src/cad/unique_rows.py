"""np.unique(..., axis=0) の速い代わり（整数の 2 次元配列の行）。numpy だけで動く。

np.unique の axis=0 は行を 1 つの値（構造体）として並べ替えるので遅い（頂点 200 万で数秒）。列ごとの lexsort で
同じ順（行の辞書順）に並べるので、結果（重複の無い行・各行の番号・数）は np.unique と同じになる。
"""

from __future__ import annotations

import numpy as np


def unique_rows(keys: np.ndarray, *, return_inverse: bool = False, return_counts: bool = False):
    """np.unique(keys, axis=0, return_inverse=..., return_counts=...) と同じ結果を返す。

    keys は (n, k) の配列。戻り値は np.unique と同じく、重複の無い行だけなら配列、ほかも求めるならタプル
    （重複の無い行, [各行の番号 (n,)], [行ごとの数]）。
    """
    keys = np.asarray(keys)
    if keys.ndim != 2:
        raise ValueError("unique_rows needs a 2-D array")
    n = len(keys)
    if n == 0:
        out = [keys[:0]]
        if return_inverse:
            out.append(np.zeros(0, dtype=np.int64))
        if return_counts:
            out.append(np.zeros(0, dtype=np.int64))
        return out[0] if len(out) == 1 else tuple(out)
    order = np.lexsort(keys.T[::-1])
    sorted_keys = keys[order]
    new_row = np.empty(n, dtype=bool)
    new_row[0] = True
    np.any(sorted_keys[1:] != sorted_keys[:-1], axis=1, out=new_row[1:])
    out = [sorted_keys[new_row]]
    if return_inverse:
        inverse = np.empty(n, dtype=np.int64)
        inverse[order] = np.cumsum(new_row) - 1
        out.append(inverse)
    if return_counts:
        starts = np.flatnonzero(new_row)
        out.append(np.diff(np.r_[starts, n]))
    return out[0] if len(out) == 1 else tuple(out)
