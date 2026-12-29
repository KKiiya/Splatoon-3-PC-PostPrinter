# Splatoon 3 PC Post Printer

`dibujar_splatoon.py` draws a 320x120, 1-bit (black ink on white) image into the Splatoon 3 post editor running in Ryujinx on Windows or Linux/X11.

It does not use controller input, D-pad macros, or custom firmware. It drives Ryujinx's mouse-as-touchscreen, captures the screen, reads the drawn canvas back from the screenshot, and keeps drawing and erasing until the canvas matches the input image.

The output is strictly monochrome: each pixel is either ink or blank. There are no actual gray pixels on the canvas. To keep color and grayscale images readable, the script converts them to perceptual lightness and dithers them into ink-density patterns, so different colors, shadows, and midtones remain separated as different black/white textures. Pure black-and-white images skip dithering and stay pixel-exact.

![calibration.png](calibration.png)

## Repository contents

| File | Purpose |
| --- | --- |
| `dibujar_splatoon.py` | Main program. Contains perceptual image conversion and dithering, Windows and Linux/X11 backends, canvas detection, stroke planner, screen readback, and correction loop. |
| `requirements.txt` | Python dependencies with platform markers (`mss` and `pywin32` on Windows, `python-xlib` on Linux) plus notes for Linux system packages. |
| `calibration.png` | 320x120 1-bit calibration and smoke-test pattern. It is a sample input for checking that the setup and geometry work; the script does not load it automatically. Because it is pure black/white, dithering leaves it unchanged. |
| `.gitignore` | Ignores Python bytecode, virtual environments, and `canvas_readback.png`. |

## How it works

