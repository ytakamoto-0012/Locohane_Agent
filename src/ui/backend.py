"""画面とのやり取りの実装の選択（native: 自前の実装 / chainlit: 従来の Chainlit）。

config.ini の [ui].backend（環境変数 UI_BACKEND）で選ぶ。起動中には切り替わらない。
"""

import sys

from ..config import resolve_ui_backend

# `chainlit run app.py` で直接起動したときは、待ち受けるのが Chainlit のサーバーなので、設定に関わらず合わせる。
BACKEND = "chainlit" if "chainlit.cli" in sys.modules else resolve_ui_backend()
NATIVE = BACKEND == "native"
