---
name: insta360
description: Convert Insta360 360° camera files (.insp photos, .insv videos — tuned for the Insta360 X6) into standard equirectangular .jpg / .mp4 with 360 metadata, or extract JPG frames from a 360 video, using ffmpeg's v360 filter. Use when the user wants to convert, export, stitch, unwrap or open .insp/.insv files, turn Insta360 footage into MP4/JPG, prepare 360 photos/videos for YouTube, Facebook, Google Maps or a website, or pull still frames from an .insv. Triggers (pt-BR): "converter insv", "converter insp", "transformar vídeo 360 em mp4", "foto 360 em jpg", "Insta360".
---

# Insta360 → JPG / MP4

Script: `scripts/insta360.py` (Python 3 stdlib). Needs `ffmpeg`/`ffprobe`;
`exiftool` is optional but adds the 360 tags so viewers (YouTube, Facebook,
Google Photos, Pannellum…) open the file as 360.

```bash
S=.claude/skills/insta360/scripts/insta360.py
command -v ffmpeg >/dev/null || apt-get install -y ffmpeg
command -v exiftool >/dev/null || apt-get install -y libimage-exiftool-perl
```

## Commands

| Goal | Command |
|---|---|
| Inspect a file (streams, layout, config) | `python3 $S info FILE` |
| Photo `.insp` → equirect `.jpg` | `python3 $S photo FILE_OR_DIR... [-o OUTDIR]` |
| Video `.insv` → equirect `.mp4` | `python3 $S video FILE_OR_DIR... [-o OUTDIR] [--width 5760] [--codec h265]` |
| JPG frames from a video | `python3 $S frames FILE.insv --every 2 [-o DIR]` |
| Compare lens FOVs to calibrate | `python3 $S calibrate FILE [--fovs 190,193,196,199,202] [--at 5]` |
| Save calibration as default | `python3 $S config --fov 196 [--roll 180] [--yaw 90] [--swap on]` |
| Only rename/remux, no stitching | add `--raw` to `photo` / `video` |

Directories are searched recursively. Outputs go next to the input unless
`-o` is given; the `_00_` in Insta360 names is dropped (`VID_..._00_012.insv`
→ `VID_..._012.mp4`). Other video options: `--start`/`--duration` (seconds,
good for quick tests), `--crf` (default 18), `--preset`, `--interp`.

## Workflow

1. Ask where the files are. They must be on this machine (in the repo or
   uploaded). `.insv` files are large; for big batches suggest running the
   skill on the user's own computer.
2. `info` the first file to confirm the layout was detected. Supported:
   both lenses side by side in one stream, two video streams in one file,
   lenses stacked, or older `_00_` + `_10_` file pairs.
3. **Calibration.** `config.json` holds fov=195, roll=0, checked on real X6
   files (Dec 2026): seams line up for FOV 193–197 and break from ~199. If
   another camera is used, or seams look off, run `calibrate` on a photo or a video with
   detail near the lens edges, then open the resulting `_calibracao.jpg` with
   the Read tool. Pick the FOV where straight lines stay straight and objects
   crossing the two seams (at 25% and 75% of the width) line up without a
   break or duplicated strip. Narrow the range around the best value and
   repeat. Then check orientation in the same image:
   - upside down → `--roll 180`. This depends on how the camera was mounted
     (e.g. hanging from a car roof), so pass it per file instead of saving it
   - main subject not centred → `--yaw 90` / `-90` / `180`
   - front and back look swapped/mirrored → `--swap`
   Save with `config` so later runs use it, and tell the user the values.
4. Convert. For a long video, first do `--duration 10` and inspect a frame
   before the full run. 8K encoding is slow (expect several × real time).
5. Report output paths. For an 8K source suggest `--width 5760` (or 3840)
   if the video must play on phones/browsers; YouTube accepts 8K.

## Limits — tell the user when relevant

- This is a geometric stitch (ffmpeg `v360`). Insta360 Studio / the app gives
  better results: optical-flow seam blending, colour matching between lenses,
  FlowState stabilisation and horizon levelling from the gyro data. None of
  those are applied here, so seams may be visible on close objects and
  handheld video is not stabilised.
- No gyro data is used: a tilted camera gives a tilted/wavy horizon. A
  constant tilt can be partly corrected with `--pitch` / `--roll`.
- Memory: a 120 MP X6 photo needs ~4.3 GB with `linear` and ~14 GB with
  `lanczos`; the script falls back to `linear` automatically when RAM is short.
- `.dng` (RAW photos) is not handled; `.insp` only.
- `--raw` just renames/remuxes. The result is the two fisheye circles side by
  side, not a 360 image.
- Audio: the first audio track is kept (re-encoded to AAC). 360/ambisonic
  spatial audio is not preserved.
