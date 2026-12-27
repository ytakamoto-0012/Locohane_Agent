---
name: 3d-model-create
description: Makes a 3D model from photos, a video or dimensions, as a mesh (STL) or CAD (STEP); always start here for a 3D model, and read it before making a plan, because the user must first choose between CAD and a mesh. Works for figurines, tools, bottles, boxes, devices. The model is compared with the photos (pass or fail). Also makes a CAD model from dimensions the user wrote or from a drawing, and adds holes, pockets, a connector or a cable to it. Use it whenever the user wants a 3D model, 3D data, CAD, STEP, STL or a mesh of something.
license: MIT
metadata:
  author: ytakamoto
  version: "2.3"
---

# 3d-model-create

| What the user gave | What to do |
|---|---|
| Photos or a video of the object | Step 1 to 3 |
| Dimensions in the chat, or a drawing with the sizes written in it | "CAD from dimensions, without photos" |

Every script prints one line of JSON on stdout and exits with code 0. On failure it prints the reason on stderr. Do what the message says.

## Step 1: ask the user (before `create_plan`)

Look at 1 photo with `analyze_image` to know what the object is. Then ask 2 things, in the language of the user:

1. `ask_user_choice`: "Which do you want?" with these 2 choices. Put "(recommended)" on CAD if the object is a product with flat faces
   (also with rounded edges, a window, a recess or a cable) or a round part, and on the mesh if it is a figurine or another free shape.
   - `Mesh (STL): the shape and colors as in the photos. For viewing and 3D printing`
   - `CAD (STEP): a solid with faces and edges. Can be edited in CAD software. No colors`
2. `AskUserQuestion`: one real length of the object in mm, and which side it is. Say that it can be skipped, and the size is then unknown.

Skip a question when the user has already answered it ("make a mesh", "STEP please", "it is 190 mm long").
Never choose for the user, also when the answer seems clear. The scripts stop if the user has not chosen.
Never offer "standard" or "typical" sizes, and never estimate a size from a photo.

## Step 2: make it

| The user chose | Object | What to do |
|---|---|---|
| CAD | One block with flat faces, like a box or a wedge, also with rounded edges, a window, a recess, buttons or a cable (charger, card reader, scanner, case) | "CAD of a box": `measure_box.py`, then `create_cad.py` |
| CAD | Anything else: a flat plate or part with any outline (map piece, bracket, gasket, L or stepped part), round, or free (bottle, screwdriver, figurine, shoe, hand tool) | `create_shape_cad.py` with `--output` ending with `.step` |
| Mesh | Any shape | `create_from_images.py` with `--output` ending with `.stl` |
| Both | | Do the CAD row and the mesh row, each with its own script |

Never write your own code that turns a mesh into CAD.
Name the script of the table in the plan and in the task for the sub-agent.

### `create_from_images.py` (mesh) and `create_shape_cad.py` (CAD of a shape that is not a box)

The plan needs only 2 steps: run the script, show the result. Do not measure anything first, do not write your own mesh code,
and do not add a step that checks the model: the script does all of this. Both take the same arguments.

It takes 2 to 6 minutes. Start it with `run_script_background`.

```bash
python create_from_images.py "C:\work\1.jpg" "C:\work\2.jpg" "C:\work\3.jpg" "C:\work\4.jpg" --object "red carp figurine" --long-mm 80 --output "C:\work\carp.stl"
```

| Argument | Required | Description |
|---|---|---|
| images (positional) | Yes | 4 or more photos from different directions, or 1 video that moves around the object. Give all the photos the user gave |
| `--object` | Yes | What the object is, in a few English words: color and kind of the whole object ("orange plastic map puzzle piece"). Words that also fit other things on the desk ("flat plate") give a wrong model |
| `--output` | Yes | Absolute path ending with `.stl` (`create_from_images.py`) or `.step` (`create_shape_cad.py`), in the folder `write_dir` that `check_work_dir_status` returns |
| `--long-mm` | No | Real length of the longer side of the object as it stands on the desk, seen from above |
| `--short-mm` | No | Real length of the shorter side, seen from above |
| `--height-mm` | No | Real height above the desk |

Give a size only if the user wrote it. One size is enough.

`create_shape_cad.py` stops if the object is box-shaped: do what the message says. `made_by` in its output says how the solid was made. Tell the user which one:
- flat faces and walls: exact planes, lines, arcs and holes, taken from the outlines. Edges between a flat face and a wall are sharp in the model.
- one turned outline.
- smooth faces that end where the curvature changes: they follow the photos, but have no exact radii or flat faces.

