---
name: image-measure
description: Measures the real dimensions and proportions of objects from images (photos, screenshots, scans) or a video with no ruler in the picture; to make a 3D model, CAD, STEP or STL, start with `3d-model-create` instead, not here. Works out width, depth and heights of box-shaped or wedge-shaped products from 3 or more images, the position and size of details on it (logo, button, window, recess, plug), distances between any named points of an object of any shape from 3 or more images, and lengths on a flat surface from 1 image with a reference of known size (A4 paper, card). Use it whenever the user gives images or a video and wants sizes, dimensions, ratios, or a drawing of what is in them. Always use it instead of guessing sizes from looking at an image. To check a model against the images, use `image-model-check`.
license: MIT
metadata:
  author: ytakamoto
  version: "1.0"
---

# image-measure

If the user wants a 3D model, read `3d-model-create` first and ask what it says there. Come here only for the measurement of a box-shaped object.

Never guess dimensions by looking at an image. Run one of these scripts. They ask the LLM only
where points are in each image, and calculate the dimensions so that they fit all the images.

A video works too: its frames are turned into images. "3 or more" images below can also be 1 video that moves around the object.

| What to measure | Images | Script |
|---|---|---|
| A box-shaped or wedge-shaped body (the top may slope) | 3 or more | `measure_box.py` |
| Details of that body (logo, button, window, recess, plug), after `measure_box.py` | the same | `measure_details.py` |
| Distances between points of an object of any other shape | 3 or more | `measure_points.py` |
| Lengths on a flat surface with an A4 sheet, card, etc. of known size on it | 1 | `measure_plane.py` |

- On success: one line of JSON on stdout, exit code 0. On failure: the reason on stderr, non-zero exit code.
- `measure_box.py` takes 5 to 10 minutes for 6 images. Start it with `run_script_background`: `run_script` stops it halfway.
  The other scripts take about 30 seconds per image. The answers are saved, so running the same command again is quick
  and continues from where it stopped.
- Write every description in English, short, and by what can be seen (color, position, printed text).
- If a script says the images are not good enough, stop. Do not try again with the same images or other frames of the same video, and do not
  take the sizes from memory, another chat or your own estimate. Tell the user what was wrong and how to take new ones (it is in the message).
- `--output` is an absolute path ending with `.json`, in the folder `write_dir` that `check_work_dir_status` returns.
  Other files are saved next to it. The folder of the images may not be writable.

## Step 1: look at the images

Look at each image once with `analyze_image`. Decide which script fits, and note the parts you can describe.

If the user gave a video, take images out of it first:

```bash
python extract_frames.py "C:\work\orbit.mp4" --output-dir "C:\work\frames"
```

- It chooses the sharpest frames, spread over the movement of the camera. Look at `overview_path` with `analyze_image`,
  then give the files in `output_paths` to the scripts below. Leave out frames where the object is cut off.
- If `warning` says the video is small, tell the user now that measuring may fail and how to record it better.
- `--count` (default 8), `--start` / `--end` (seconds) when only a part of the video shows the object.
- If you give the video itself to a script below, it takes the frames out by itself.

## Step 2: run the script

### measure_box.py

```bash
python measure_box.py "C:\work\1.jpg" "C:\work\2.jpg" "C:\work\3.jpg" --object "gray plastic power adapter" --mark "white logo text" --inset "button: small round-cornered square button" --width-mm 62 --output "C:\work\adapter.json"
```

| Argument | Required | Description |
|---|---|---|
| images (positional) | Yes | 3 or more images from different directions. Give all the images the user gave |
| `--object` | Yes | What the object is |
| `--mark` | Yes | One thing on the top face near one edge (a logo, a lamp). It must not be in the center. The edge nearest to it is called "rear" |
| `--inset` | No | `"name: description"` of a square or rectangular part on the top face. Can be repeated |
| `--width-mm` | No | Real width (left to right, seen with the mark at the far side). Give it only if the user told you |
| `--reference`, `--reference-mm` | No | When the real width is not known: `"one end | other end"` of something of known length lying on the same desk, and that length in mm. Example: `--reference "center of the F key of the keyboard | center of the J key of the keyboard" --reference-mm 57.15` (standard keyboard keys are 19.05 mm apart). The longer, the better. The result is an estimate |
| `--reference-height-mm` | No | Height of the reference above the desk (default 0). A keyboard key top is about 25 to 30 mm above the desk; without it the result comes out too small |
| `--ask-again` | No | Ignore the saved answers and ask the LLM again |

Output: `dimensions` (`width`, `depth`, `height_rear`, `height_front`), `rounding` (radius of the vertical edges and
of the edges around the top), `base` (only when the object stands on a narrower base: `inset` = how far it is set back
on each side, `height`), `insets` (`x` from the center line, `y` from the rear edge, `width`, `depth`),
`plus_minus` (how far the values may be off), `match`, `error_percent`, `images_not_used`, `overlay_path`,
`grid_paths` (each face seen from the front with a grid in mm).

`attached`: a plug or cable that comes out of a side of the body, found by itself (`null` = none was found): `face`, `x` (or `y`) and `z` of its center,
`length`, `width`, `thickness`. The items in `estimated` were not measured. `create_cad.py` of `3d-model-create` can add it to the model.

If the real width becomes known later, do not measure again. This only scales the finished result (a few seconds, the shape stays the same):