1. **Image to 1-bit mask.** The input image is flattened over white, resized to 320x120 with Lanczos scaling if needed, converted from sRGB to perceptual lightness (CIE L*), lightly sharpened, and dithered to a 120x320 boolean grid where `True` means ink. Dark and light source areas stay solid ink/blank, while midtones and colors become black/white pixel patterns whose ink density follows lightness. Pure black-and-white images bypass dithering and keep their exact pixels. The default method is Floyd–Steinberg; see [Image conversion and dithering](#image-conversion-and-dithering).
2. **Window and canvas detection.** The script finds the Ryujinx window, brings it to the foreground, and takes a screenshot. It locates the white post canvas inside the capture and computes small scale and offset corrections against the calibrated 1920x1080 reference layout.
3. **Stroke planning.** Each row is split into horizontal runs of consecutive ink cells. A single-cell run becomes a mouse click (tap); a run of two or more cells becomes a press-drag-release stroke from the first cell to the last. Only the small 1-cell pen and small 1-cell eraser are used.
4. **Drawing.** The script presses the in-game Clear button, selects the small eraser, taps a blank cell so the touch cursor ring sits at a known point, and confirms the canvas is blank. It then erases extra ink and draws missing ink using the small eraser and pen.
5. **Readback.** After each pass it moves the mouse to a neutral point, captures the screen again, and converts every screen cell back to ink/blank by sampling its pixels. The gray touch-cursor ring left at the last touch point is masked out, and the partially covered bottom rows are handled specially.
6. **Correction rounds.** Missing cells are drawn and extra cells are erased, then the canvas is captured and compared again. This repeats until there are zero missing and zero extra cells, or until the round limit is reached (`--rounds`, default 6).

## Requirements

### Tested environment

- **OS:** Windows and Linux/X11. Linux support is implemented but has not been tested on a Linux machine yet.
- **Emulator/game:** Ryujinx 1.1.9 with Splatoon 3 v12.0.1, tested on Windows at 30 FPS.
- **Display:** a 1920x1080 primary monitor with the Ryujinx window maximized. The script compensates for small window shifts and scale differences; a substantially different layout requires adjusting the geometry constants in `dibujar_splatoon.py`.
- **Ryujinx input setup:** the mouse must act as the touchscreen. In Ryujinx's portable `Config.json`, `enable_mouse` is `false` so the mouse is not captured as a controller and clicks act as touch input on the game screen.
- **Game state:** Splatoon 3 must be in the post editor with the canvas and the pen/eraser tool row visible.
- **Focus and mouse:** the Ryujinx window must not be minimized, and it must stay in the foreground while drawing. Do not move the mouse, switch windows, or press keys while the script is running.

### Python dependencies

Install with:

```bash
pip install -r requirements.txt
```

| Package | Platform | Used for |
| --- | --- | --- |
| `pillow` | Windows and Linux | Loading input images, screenshots, and saving readbacks. |
| `numpy` | Windows and Linux | Mask operations, geometry, and pixel analysis. |
| `mss` | Windows | Fast screenshot capture of the primary monitor. |
| `pywin32` | Windows | Window discovery, focus, geometry, and mouse input. |
| `python-xlib` | Linux | X11 display access, screen capture, and XTEST mouse input. |

On Linux, install `xdotool` as a system package (it is not a Python package). `i3-msg` is optional and is used automatically when available.

```bash
# Debian/Ubuntu example
sudo apt install xdotool

# Arch example
sudo pacman -S xdotool
```

### Platform requirements

- **Windows:** Python 3 with the packages above. Run inside a normal desktop session.
- **Linux:** an X11 session with `DISPLAY` set. Wayland is not supported. Install `xdotool`; `i3-msg` is optional. Run the script inside the X11 session where Ryujinx is displayed.
- **macOS:** not supported.

## Installation

### Windows

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Linux/X11

```bash
sudo apt install xdotool   # or your distribution's package
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Make sure you launch the script from an X11 session, not a Wayland session.

## Quick start

1. Open Ryujinx and launch Splatoon 3.
2. Enter the post editor so the white canvas and the pen/eraser buttons are visible.
3. Maximize Ryujinx on the 1920x1080 primary monitor and leave it visible. Remove or dismiss overlays that could cover the canvas or tool bar.
4. Check the image preview locally (this does not touch Ryujinx):

   ```bash
   python dibujar_splatoon.py calibration.png --preview
   ```

   To save the processed 1-bit image as a PNG for inspection before drawing, add `--save-mask mask_preview.png`.

5. Draw it:

   ```bash
   python dibujar_splatoon.py calibration.png
   ```

   The script asks `Draw now? [y/N]:`; type `y` and press Enter. It then brings Ryujinx to the foreground, clears the canvas, draws, reads the canvas back, and corrects any differences.

6. Verify the result without drawing anything new:

   ```bash
   python dibujar_splatoon.py calibration.png --verify-only
   ```

   Exit code `0` means the canvas matches the image exactly.

Replace `calibration.png` with your own 320x120 image when you are ready. The script leaves Ryujinx in the foreground when it finishes.

While drawing is in progress:

- Do not move the mouse or touch the keyboard. The script checks that the mouse has not moved more than 2 pixels and that Ryujinx still has focus.
- Pressing `Ctrl+C` stops safely and releases the left mouse button.
- If focus is lost, the mouse moves, the canvas is not where expected, or a tool cannot be selected, the script stops instead of continuing blindly.

## Command-line reference

```text
python dibujar_splatoon.py [options] [image]
```

`image` is the input PNG. It is optional only with `--verify-only` or `--diagnose`; those modes can inspect the current canvas without a target image.

| Option | Default | Description |
| --- | --- | --- |
| `--invert` | off | Treat light pixels as ink instead of dark pixels. |
| `--threshold N` | `128` | Grayscale threshold from 0 to 255. In `--dither none`, pixels darker than this are ink. In dither modes it sets the midpoint of the tone curve: higher values put more ink on the canvas, lower values leave it lighter. With `--invert`, lighter pixels are ink. |
| `--dither MODE` | `floyd` | How color/grayscale tones are converted to 1-bit ink: `floyd` (best fidelity, default), `atkinson` (cleaner and fewer strokes), `bayer` (ordered crosshatch pattern), or `none` (plain hard threshold with no dithering). Ignored for pure black/white images, which always stay exact. |
| `--preview` | off | Print an 80x30 ASCII density preview of the final 1-bit mask (after dithering, 4x4 pixel blocks, denser symbols mean more ink) and exit without opening Ryujinx. Requires an image. |
| `--save-mask PATH` | off | Save the processed 320x120 1-bit mask as a PNG (black ink on white) and exit without opening Ryujinx. Requires an image; can be combined with `--preview`. |
| `--no-draw` | off | Read the current canvas and print how many missing/extra strokes would be needed plus an estimated drawing time, without sending clicks or strokes. It still focuses Ryujinx and captures the screen. |
| `--verify-only` | off | Read the current canvas and compare it with the image. Exits `0` if they match and `1` if they do not. Does not draw. |
| `--diagnose` | off | Print detected window geometry, canvas position/scale, cursor ring, selected tool's yellow outline, current ink cell count, and the difference from the image. Does not draw. |
| `--rounds N` | `6` | Maximum number of capture/draw/correct rounds. |
| `--slow` | off | Use longer mouse delays. Useful if the game runs below normal speed. |
| `--yes` | off | Skip the `Draw now? [y/N]` confirmation. |
| `--no-clear` | off | Do not press Clear before drawing. The script tries to detect the existing cursor ring instead. |
| `--save-canvas PATH` | off | Save the current/final screen readback as a 320x120 PNG. Works with drawing and with `--diagnose`/`--verify-only`. |
| `--title REGEX` | OS-specific | Regex for the Ryujinx window title. Windows defaults to `Ryujinx`; Linux/X11 defaults to `Ryujinx.*Splatoon 3` and falls back to `Ryujinx` if nothing matches. |

The `--title` regex is case-insensitive. On Windows, a visible matching window whose title contains `splatoon` is preferred over other matches. On Linux/X11, the largest matching window is chosen.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success, verification match, preview/diagnostic completed, or user cancelled. |
| `1` | General error, verification mismatch, or round limit reached with differences remaining. |
| `2` | Drawing stopped by a safety check, or invalid command-line arguments. |
| `130` | Interrupted by the user with `Ctrl+C`. |

### Examples

```bash
# Show the mask as ASCII; does not open Ryujinx
python dibujar_splatoon.py my-post.png --preview

# Save the processed 1-bit image locally without touching Ryujinx
python dibujar_splatoon.py my-post.png --save-mask mask_preview.png

# Invert a white-on-black image and use a custom tone midpoint
python dibujar_splatoon.py my-post.png --invert --threshold 110

# Cleaner dithering with fewer strokes
python dibujar_splatoon.py my-post.png --dither atkinson

# Ordered crosshatch pattern
python dibujar_splatoon.py my-post.png --dither bayer

# Exact old hard threshold, without dithering
python dibujar_splatoon.py my-post.png --dither none --threshold 128

# Draw without asking for confirmation
python dibujar_splatoon.py my-post.png --yes

# Draw slowly with more correction rounds
python dibujar_splatoon.py my-post.png --slow --rounds 10

# Inspect the current setup without drawing
python dibujar_splatoon.py calibration.png --diagnose

# Check the canvas and save the readback for inspection
python dibujar_splatoon.py my-post.png --verify-only --save-canvas canvas_readback.png

# Show the planned strokes against whatever is on the canvas now
python dibujar_splatoon.py my-post.png --no-draw

# Use a different window-title pattern on Linux/X11
python dibujar_splatoon.py my-post.png --title "Ryujinx.*Splatoon 3"
```

## The `calibration.png` test pattern

`calibration.png` is tracked in this repository as a ready-made smoke test for the printer. It is a 320x120, 1-bit PNG containing:

- a 1-pixel black border on all four edges;
- a diagonal line from the top-left corner to the bottom edge around column 119;
- a solid 40x20 black rectangle at columns 140-179 and rows 50-69.

It contains 1,794 ink cells and 375 horizontal runs. Because it is pure black-and-white it bypasses dithering and stays pixel-exact. Its structure exercises the awkward parts of the printer at once: canvas edges and corners, the partly covered bottom rows 118 and 119, single-cell taps along the diagonal, and long horizontal drags along the border and the filled rectangle.

It is a normal input file, not a file the script reads on its own. To use it:

```bash
# Local preview, no Ryujinx needed
python dibujar_splatoon.py calibration.png --preview

# Draw it on the canvas
python dibujar_splatoon.py calibration.png

# Verify that the canvas ended up matching it
python dibujar_splatoon.py calibration.png --verify-only
```

If `calibration.png` draws and verifies cleanly, the window, canvas detection, pen, eraser, readback, and correction loop are working together. If a first Linux/X11 run fails, see the Linux notes and troubleshooting below; small geometry or tool-outline tolerances may need retuning.

## Image conversion and dithering

### Input handling

- **Formats:** PNG is the intended input format; any image Pillow can open is accepted. Animated images use only the first frame.
- **Dimensions:** 320x120 is the native post canvas. Other sizes are resized to 320x120 with Lanczos scaling and a warning; the full image is stretched to fit, not cropped or padded.
- **Transparency:** RGBA, LA, and palette images are composited over a white background before conversion.
- **Pure black-and-white images:** if every pixel is already pure black or pure white, dithering is skipped entirely. Line art and `calibration.png` therefore stay pixel-exact in every dither mode. `--invert` swaps black and white, and `--threshold` acts as the original hard threshold on these images.
- **Row order and strokes:** rows are processed top to bottom. Within a row, each contiguous ink run is one stroke, so long horizontal runs are much faster to draw than isolated dither pixels.

### Perceptual lightness and color separation

Thresholding raw RGB or raw grayscale directly makes saturated colors collapse badly: for example, bright red, dark red, and black can all fall below 128 and merge into one solid black area. The new pipeline avoids that:

1. Convert sRGB channels to linear light, apply Rec.709 luminance weights (`0.2126 R + 0.7152 G + 0.0722 B`), and encode the result as CIE L* perceptual lightness (`0..1`).
2. Apply a mild unsharp mask to the lightness (`radius 1.0 px`, `60%`, `threshold 2` on an 8-bit scale) so outlines, eyes, and small details stay crisp before dithering.
3. Map lightness to an ink/blank tone: very dark source pixels (`L* < 0.06`) stay solid ink, very bright source pixels (`L* > 0.94`) stay solid blank, and intermediate tones become dither probabilities.
4. Dither the tone into black ink and white blank pixels.

This separates colors by perceived brightness rather than raw channel values: in a red illustration, the bright red hair becomes a lighter ink pattern than the dark red background, white skin stays mostly clear, and black outlines stay solid. The canvas is still 1-bit, so hue itself cannot be reproduced; different colors are represented by different ink densities and textures.

The tone-mapping and sharpening constants live at the top of the image section in `dibujar_splatoon.py`:

| Constant | Value | Meaning |
| --- | --- | --- |
| `UMBRAL_NEGRO_LSTAR` | `0.06` | Source pixels darker than this L* become solid ink. |
| `UMBRAL_BLANCO_LSTAR` | `0.94` | Source pixels brighter than this L* become solid blank. |
| `ENFOQUE_RADIO` | `1.0` | Unsharp-mask radius in pixels. |
| `ENFOQUE_PORCENTAJE` | `60` | Unsharp-mask strength in percent. |
| `ENFOQUE_UMBRAL` | `2` | Minimum 8-bit difference the unsharp mask will sharpen. |
| `BAYER_8` | 8x8 matrix | Ordered Bayer threshold matrix (`0..63`) for `--dither bayer`. |

### Tone curve, `--threshold`, and `--invert`

In dither modes, `--threshold N` is converted to its perceptual lightness `t = L*(gray N)` and becomes the midpoint of the tone curve:

- source lightness below `t` maps into the ink half (`0..0.5`);
- source lightness above `t` maps into the blank half (`0.5..1`);
- default `128` places the midpoint near the middle of the perceptual range;
- higher thresholds produce more ink (darker overall), lower thresholds produce less ink (lighter overall);
- `--invert` flips the final tone (`1 - tone`), so light pixels become ink and dark pixels become blank.

`--dither none` bypasses all of this and keeps the original behavior: Pillow grayscale `L`, `gray < threshold` for ink, or `gray >= threshold` when `--invert` is set.

### Dithering methods

| `--dither` | Method | Characteristics | Best for |
| --- | --- | --- | --- |
| `floyd` (default) | Serpentine Floyd–Steinberg error diffusion (`7/16`, `3/16`, `5/16`, `1/16`; error clamped to `0..1`) | Smoothest tonal transitions, finest detail, organic patterns; highest stroke count | Color illustrations and photos where fidelity matters most |
| `atkinson` | Atkinson error diffusion (`1/8` to six neighbours; 25% of the error is discarded) | Cleaner, lighter, more contrast, fewer runs and strokes | Crisp anime/flat-color art, or faster prints |
| `bayer` | Ordered 8x8 Bayer threshold matrix | Regular crosshatch/stipple pattern, no error diffusion | A uniform retro/ordered-dither look |
| `none` | Plain hard threshold on grayscale | No gray simulation; original behavior; fewest strokes | Already 1-bit line art or maximum speed |

### Effect on stroke count and print time

Dithering breaks flat gray and color regions into alternating ink/blank pixels, which creates far more horizontal runs than binary line art:

- `calibration.png` is pure black/white, so it remains 1,794 ink cells and 375 runs in every dither mode.
- A 998x472 color illustration resized to 320x120 gave about **9,685 runs** with default `floyd` (roughly 40 minutes at about 0.25 s per stroke, plus captures and corrections), or about **6,405 runs** with `atkinson` (roughly 27 minutes).
- The same image with `--dither none` needed only 429 runs, but most of the red artwork collapsed into a solid black blob — that was the original problem.

Use `--no-draw` against a live canvas or `--save-mask mask_preview.png` locally to inspect the result and stroke count before committing to a long print. `--dither atkinson` is the usual compromise when dithering is wanted with fewer strokes; `--dither bayer` produces the ordered pattern seen in classic 1-bit conversions.

## Geometry and calibration constants

The constants are at the top of `dibujar_splatoon.py`. They were measured for a 1920x1080 display with Ryujinx maximized and Splatoon 3 v12.0.1. `--diagnose` prints the detected values so you can compare them with these reference numbers.

| Constant | Value | Meaning |
| --- | --- | --- |
| `LIENZO_W`, `LIENZO_H` | `320`, `120` | Post canvas size in pixels. |
| `REF_LIENZO_X0`, `REF_LIENZO_Y0` | `310`, `290` | Reference top-left corner of the white canvas in the 1920x1080 screenshot. |
| `REF_LIENZO_ANCHO` | `1300` | Reference canvas width in screen pixels. |
| `LECT_L`, `LECT_SX` | `309.983`, `4.06402` | Readback grid origin and horizontal cell size in screen pixels. |
| `LECT_T`, `LECT_SY` | `289.816`, `4.06246` | Readback grid origin and vertical cell size in screen pixels. |
| `LECT_Y119`, `LECT_TINTA_Y119` | `774`, `88.0` | Special scanline for row 119 and its ink threshold. |
| `TOQUE_X0`, `TOQUE_Y0` | `310.65`, `289.62` | Reference touch origin for canvas cell `(0, 0)`. |
| `TOQUE_PX` | `4.0625` | Reference size of one canvas cell in screen pixels for touch mapping. |
| `BOTON_LIMPIAR` | `(238, 157)` | Reference screen position of the in-game Clear button. |
| `BARRA_Y` | `163` | Expected vertical center of the selected tool's yellow outline. |
| `HERRAMIENTAS` | see source | Reference click positions and expected outline centers for eraser/pen buttons. Only `eraser_s` and `pen_s` are currently used. |
| `RATON_NEUTRO` | `960, 14` | Mouse position outside the canvas used before captures. |
| `PERFIL_RAPIDO` / `PERFIL_LENTO` | see source | Delays for moving, pressing, dragging, tapping, and releasing, used by the normal and `--slow` profiles. |

### Touch mapping

A canvas cell `(row, col)` is mapped to a reference touch point:

```text
X(col) = TOQUE_X0 + (col + 0.5) * TOQUE_PX
Y(row) = TOQUE_Y0 + (row + 0.5) * TOQUE_PX
```

These reference coordinates are then adjusted by the canvas scale `k = detected_width / 1300` and offsets `dx = detected_x0 - 310`, `dy = detected_y0 - 290`.

### Canvas detection and tolerance

The script looks for the white canvas rectangle inside the screenshot and computes `k`, `dx`, and `dy`. It rejects unexpected layouts instead of drawing at the wrong place:

- canvas width must be between 1250 and 1350 screen pixels;
- canvas height must be between 460 and 500 screen pixels;
- `|k - 1|` must be at most `0.04`;
- `|dx|` and `|dy|` must be at most 40 pixels.

If Ryujinx's window layout, UI scale, or monitor resolution differs substantially, update `REF_LIENZO_*`, `LECT_*`, `TOQUE_*`, and the tool positions at the top of the script and check with `--diagnose`.

### Readback and the bottom rows

Each readback cell has a horizontal span based on `LECT_L + col * LECT_SX` and a vertical span based on `LECT_T + row * LECT_SY`. A cell is considered ink when more than half of its sampled pixels are dark enough.

Rows 118 and 119 are partly hidden behind the game's bottom bezel. Row 118 is still visible in the normal cell range near the bottom (up to screen y 772-773). Row 119 is read from the single visible scanline at `LECT_Y119` (y 774 in the reference layout), where blank background is around 96 and ink is around 72.

The gray touch-cursor ring left by the game at the last touch point is compensated so it is not mistaken for ink:

- during `--diagnose` and `--verify-only`, the script tries to detect the gray ring directly;
- during drawing, it tracks the last touch point it sent and masks the ring around that point;
- on row 119, gray ring pixels in the range 103-116 are ignored and the remaining pixels vote with threshold 88.

### Tool selection and clearing

When selecting a tool, the script clicks its button, moves the mouse to the neutral point, captures the screen, and checks for the yellow selection outline. It expects the outline center to be within 12 pixels horizontally of the chosen tool's expected center, within 10 pixels of `BARRA_Y`, between 100 and 125 pixels wide, and between 118 and 136 pixels tall. It retries once before stopping.

Before drawing (unless `--no-clear` is given), it presses Clear, selects the small eraser, taps a blank cell (row 60, column 160) to place the cursor ring predictably, and verifies that no ink cells remain.

## Platform backends

### Windows (`EntornoWindows`)

- Finds visible windows whose title matches the `--title` regex, ignoring console windows, and prefers titles containing `splatoon`.
- Enables DPI awareness, uses the Win32 window rectangle, and restores a minimized window before focusing it.
- Focuses Ryujinx with `SetForegroundWindow`, using the Alt-key focus trick when Windows blocks a normal foreground change.
- Moves the mouse with `SetCursorPos` and presses/releases the left button with `mouse_event`.
- Captures the primary monitor with `mss`.

### Linux/X11 (`EntornoX11`)

- Requires an X11 display (`DISPLAY`); it refuses to run without one and does not support Wayland.
- Uses `xdotool search --name` to find matching windows, falling back to `Ryujinx` when the default Linux title finds nothing, then picks the largest window.
- Reads window geometry with `xdotool getwindowgeometry --shell`.
- Checks focus through the `_NET_ACTIVE_WINDOW` root property.
- Attempts focus with `i3-msg -q "[id=...] focus"` first, then `xdotool windowactivate --sync` as a fallback.
- Sends mouse movement and button events through XTEST, reads the pointer with `root.query_pointer()`, and captures the X11 root window with `root.get_image(..., ZPixmap)` converted from BGRX to RGB.
- **Status:** ported from `dibujar_smm2.py` and exercised with mocked X11/xdotool calls, but not yet tested on a real Linux/X11 system. The first real run may need small adjustments to `TOQUE_*`, canvas tolerances, timing, or tool-outline checks.

## Performance

On the tested Windows setup (Ryujinx 1.1.9, Splatoon 3 v12.0.1, 30 FPS), each stroke takes roughly 0.25 seconds. As a reference point, a 620-run post was drawn and verified in about 2.5 minutes with zero corrections.

The exact time depends on the number of horizontal runs, game speed, and correction rounds. `calibration.png` has 375 runs, so expect roughly a minute and a half plus capture overhead. Dithered color or photo inputs have many more runs; see [Effect on stroke count and print time](#effect-on-stroke-count-and-print-time). `--slow` uses longer delays and takes longer.

## Troubleshooting

| Symptom / message | Likely cause and fix |
| --- | --- |
| `No open Ryujinx window found` | Ryujinx is closed or minimized, or its title does not match. Start the game, make the window visible, and try a custom `--title REGEX`. |
| `Missing Windows dependencies` | Run `pip install -r requirements.txt` in the environment used to launch the script. |
| `Missing Linux dependencies` | Install the Python packages and `xdotool`; make sure `python-xlib` installed into the same Python environment. |
| `Only X11 is supported (not Wayland)` | Log into an X11/Xorg session, or launch Ryujinx inside one, so `DISPLAY` is set. |
| `White canvas not found in the capture` | The game is not in the post editor, a dialog/menu covers the canvas, or Ryujinx is not maximized in the expected position. Open the post editor and close overlays. |
| `Unexpected canvas size` or `Canvas does not match the calibration` | The canvas layout differs from the 1920x1080 calibrated layout. Use a 1920x1080 primary display with Ryujinx maximized, check `--diagnose`, and retune the constants if needed. |
| `Could not select tool` | The tool row is hidden, the game is animating, or the UI layout differs. Keep the editor tool row visible and try `--slow`; on a different layout retune the tool positions/tolerances. |
| `Canvas was not blank after pressing Clear` | The Clear click did not register or something still covers the canvas. Refocus Ryujinx, close overlays, and rerun. |
| `Ryujinx lost focus` | Another window took focus during drawing. Leave Ryujinx in the foreground, do not use Alt+Tab, and rerun. |
| `The mouse moved while drawing` | The physical mouse or another program moved the pointer. Do not touch the mouse while the script runs. |
| `Out of rounds: missing ... extra ...` | Some cells still differ after the round limit. Try `--slow`, a larger `--rounds`, or inspect with `--diagnose --save-canvas canvas_readback.png`. |
| Drawing is offset by a cell or two | The window/canvas moved or the layout is slightly different. Check `--diagnose` geometry output and compare with the reference constants. |
| Colored or dark image turns into a mostly black blob | That is what plain hard thresholding does to saturated/dark colors. Keep the default `--dither floyd` (or try `atkinson`), and use `--save-mask mask_preview.png` to check the conversion locally. `--dither none` is the old threshold behavior. |
| `--threshold` seems to have less effect in dither modes | In dither modes it shifts the tone-curve midpoint rather than doing a hard cutoff. Use `--dither none` if you want a strict `gray < threshold` cutoff. |
| Dithering will take many strokes / a long time | Expected: gray simulation breaks flat areas into many runs. Run `--no-draw` to see the exact estimate, try `--dither atkinson` for roughly a third fewer runs, or use `--dither none`/`bayer` as needed. |
| Game runs slowly or strokes miss pixels | Use `--slow` to increase mouse timing delays, and check that the emulator is not dropping below its target frame rate. |

## Limitations

- Only Windows and Linux/X11 are supported. macOS and Wayland are not supported.
- Calibrated for Splatoon 3 v12.0.1 in Ryujinx 1.1.9 on a maximized 1920x1080 layout. Major UI/resolution changes require retuning the constants.
- The canvas is 1-bit monochrome. Grays and colors are simulated with black/white dither patterns; actual gray pixels and hue cannot be drawn.
- Dithering a color or photo input creates thousands of runs and can take tens of minutes to draw, compared with binary line art.
- The Ryujinx window must remain visible, unobstructed, and focused for the entire run.
- Linux/X11 support is untested on real Linux hardware and may need small timing or geometry adjustments on first use.
