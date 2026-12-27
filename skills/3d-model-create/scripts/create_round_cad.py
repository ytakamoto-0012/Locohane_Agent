"""写真（または動画）から、丸い物（びん・ドライバー・ノブなど）の CAD（STEP）を作る。輪郭線を軸のまわりに 1 周させた回転体になる。

丸くない物は作らずに止まり、正しい作り方を返す。引数は create_from_images.py と同じ。

    python create_round_cad.py 1.jpg 2.jpg 3.jpg 4.jpg --object "red screwdriver" --long-mm 190 --output C:/work/driver.step
"""

from __future__ import annotations

import sys

import create_from_images

if __name__ == "__main__":
    sys.exit(__import__("_common").main(lambda args: create_from_images.run(args, cad=True), create_from_images.parser(__doc__)))
