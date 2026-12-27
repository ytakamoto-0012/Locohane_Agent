"""写真から3D モデルを作るスキル（3d-model-create）が使う、画像用の小型モデルを Hugging Face から取得する。

管理者が明示的に1回だけ実行する（Locohane 本体とスキルはモデルを取得しない。完全オフラインで使うときは、通信できる PC で
このスクリプトを実行し、できたフォルダを同じ場所へコピーする）。

使い方（コマンドプロンプトで、アプリのフォルダから）:

    call python_env.bat
    python tools\\download_vision_models.py

保存先は models/vision/（合計 約 310MB）。中身が正しいこと（SHA-256）を確かめ、既に正しいファイルは取り直さない。
どれも CPU（onnxruntime）で動き、GPU も推論サーバーも使わない。

- depth-anything-3-base: 数枚の写真からカメラの位置と奥行きを予測する。元のモデルは depth-anything/DA3-BASE（Apache 2.0）、
  ONNX への変換は第三者によるもの（lachiewelsh/image-complex-da3、Apache 2.0）。
- sam2.1-hiera-small: 物を画素単位で切り抜く。元のモデルは facebook/sam2.1-hiera-small（Apache 2.0）、ONNX への変換は onnx-community。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HF_BASE = "https://huggingface.co"
# (保存先, リポジトリ, コミット, リポジトリの中のパス, SHA-256)。後から中身が変わらないよう、コミットを固定する。
_DA3 = ("depth-anything-3-base", "lachiewelsh/image-complex-da3", "86417310dfa23a1e5b6a2ab84467bd0af7e54f26")
_SAM = ("sam2.1-hiera-small", "onnx-community/sam2.1-hiera-small-ONNX", "e0218acf80c8609ba2c7e53ef9666927653193fa")
FILES = (
    (*_DA3, "da3-base-backbone-fp16.onnx", "c5de119384208e35c08a2000b36752998fde1c9b09fd009a33553951942da4e9"),
    (*_DA3, "da3-base-head-fp16.onnx", "c6f3a3299140a9a885f48edcd88f30ffde22e8a6e964034a5556b7f1c7506b75"),
    (*_SAM, "onnx/vision_encoder_fp16.onnx", "f236074c31a7ba9d1e00362e8c29cb95bf9dcdd61e208048493902878d9dc4db"),
    (*_SAM, "onnx/vision_encoder_fp16.onnx_data", "557e013522bace72a6b8441f66747f1c4b2a237d1e3c86f84dba86b6d814ec1f"),
    (*_SAM, "onnx/prompt_encoder_mask_decoder.onnx", "079c59b261f723ff5c6a125e69b0170a957b21c58738c28d2b0394ecd0587d7f"),
    (*_SAM, "onnx/prompt_encoder_mask_decoder.onnx_data", "f9e59a584ab8ced21fa812c211bc01084204db1c9e92a5ef4fb3a49972b4e864"),
)


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def download(client: httpx.Client, url: str, dest: Path, digest: str) -> None:
    """url を dest へ保存する。中身が digest と違えば保存しない。"""
    if dest.is_file() and sha256(dest) == digest:
        print(f"  {dest.name}: already downloaded")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            total, done = int(response.headers.get("content-length") or 0), 0
            with part.open("wb") as f:
                for chunk in response.iter_bytes(1024 * 1024):
                    f.write(chunk)
                    done += len(chunk)
                    print(f"\r  {dest.name}: {done / 1e6:,.0f} / {total / 1e6:,.0f} MB", end="", flush=True)
        print()
        if sha256(part) != digest:
            raise ValueError(f"the downloaded file is broken or was changed (SHA-256 does not match): {url}")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the small vision models used by the skill 3d-model-create.")
    parser.add_argument("--dest", default="", help="Folder to save to (default models/vision)")
    args = parser.parse_args(argv)
    root = PROJECT_ROOT / (args.dest or "models/vision")
    print(f"Downloading to {root}")
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        for folder, repo, commit, name, digest in FILES:
            try:
                download(client, f"{HF_BASE}/{repo}/resolve/{commit}/{name}", root / folder / Path(name).name, digest)
            except (httpx.HTTPError, OSError, ValueError) as e:
                print(f"\nError: {name}: {e}", file=sys.stderr)
                return 1
    print("Done. The skill 3d-model-create can be used now. The models are under the Apache License 2.0.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
