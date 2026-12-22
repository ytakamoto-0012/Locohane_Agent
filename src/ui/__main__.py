"""チャット画面のサーバーを起動するコマンド。app.bat・設定ダッシュボード（admin/supervisor.py）が使う。

    python -m src.ui app.py [--host H] [--port P] [--ssl-cert F --ssl-key F] [--headless] [-w]
    python -m src.ui create-secret    ログインに使う CHAINLIT_AUTH_SECRET の値を作って表示する
"""

import secrets
import sys


def main() -> None:
    argv = sys.argv[1:]
    if argv == ["create-secret"]:
        print(f'CHAINLIT_AUTH_SECRET="{secrets.token_urlsafe(48)}"')
        return
    from .backend import NATIVE

    if NATIVE:
        from .native.cli import main as run

        run(argv)
    else:
        from chainlit.cli import cli

        cli(["run", *argv], prog_name="python -m src.ui")


if __name__ == "__main__":
    main()
