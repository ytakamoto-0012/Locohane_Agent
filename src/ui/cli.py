"""起動コマンドの中身（python -m src.ui app.py）。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import argparse
import logging
import os
import sys

import uvicorn


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="python -m src.ui")
    parser.add_argument("target")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--ssl-cert")
    parser.add_argument("--ssl-key")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("-w", "--watch", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.ssl_cert) != bool(args.ssl_key):
        parser.error("Both --ssl-cert and --ssl-key must be provided together.")

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stdout,
        format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    from .auth import require_login
    from .config import RunSettings, config, load_module
    from .server import app
    from .socket import MAX_MESSAGE_BYTES

    config.run = RunSettings(
        module_name=args.target,
        host=args.host,
        port=args.port,
        https=bool(args.ssl_cert),
        headless=args.headless,
        watch=args.watch,
        exit_on_shutdown=True,
    )
    load_module(args.target)
    if require_login() and not os.environ.get("CHAINLIT_AUTH_SECRET"):
        raise SystemExit("CHAINLIT_AUTH_SECRET is not set. Run: python -m src.ui create-secret")
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level="error",
        ssl_certfile=args.ssl_cert,
        ssl_keyfile=args.ssl_key,
        # 既定（16MiB）のままだと、Socket.IO の上限を上げても uvicorn が先に切る
        ws_max_size=MAX_MESSAGE_BYTES,
    )
