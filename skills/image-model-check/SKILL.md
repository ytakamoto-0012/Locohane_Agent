---
name: image-model-check
description: Checks whether a 3D model (STEP or STL, made by any tool or person) matches images of the real object (photos, video frames). Draws the model over each image from the same camera position and returns pass or fail with the outline gap in pixels and percent, plus an overlay image. Use it after creating or editing a 3D/CAD model from images, when verifying someone's model against images, or when comparing several models to see which one matches the real object best. It needs the JSON made by `measure_box.py` of `image-measure` (it holds the camera positions).
license: MIT
metadata:
  author: ytakamoto
  version: "1.0"
---

# image-model-check

Judge a model made from images by the images, not by whether it follows its spec or by how it looks alone.

```bash
python check_model.py "C:\work\adapter.step" "C:\work\adapter.json"
```

| Argument | Required | Description |
|---|---|---|
| model (positional) | Yes | The 3D model, `.step` or `.stl`, in mm |
| measurement (positional) | Yes | The JSON file made by `measure_box.py` of `image-measure` from the images. If there is none, run `measure_box.py` on the images first |
| `--output` | No | Overlay image (`.png`). Default: `<model>_check.png` next to the model |

The model must be placed like this: `x` = left/right with 0 at the center, `y` = 0 at the rear edge (the side with
the mark) and increasing to the front, `z` = 0 at the bottom. Models from `cad-create` are already placed so.

On success: one line of JSON on stdout, exit code 0 (also when the result is `fail`). On failure: the reason on
stderr, non-zero exit code.

- `result`: `pass` or `fail`. `gap_percent`: average distance between the outline of the model and the outline
  measured in the images (100% = the size of the object in the image). `limit_percent`: the limit for `pass`.
- `images`: `gap_px` and `gap_percent` of each image. No image may be over `limit_percent_each_image`.
- `size_mm`: outer size of the model and of the measurement. If they differ, fix that dimension first.
- `output_path`: the overlay. Look at it with `analyze_image`: green = the outline measured in the image, red = the outline of the model,
  thin orange = the edges, recesses and holes of the model. Check that the orange lines lie on the same details in the image.

If it is `fail`:
1. Find in the overlay where red leaves green (too tall, too thin, reversed front and rear, wrong size).
2. Fix that dimension in the model and check again.
3. If red follows the real object in the image and only green is off, the measurement is wrong: measure again.

Only the outer outline of the main body is judged. Not judged: dents and patterns inside the outline (check them with
the orange lines), and sides that are not in any image. Parts that stick out of the body (cables, knobs) increase the gap: check them by eye in the overlay.
