# Zinwa Q25 Touchscreen Corner Calibration Fix

Reduces shifted touches, mainly at the screen edges, of the **Zinwa Q25** (`s2716b_ts` / Synaptics S2716B) using Android's native `TouchAffineTransformation` (`IInputManager.setTouchCalibrationForInputDevice`).

- **Instant live apply** — no reboot required
- **Zero daemon & zero kernel patches** — no background service, no Xposed/LSPosed hook, no custom `.ko`
- **Survives OTA / LineageOS nightly updates** — stored natively by Android in `/data/system/input-manager-state.xml`
- **Cleanly reversible** — toggling off or uninstalling restores exact stock identity (`1, 0, 0, 0, 1, 0`)

---

## Root Cause (Hardware & Android Analysis)

1. **Asymmetric hardware clipping & digitizer offset (`F12 Ctrl8`)**:
   - Reading the Synaptics S2716B controller's `F12 Ctrl8` register (`0x13`) reports `max_x=2492, max_y=2492, num_rx=28, num_tx=7` with asymmetric TX clipping: **`tx_clip_lo=38` vs `tx_clip_hi=14`** (`rx_clip_lo=0, rx_clip_hi=0`).
   - Across a 9-point `720×720` pixel calibration grid (`1 mm ≈ 11.61 px`), taps land systematically shifted **~14–20 px right** and **~6–10 px up**:

   | Target `(x, y)` | Raw `(rx, ry)` | Measured `(px)` | Error `(dx, dy)` |
   |---|---|---|---|
   | `(40, 40)` Top-Left | `(192, 138)` | `(55.5, 39.9)` | **`+15.5 px` right**, `-0.1 px` |
   | `(360, 40)` Top-Center | `(1268, 102)` | `(366.2, 29.5)` | `+6.2 px` right, **`-10.5 px` up** |
   | `(680, 40)` Top-Right | `(2492→2419, 102)` | `(719.7→698.6, 29.5)` | **`+39.7→+18.6 px` right**, **`-10.5 px` up** |
   | `(40, 360)` Mid-Left | `(211, 1226)` | `(60.9, 354.1)` | **`+20.9 px` right**, `-5.9 px` up |
   | `(360, 360)` Center | `(1289, 1242)` | `(372.3, 358.7)` | `+12.3 px` right, `-1.3 px` |
   | `(680, 360)` Mid-Right | `(2407, 1260)` | `(695.2, 363.9)` | `+15.2 px` right, `+3.9 px` |
   | `(40, 680)` Bottom-Left | `(174, 2330)` | `(50.3, 672.9)` | `+10.3 px` right, `-7.1 px` up |
   | `(360, 680)` Bottom-Center | `(1318, 2329)` | `(380.6, 672.6)` | `+20.6 px` right, `-7.4 px` up |
   | `(680, 680)` Bottom-Right | `(2351, 2349)` | `(679.0, 678.4)` | `-1.0 px`, `-1.6 px` |