## Step 3: read the output and show the model

- `image_check`: the script has already compared the model with the photos. Do not run another check.
  - `pass`: only about `compared`. Tell the user everything in `not_compared`.
  - `fail`: tell the user that the model does not match, and why. Do not run it again with the same photos.
  - `differs`: places where the outline is off, also when the result is `pass`. Look at them in the picture below: a string, cable or plug that is
    not in the model is fine. If a piece of the object itself is missing, tell the user.
- `scale` starts with `UNKNOWN`: the shape is right, the size is not. Say so. If the user tells a real length later, see "Change only the size".
- `warnings`: tell the user.
- Look at `output_path` of `image_check` with `analyze_image`: left is the photo with the outline of the model in red, right is the model.
  If the model is of the wrong thing (only a part, or another object), run it once more with a clearer `--object` and `--ask-again`.

Then show the file with `show_cad_viewer` (`file_path` = `output_path`, no `code`), give `size_mm`, and say that it is an approximate shape made from photos.

If the user wants the other kind later ("now as CAD"), go back to the table in Step 2 and choose the row again.

### Change only the size

Give the STL or STEP file itself. It takes a few seconds:

```bash
python create_from_images.py "C:\work\carp.stl" --long-mm 75 --output "C:\work\carp_75.stl"
```

### Limits to tell the user

- Sides that are not in any photo, and the bottom, are a guess. Dents and holes are approximate.
- Objects of flat faces and straight walls get sharp corners, small radii and slots. On other shapes, sharp edges become a little round.
- For small radii and thin slots, the object must be large and sharp in the photos, on a desk with a pattern (wood grain, a newspaper), and not be moved.
- Shiny, transparent and very thin things often fail.
- Good photos: 6 to 8, all the way around the object from slightly above, including the back, not only from the side at desk level.
  The object fills half of the photo, and is not moved between the photos.

## CAD of a box

The plan has 3 steps: measure, make the CAD model, show it.

1. Read `image-measure`, and get the dimensions with its `measure_box.py` (5 to 10 minutes, 3 or more photos, all the photos the user gave).
   Give a square window or recess on the top face as `--inset`, and the width the user wrote as `--width-mm`.
2. Pass its JSON file as is. Do not copy the numbers by hand:
   ```bash
   python create_cad.py "C:\work\adapter.json" --output "C:\work\adapter.step"
   ```
3. Read `image_check` in the output: the script has already compared the model with the images. `result` must be `pass`.
   - `fail`: fix what `reason` says and run it again. If it stays `fail`, tell the user that the model does not match, and why.
   - `not done`: tell the user that the model was not compared with the images, and why.
   - Look at `output_path` of `image_check` with `analyze_image`: the red line must lie on the edges of the object.
   - Report what is in `compared` and `not_compared`, not just "it matches".
4. Show the STEP file with `show_cad_viewer`, and tell the user what is in `estimated_only` (depths are rough or not measured).

If `match` of the measurement is still `poor` after the retry in its message, no exact CAD model can be made from these photos. Tell the user why, and ask with
`ask_user_choice`: new photos (how to take them is in the message), a mesh, or an approximate CAD model with rounded edges. For the last one, run
`create_shape_cad.py` on the photos with `--after-measuring "C:\work\adapter.json"` (the JSON file of the poor measurement).
Do not write the JSON yourself and do not take sizes from memory or another chat.

Add `--model-only` only when the user wants just the file without the comparison. The model is then not checked (`not_checked`).

## Plug and cable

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

## Details on a box-shaped CAD model

To add details measured with `measure_details.py` (logo, button, window, recess), give its JSON and, for each part,
its name, `pocket` / `hole` / `boss`, and the depth (or the height of a boss) in mm. The position and size are taken from the JSON:

```bash
python create_cad.py "C:\work\adapter.json" --details "C:\work\adapter_details.json" --feature window pocket 1.5 --feature button boss 1 --output "C:\work\adapter.step"
```

`measure_details.py` does not measure depths. Ask the user for it, or tell them it is your estimate.
Do not add a part that was already given as `--inset` to `measure_box.py`: it is already a pocket.

To change the rounding or a pocket depth, or to add features, edit the file at `spec_path` and run
`create_cad.py` on it. Keep `source`, `measured_from` and the sizes of `body` as they are. The new file is compared with the images again.

## CAD from dimensions, without photos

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
  If you estimated them from images, do not write this file: go to Step 1. The script compares the sizes of the body with the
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
If there are no images, write CadQuery code for shapes these cannot make. If the user gave images of the object, use Step 2.
