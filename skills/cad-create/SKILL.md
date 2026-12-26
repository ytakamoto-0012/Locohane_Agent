---
name: cad-create
description: Creates a CAD model (STEP or STL) of a box, wedge or cylinder shaped part with pockets, holes, bosses and rounded edges from a JSON of dimensions. Use it when the user wants a 3D/CAD model from dimensions, from a drawing, or from the result of `image-measure`. To get dimensions from images, run `image-measure` first. To check the finished model against images, use `image-model-check` next.
license: MIT
metadata:
  author: ytakamoto
  version: "1.0"
---

# cad-create

`create_cad.py` turns a dimensions JSON into a STEP or STL file (always one valid solid).

On success: one line of JSON on stdout, exit code 0. On failure: the reason on stderr, non-zero exit code.

## From images

Sizes estimated by looking at images are always wrong, even when only one size is known. Always measure first.

1. Get the dimensions with `measure_box.py` of `image-measure`.
2. Pass its JSON file as is. Do not copy the numbers by hand:
   ```bash
   python create_cad.py "C:\work\adapter.json" --output "C:\work\adapter.step"
   ```
3. Check the model against the images with `image-model-check`. It must be `pass`.
4. Show the STEP file to the user with the 3D viewer, and tell them what is in `estimated_only`
   (depths are rough or not measured).

To add details measured with `measure_details.py` (logo, button, window, recess), give its JSON and, for each part,
its name, `pocket` / `hole` / `boss`, and the depth (or the height of a boss) in mm. The position and size are taken from the JSON:

```bash
python create_cad.py "C:\work\adapter.json" --details "C:\work\adapter_details.json" --feature window pocket 1.5 --feature button boss 1 --output "C:\work\adapter.step"
```

`measure_details.py` does not measure depths. Ask the user for it, or tell them it is your estimate.
Do not add a part that was already given as `--inset` to `measure_box.py`: it is already a pocket.

To change the rounding or a pocket depth, or to add features, edit the file at `spec_path` and run
`create_cad.py` on it. Then check it with `image-model-check` again.

## From dimensions

Write a JSON file like this and pass it to `create_cad.py`:

```json
{"source": "user",
 "body": {"type": "box", "width": 60, "depth": 40, "height_rear": 20, "height_front": 12},
 "side_edge_radius": 4, "top_edge_radius": 2,
 "features": [
   {"type": "pocket", "face": "top", "x": 0, "y": 20, "width": 15, "height": 10, "depth": 1.5},
   {"type": "hole", "face": "rear", "x": 0, "y": 5, "diameter": 6, "depth": 8}
 ]}
```

- `source` (required): `"user"` if the user told you the sizes, `"drawing"` if they are written in a drawing.
  If you estimated them from images, do not write this file: go to "From images".
- Unit: mm. `x` = left/right (0 = center), `y` = from the rear edge to the front, `z` = up from the bottom.
- `body`: `box` with `width`, `depth` and `height` (or `height_rear` and `height_front` for a sloped top),
  or `cylinder` with `diameter` and `height`.
- `base` in `body` (optional, box only): `{"inset": 1.2, "height": 2}` makes the lowest 2 mm narrower by 1.2 mm on each side.
- `features`: `pocket`, `hole` or `boss`. Give `width` and `height`, or `diameter`. A `hole` without `depth` goes through.
- A `pocket` with sloped walls: `width` and `height` are the opening, `floor_width` and `floor_height` the smaller flat floor.
- Position on each face (center of the feature):

| `face` | `x` | `y` |
|---|---|---|
| `top`, `bottom` | from the center | from the rear edge |
| `front`, `rear` | from the center | height from the bottom |
| `left`, `right` | from the rear edge | height from the bottom |

If `warnings` is in the output, read it and fix the dimensions, or tell the user.

A cylinder has only `top` and `bottom` (`x` = 0, `y` = half the diameter is its center).
For shapes these cannot make, write CadQuery code instead.
