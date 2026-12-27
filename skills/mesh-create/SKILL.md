---
name: mesh-create
description: Makes a 3D model (colored STL mesh) of a real object of any shape directly from photos or a video, such as a figurine, a tool, a toy, a hand-made or curved thing. One command does everything and compares the model with the photos (pass or fail). Use it when the user gives photos or a video and wants a 3D model, 3D data, a mesh or an STL of what is in them. Only when the user wants CAD data (STEP), exact dimensions or a box-shaped part to edit, use `image-measure` and `cad-create` instead.
license: MIT
metadata:
  author: ytakamoto
  version: "1.0"
---

# mesh-create

`create_mesh.py` makes one closed STL mesh from photos. Do not measure anything first and do not write your own code:
the script finds the cameras, cuts the object out and makes the shape by itself. A plan needs only 2 steps: run the script, then show the
result. The script also checks the mesh (`closed_solid`, `size_mm`, `image_check`), so never add a step that verifies it in another way.

## Step 1: run it

It takes 1 to 3 minutes. Start it with `run_script_background`.

```bash
python create_mesh.py "C:\work\1.jpg" "C:\work\2.jpg" "C:\work\3.jpg" "C:\work\4.jpg" --object "red carp figurine" --long-mm 80 --output "C:\work\carp.stl"
```

| Argument | Required | Description |
|---|---|---|
| images (positional) | Yes | 4 or more photos from different directions, or 1 video that moves around the object. Give all the photos the user gave |
| `--object` | Yes | What the object is, in a few English words: color and kind of the whole object. Look at 1 photo with `analyze_image` if you do not know |
| `--output` | Yes | Absolute path ending with `.stl`, in the folder `write_dir` that `check_work_dir_status` returns |
| `--long-mm` | No | Real length of the longer side of the object as it stands on the desk, seen from above |
| `--short-mm` | No | Real length of the shorter side, seen from above |
| `--height-mm` | No | Real height above the desk |

Give a size only if the user wrote it, or if it can be read on a ruler in a photo. Never estimate a size. One size is enough.

## Step 2: read the output

On success: one line of JSON on stdout, exit code 0. On failure: the reason on stderr, non-zero exit code. Do what the message says.

- `image_check`: the script has already compared the model with the photos. Do not run another check.
  - `pass`: only about `compared`. Tell the user everything in `not_compared`.
  - `fail`: tell the user that the model does not match, and why. Do not run it again with the same photos.
- `scale` starts with `UNKNOWN`: the shape is right, the size is not. Ask the user for one real length, then run Step 3.
- `warnings`: tell the user.
- To see the result, look at `output_path` of `image_check` with `analyze_image`: left is the photo with the outline of the model in red,
  right is the model. If the model is of the wrong thing (only a part, or another object), run it once more with a clearer `--object`
  and `--ask-again`.

Then show the STL file to the user with `show_cad_viewer` (`file_path` = `output_path`, no `code`), give `size_mm`, and say that it is an approximate shape made from photos.

## Step 3: change only the size

When the user tells you a real length later, give the STL file itself. It takes a second:

```bash
python create_mesh.py "C:\work\carp.stl" --long-mm 75 --output "C:\work\carp_75.stl"
```

## Limits to tell the user

- Sides that are not in any photo, and the bottom, are a guess. Dents and holes are approximate, and sharp edges become a little round.
- Shiny, transparent and very thin things often fail.
- Good photos: 6 to 8, all the way around the object from slightly above, including the back, not only from the side at desk level.
  The object fills half of the photo, and is not moved between the photos.
