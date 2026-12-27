---
name: image-model-check
description: Checks whether a 3D model (STEP or STL, made by any tool or person) matches images of the real object (photos, video frames); use it instead of comparing them by eye. Draws the model from the same camera position with the color and light of each image, compares it with the image itself, and returns pass or fail with the reason, plus images of the photo and the model side by side. Use it after creating or editing a 3D/CAD model from images, when verifying someone's model against images, or when comparing several models to see which one matches the real object best. It needs the JSON made by `measure_box.py` of `image-measure` (it holds the camera positions).
license: MIT
metadata:
  author: ytakamoto
  version: "1.0"
---

# image-model-check

The scripts of `3d-model-create` already compare the models they make with the images: do not run it again on the same file. Use it for
models made or changed in another way (CadQuery code, the 3D viewer, a file from the user).

Judge a model made from images by the images, not by whether it follows its spec or by how it looks alone.

```bash
python check_model.py "C:\work\adapter.step" "C:\work\adapter.json"
```

| Argument | Required | Description |
|---|---|---|
| model (positional) | Yes | The 3D model, `.step` or `.stl`, in mm |
| measurement (positional) | Yes | The JSON file made by `measure_box.py` of `image-measure` from the images. If there is none, run `measure_box.py` on the images first. The images must still be in the same place |
| `--output` | No | Overlay image (`.png`). Default: `<model>_check.png` next to the model |

The model must be placed like this: `x` = left/right with 0 at the center, `y` = 0 at the rear edge (the side with
the mark) and increasing to the front, `z` = 0 at the bottom. Models from `create_cad.py` of `3d-model-create` are already placed so.

On success: one line of JSON on stdout, exit code 0 (also when the result is `fail`). On failure: the reason on
stderr, non-zero exit code.

- `result`: `pass` or `fail`. `reason`: what is wrong, only for `fail`.
- `compared`: what was really compared with the images. `not_compared`: what was not. A `pass` is only about `compared`. When you report,
  never say just "it matches the photos": say what was compared, and list everything in `not_compared`.
- `gap_percent`: average distance between the outline of the model and the edges of the object in the image itself
  (100% = the size of the object in the image). `limit_percent`: the limit for `pass`. No image may be over
  `limit_percent_each_image`.
- `gap_to_measurement_percent`: the same against the measured shape. If this is small and `gap_percent` is large, the
  measurement is wrong, not the model.
- `images`: `gap_percent` of each image, and `shading_difference_percent` (how different the brightness is. It is not judged:
  printed text and parts of another color also raise it. Use it only to compare models).
- `size_mm`: outer size of the model and of the measurement. If they differ, fix that dimension first.
- `output_path`: all the images, one per row: photo with the outline of the model in red, photo, model, difference in brightness.
- `side_by_side_paths`: photo (left) and model (right), one file per image.

If it is `fail`:
0. Never report a `fail` as finished or good enough. If it stays `fail`, tell the user that it failed and why.
1. Read `reason` and fix that in the model or its spec, then check again.
2. If the reason is the outline, find in `output_path` where the red line leaves the object (too tall, too thin, reversed
   front and rear, wrong size).
3. If `gap_to_measurement_percent` is small, measure again with a clearer `--object` / `--mark` and `--ask-again`.

If it is `pass`: judged are the outer outline of the body, the narrower base, the slopes around insets, and, for a plug or cable, on which face
it is, where on that face, and how wide it is. Not judged: other details inside the outline, the way the cable bends, and sides that are not in any image.
The result is only for this file. After any change (also adding a cable), check the new file: an earlier `pass` does not count for it.
Look at 2 or 3 files of `side_by_side_paths`
with `analyze_image`, one at a time. Ask only what is in the photo ("List the dents, steps and slopes on the object in the left picture"),
and compare the answer with the features in the spec yourself. Colors and printed text do not matter.
A part that sticks out of the body where the images show nothing is a `fail`.