```bash
python measure_box.py "C:\work\adapter.json" --width-mm 62 --output "C:\work\adapter.json"
```

An inset may also have:
- `slope`: the surface around it slopes down to it. `x`, `y`, `width`, `depth` are the outer edge of the slope.
- `sink`: how deep it lies below the top face, in mm. It may be off by about 1 mm, and the size of `slope` by about 3 mm. Without `sink`, no depth was found.

To find small steps, slopes and other details, look at the images in `grid_paths` with `analyze_image`, one at a time.
Ask what is there ("Is there a bright or dark band along an edge?") and read the position from the grid.

### measure_details.py

```bash
python measure_details.py "C:\work\adapter.json" --face top --part "logo: white logo text" --part "window: small dark square window" --point "hook: tip of the hook at the back" --output "C:\work\adapter_details.json"
```

- The first argument is the JSON made by `measure_box.py`. The images are not given again.
- `--part "name: description"`: something lying on one face. `--face` is `top` (default), `front`, `rear`, `left`,
  `right`, `desk`, or `z=5` (a level plane 5 mm above the desk; use it for a plug beside the body, at half its height).
  One run measures one face; repeat `--part` for all the parts on it.
- `--point "name: description"`: something that is not on a face. It must be one small spot (a tip, a corner) that is
  visible in 3 or more images.
- Output: `parts` (center `x`, `y` or `z`, then `width`, `depth` or `height`, in mm), `points` (`x`, `y`, `z`),
  `not_found` with the reason, `overlay_path` (the face seen from the front with a mm grid and the measured boxes).
  `x` is from the center line, `y` from the rear edge, `z` from the desk.
- Depths of recesses and heights of raised parts are not in this output. For a square part on the top face, `measure_box.py`
  with `--inset` gives an estimate (`sink`). Otherwise ask the user for them, or say they are estimates.
- To put the parts into a CAD model, give this JSON to `create_cad.py` of `3d-model-create` with `--details`.

### measure_points.py

```bash
python measure_points.py "C:\work\1.jpg" "C:\work\2.jpg" "C:\work\3.jpg" --object "desk lamp" --point "tip: tip of the lamp shade" --point "hinge: center of the silver hinge" --point "switch: red switch" --point "base1: ..." --point "base2: ..." --point "plug: ..." --known hinge switch 120 --output "C:\work\lamp.json"
```

- `--point "name: description"`: at least 6, better 8 or more. Choose points that look different from each other
  and are visible in several images. They must not all lie on one flat surface.
- `--known NAME1 NAME2 MM`: one real length the user told you. Can be left out.
- Output: `distances` between all the points, `points_not_found`, `match`, `error_percent`.

### measure_plane.py

```bash
python measure_plane.py "C:\work\desk.jpg" --reference "white A4 paper" --reference-mm 297x210 --length "phone width: left edge of the phone | right edge of the phone" --output "C:\work\phone.json"
```

- `--reference`: a rectangle of known size in the image. `--reference-mm`: its two sides.
- `--length "name: one end | other end"`: can be repeated.
- Only things lying on the same flat surface as the reference are measured correctly.
- Output: `lengths` in mm, `not_found`, `overlay_path`.

## Step 3: check the result

1. If `overlay_path` is in the output, look at it with `analyze_image`. The lines must lie on the edges of the object.
2. If `match` is `poor` (the script has already asked twice by itself; follow `next_step`), or the lines are off, run it again with a clearer `--object` / `--mark` and `--ask-again`.
   If it is still poor, stop: show the user the overlay and `images_not_used`, and ask for new images as `next_step` says.
   No CAD model can be made from a `poor` result. "does not fit" in `error_percent` means that the shape was not found in that image.
3. If `scale` starts with `unknown`, the ratios are right but the size is not. Ask the user for ONE real length,
   then run the same command again with `--width-mm` or `--known` (quick, the LLM is not asked again).
   If the user cannot measure it and something of known length is on the desk, use `--reference`.

## When a detail could not be measured

Make a picture with a grid and look at it with `analyze_image`:

```bash
python grid_image.py 2 --measurement "C:\work\adapter.json" --face top --output "C:\work\grid.png"
```

- `2` is the image number. With `--face`, the face is shown from the front with a grid in mm. Without `--face`, the image is
  shown with a grid in image pixels. A plain image path works too: `python grid_image.py "C:\work\1.jpg" --output "C:\work\grid.png"`
  (`--region LEFT TOP RIGHT BOTTOM` enlarges a part).
- Use it to see what is there and where, and to show the user. The numbers are in the white margin (long numbers above and below are
  turned 90 degrees, read them from bottom to top); `step` (`horizontal` and `vertical`, they can differ) in the output is
  the distance between two lines. Values read from the grid are estimates: read them in 2 or more images and compare.
- Image pixels become mm with `locate_points.py`. Give the same point in 2 or more images, or 1 image and the plane it is on
  (`top`, `front`, `rear`, `left`, `right`, `desk`, `center`, or like `z=5`):

```bash
python locate_points.py "C:\work\adapter.json" --point a 1 1530 1320 --point a 3 2170 1450
python locate_points.py "C:\work\adapter.json" --point a 1 1530 1320 --plane top
```

Report the dimensions with `plus_minus`, and say which images were not used.
