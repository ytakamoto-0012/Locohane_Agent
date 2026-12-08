"""httpx のクライアントで使い回す SSL コンテキスト。

httpx はクライアントを作るたびに SSL コンテキストを新しく作り、certifi の証明書ストアを読み込む
（load_verify_locations。接続先が http でも行われる）。1 回 0.3 秒ほどかかり、チャットを開くたびの
モデル構築（同期・非同期のクライアント）と GET /slots の空き確認で何度も繰り返していたため、
チャットの読み込みの大半を占めていた（ウイルス対策のファイル検査がある PC ではさらに遅い）。
SSL コンテキストは複数のクライアント・スレッドで共有してよいため、プロセスで 1 つだけ作って渡す。
"""

from __future__ import annotations

import ssl
import threading

import httpx

_lock = threading.Lock()
_context: ssl.SSLContext | None = None


def shared_ssl_context() -> ssl.SSLContext:
    """httpx の既定（verify=True）と同じ設定の SSL コンテキスト。初回だけ作り、以後は同じものを返す。

    httpx.Client / AsyncClient の verify= に渡す。既定と同じく環境変数 SSL_CERT_FILE / SSL_CERT_DIR があれば
    それを読む（作るのは初回だけなので、起動後に環境変数を変えても反映されない）。
    """
    global _context
    if _context is None:
        with _lock:
            if _context is None:
                _context = httpx.create_ssl_context()
    return _context
