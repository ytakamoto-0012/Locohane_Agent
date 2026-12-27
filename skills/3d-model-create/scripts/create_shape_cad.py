"""写真（または動画）から、箱形でない物の CAD（STEP）を作る。

丸い物（びん・ドライバーなど）は、輪郭線を軸のまわりに 1 周させた回転体にする（_as_cad.py）。
それ以外（置物・靴・取っ手の平たい工具など）は、曲率の変わる所を境界にした面パッチを張り合わせた立体にする（_patches.py）。
箱・くさび形の物は作らずに止まり、寸法を測って作る方法を返す。引数は create_from_images.py と同じで、--after-measuring だけが多い。

    python create_shape_cad.py 1.jpg 2.jpg 3.jpg 4.jpg --object "red screwdriver" --long-mm 190 --output C:/work/driver.step
"""

from __future__ import annotations

import sys

import create_from_images


def parser():
    ap = create_from_images.parser(__doc__)
    ap.add_argument("--after-measuring", help="only for a box-shaped object: the JSON file of measure_box.py whose match is poor")
    return ap


if __name__ == "__main__":
    sys.exit(__import__("_common").main(lambda args: create_from_images.run(args, cad=True), parser()))
