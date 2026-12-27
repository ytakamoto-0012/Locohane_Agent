---
name: cad-create
description: Creates a CAD model (STEP or STL) from dimensions; if the object is in images, `image-measure` must be run first to get them. Makes a box, wedge or cylinder shaped part with pockets, holes, bosses and rounded edges, and adds the plug and cable seen in images. Use it when the user wants a 3D/CAD model from dimensions, from a drawing, or from the result of `image-measure`, or wants a connector or cable added to such a model. For a mesh of an object of any other shape in images, use `mesh-create`. A model made from images is also compared with them in the same run (pass or fail).
license: MIT
metadata:
  author: ytakamoto
  version: "1.0"
---

# cad-create

`create_cad.py` turns a dimensions JSON into a STEP or STL file (always one valid solid).

On success: one line of JSON on stdout, exit code 0. On failure: the reason on stderr, non-zero exit code.

## From images

Only box, wedge and cylinder shapes can be made here. For any other shape (figurine, tool, curved thing), use `mesh-create`.

Sizes estimated by looking at images are always wrong, even when only one size is known. Always measure first.

1. Get the dimensions with `measure_box.py` of `image-measure`.
2. Pass its JSON file as is. Do not copy the numbers by hand:
   ```bash
   python create_cad.py "C:\work\adapter.json" --output "C:\work\adapter.step"
   ```
3. Read `image_check` in the output: the script has already compared the model with the images. `result` must be `pass`.
   - `fail`: fix what `reason` says and run it again. If it stays `fail`, tell the user that the model does not match, and why.
   - `not done`: tell the user that the model was not compared with the images, and why.
   - Look at `output_path` of `image_check` with `analyze_image`: the red line must lie on the edges of the object.
   - Report what is in `compared` and `not_compared`, not just "it matches".
4. Show the STEP file to the user with the 3D viewer, and tell them what is in `estimated_only`
   (depths are rough or not measured).

Add `--model-only` only when the user wants just the file without the comparison. The model is then not checked (`not_checked`).

If the script refuses the measurement (`match` is `poor`, or the file was not written by `measure_box.py`), no model can be made from these
images. Do not write the JSON yourself and do not take sizes from memory or another chat: do what the message says, or ask the user.

### Plug and cable

If the object has a plug or cable in the images, the output says so in `not_in_model`. To put it in the model
(also when the user asks later for "a connector" or "a cable"):

```bash
python create_cad.py "C:\work\adapter.json" --with-cable --output "C:\work\adapter_cable.step"
```

- The face, position, length and width come from the images. Do not write your own code for it and do not guess the face:
  the rear is `y` = 0, so a cable on the rear goes toward negative `y`.
- If the body was changed after it was created (for example rounded in the 3D viewer), add the cable to that newest file, or the
  changes are lost: `--with-cable --add-to "C:\work\adapter_v4.step"`.
- If the measurement was made before this was possible, there is no `attached` in its JSON: run `measure_box.py` again.
- If it says the plug was not seen, ask the user which side it is on and how high.
- The new file is compared again. A `pass` of the body before the cable was added says nothing about the cable.

### Details

To add details measured with `measure_details.py` (logo, button, window, recess), give its JSON and, for each part,
its name, `pocket` / `hole` / `boss`, and the depth (or the height of a boss) in mm. The position and size are taken from the JSON:

```bash
python create_cad.py "C:\work\adapter.json" --details "C:\work\adapter_details.json" --feature window pocket 1.5 --feature button boss 1 --output "C:\work\adapter.step"
```

`measure_details.py` does not measure depths. Ask the user for it, or tell them it is your estimate.
Do not add a part that was already given as `--inset` to `measure_box.py`: it is already a pocket.

To change the rounding or a pocket depth, or to add features, edit the file at `spec_path` and run
`create_cad.py` on it. Keep `source`, `measured_from` and the sizes of `body` as they are. The new file is compared with the images again.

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
  If you estimated them from images, do not write this file: go to "From images". The script compares the sizes of the body with the
  numbers the user wrote in the chat. When the user attached images, `"drawing"` also needs `"drawing": "C:\\work\\drawing.png"`, the file
  in which the sizes are written.
- Unit: mm. `x` = left/right (0 = center), `y` = from the rear edge to the front, `z` = up from the bottom.
- `body`: `box` with `width`, `depth` and `height` (or `height_rear` and `height_front` for a sloped top),
  or `cylinder` with `diameter` and `height`.
- `base` in `body` (optional, box only): `{"inset": 1.2, "height": 2}` makes the lowest 2 mm narrower by 1.2 mm on each side.
- `features`: `pocket`, `hole`, `boss` or `cable`. Give `width` and `height`, or `diameter`. A `hole` without `depth` goes through.
- A `pocket` with sloped walls: `width` and `height` are the opening, `floor_width` and `floor_height` the smaller flat floor.
- `cable` (on `front`, `rear`, `left` or `right` of a box): `plug_width`, `plug_height`, `plug_length`, `diameter`, `length`. The plug is pushed
  into the face, and the cable goes down to the desk.
- Position on each face (center of the feature):

| `face` | `x` | `y` |
|---|---|---|
| `top`, `bottom` | from the center | from the rear edge |
| `front`, `rear` | from the center | height from the bottom |
| `left`, `right` | from the rear edge | height from the bottom |

If `warnings` is in the output, read it and fix the dimensions, or tell the user.

A cylinder has only `top` and `bottom` (`x` = 0, `y` = half the diameter is its center).
For shapes these cannot make, write CadQuery code instead. Read `placement` in the output first: it says at which `y` the rear
and the front are. After that, run `image-model-check` again if there are images.
