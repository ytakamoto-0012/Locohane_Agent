"""np.unique(axis=0) の代わり（src/cad/unique_rows.py）と、大きな JSON の読み書き（src/cad/fastjson.py）のテスト。"""

from __future__ import annotations

import json

import numpy as np
import pytest

from src.cad import fastjson
from src.cad.unique_rows import unique_rows


@pytest.mark.parametrize("cols", [1, 2, 3])
def test_unique_rows_matches_numpy(cols: int) -> None:
    rng = np.random.default_rng(cols)
    keys = rng.integers(-5, 5, size=(500, cols)).astype(np.int64)
    uniq, inverse, counts = unique_rows(keys, return_inverse=True, return_counts=True)
    ref_uniq, ref_inverse, ref_counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    assert np.array_equal(uniq, ref_uniq)
    assert np.array_equal(inverse, ref_inverse.reshape(-1))
    assert np.array_equal(counts, ref_counts)
    assert np.array_equal(unique_rows(keys), ref_uniq)


def test_unique_rows_empty() -> None:
    uniq, inverse = unique_rows(np.zeros((0, 3), dtype=np.int64), return_inverse=True)
    assert uniq.shape == (0, 3) and inverse.shape == (0,)


def test_fastjson_round_trip_and_nan_becomes_null() -> None:
    value = {"a": [1, 2.5, "面"], "b": {"c": None, "nan": float("nan"), "inf": float("inf")}, 3: np.float64(0.25), "n": np.int64(7)}
    back = fastjson.loads(fastjson.dumps(value))
    assert back == {"a": [1, 2.5, "面"], "b": {"c": None, "nan": None, "inf": None}, "3": 0.25, "n": 7}
    # 標準の json でも同じ値に読める。
    assert json.loads(fastjson.dumps(value).decode("utf-8")) == back


def test_fastjson_without_meteorjson_gives_the_same_values(monkeypatch) -> None:
    value = {"x": [0.1, -0.0, 1e-7, float("nan")], "s": "日本語"}
    with_fast = fastjson.loads(fastjson.dumps(value))
    monkeypatch.setattr(fastjson, "_fast", None)
    without = fastjson.loads(fastjson.dumps(value))
    assert with_fast == without == {"x": [0.1, -0.0, 1e-7, None], "s": "日本語"}


def test_fastjson_falls_back_for_values_meteorjson_cannot_write() -> None:
    # 64 ビットを超える整数は meteorjson では書けないので標準の json で書く。
    assert fastjson.loads(fastjson.dumps({"big": 2**70})) == {"big": 2**70}