2. **Collision with top & right system overlays**:
   - The upward `-10.5 px` shift pushes top-row touches (`y ≈ 40 px`) into `StatusBar` (`y = 0..34`).
   - On the top-right corner, the rightward shift pushes touches into edge gesture overlays (such as Q25 Toolbox's right gesture strip if set to 100% height).
   - Tip: if you use edge gesture strips, shortening the right strip height to ~65–70% centered keeps both right corners free.

3. **Why `one_euro_filter` defaults (`1000 / 1000`) are preserved**:
   - Both stock firmware and LineageOS (`android_kernel_xelex_mt6789` change `517616`) rely on `one_euro_min_cutoff=1000` and `one_euro_deadzone=1000` in `mtk_touchscreen_hodafonehw.ko` to suppress stationary-finger coordinate jitter on the S2716B. Lowering `deadzone` introduces visible pointer jitter, so this fix leaves the kernel driver's filter untouched.

### Calibration Result (2D Affine Fit)

```text
x_raw' =  1.00898 * x_raw + 0.00552 * y_raw - 62.33
y_raw' = -0.00250 * x_raw + 0.99698 * y_raw + 22.55
```

- **Error before calibration**: ~14–20 px systematic corner/edge shift (up to `21.9 px` / `1.89 mm` on mid/edge targets)
- **Residual RMS error after calibration**: **`7.71 px` (`0.66 mm`)**, max residual **`10.51 px`**

These figures come from nine single taps and are optimistic, because the error is measured on the same taps used for the fit. See the next section.

### What it can and cannot correct (measured 2026-12-27)

201 taps on one Q25 (one finger, two sessions, LineageOS 24), read with `getevent` before Android applies any matrix. Data in [`tests/q25_touch_taps.csv`](tests/q25_touch_taps.csv).

| Calibration | Average error (RMS) |
|---|---|
| None | 19.5 px |
| A custom matrix from the old 9-tap wizard | 18.7 px |
| **Preset** | **16.2 px** |

- About 11 px of that is the scatter of the finger itself.
- **The error is not affine.** Vertically it follows a wave of about 9 px that repeats roughly every 104 px (720/7; the controller reports 7 TX electrodes). Android only accepts an affine matrix, so no calibration here can remove it. The sampling cannot fully rule out a shorter period (52 or 26 px).
- At the left edge touches land 20 to 24 px too far right.
- Matrices fitted to one session looked better than the preset on that session and did worse on the other. That is why v1.1.0 keeps the same preset, and why the wizard asks a new calibration to win by at least 1 px on targets it was not fitted to.
- Other Q25 units have not been measured.

---

## Installation Options

### Option 1: Q25 Toolbox (Recommended)
Built directly into **Q25 Toolbox** under **System → Fixes → Touchscreen corner calibration**:
- One-tap toggle for the built-in **Q25 Preset**
- Fullscreen **calibration wizard** (from v5.0.1: 16 targets, three taps each) that compares the result with the preset, with live green crosshair verification

### Option 2: KernelSU / Magisk Module
1. Download `q25-touch-calibration-v1.1.0.zip` from [Releases](https://github.com/nozerorma/q25-touch-calibration/releases) (or build with `./scripts/build_ksu_module.sh`).
2. Flash in **KernelSU / KernelSU Next / APatch / Magisk**.
   - Applies immediately if flashed while booted; also ensures calibration on every boot via `service.sh`.
   - Tap the module **Action** button in KernelSU Manager to toggle live between calibrated and stock identity.
   - Edit `/data/adb/modules/q25_touch_calibration/calibration.conf` to customize the 6 coefficients (preserved across module upgrades).
   - Uninstalling the module cleanly restores stock identity.

### Option 3: Standalone ADB Python CLI
Requires Python 3 and `adb`. Measuring needs no root; applying does (`adb root`). Without it the script prints the values for `calibration.conf`. With several devices connected, set `ANDROID_SERIAL`.

```bash
# Inspect device descriptor, Binder transaction ID, and live matrix
python3 scripts/calibrate_q25_adb.py --status

# Apply the Q25 S2716B preset live
python3 scripts/calibrate_q25_adb.py --preset

# Measure in the phone's browser (16 targets x 3 taps) and apply the best calibration
python3 scripts/calibrate_q25_adb.py --calibrate

# Revert to stock uncalibrated identity
python3 scripts/calibrate_q25_adb.py --reset
```

---

## Tests

```bash
python3 -m unittest discover tests
```

## Building the KernelSU Module Zip

```bash
./scripts/build_ksu_module.sh
```

Compiles `ksu_module/src/TouchCalCli.java` into `ksu_module/touch_cal_cli.dex` using `javac` + Android SDK `d8` (so Binder transaction IDs are resolved dynamically from `/system/framework/framework.jar` across Android 12–17+) and packages `dist/q25-touch-calibration-v1.1.0.zip`.
