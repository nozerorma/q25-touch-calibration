#!/usr/bin/env python3
"""
Zinwa Q25 (Synaptics S2716B / s2716b_ts) native Android TouchAffineTransformation
calibrator and diagnostic CLI over ADB.

Requires zero kernel patches or daemons: applies Android's built-in
TouchAffineTransformation directly via IInputManager.setTouchCalibrationForInputDevice,
persisting across reboots and OTA / LineageOS updates in /data/system/input-manager-state.xml.
"""

import argparse
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib

TARGET_DEVICE = "s2716b_ts"
STUB_DESCRIPTOR = "Landroid/hardware/input/IInputManager$Stub;"
TX_FIELD_NAME = "TRANSACTION_setTouchCalibrationForInputDevice"

Q25_PRESET = (1.00898, 0.00552, -62.33, -0.00250, 0.99698, 22.55)
IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)


def adb(*args, check=True, binary=False):
    cmd = ["adb", *args]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Command {' '.join(cmd)} failed ({res.returncode}): {err}")
    return res.stdout if binary else res.stdout.decode("utf-8", errors="replace")


def adb_shell(cmd, check=True):
    return adb("shell", cmd, check=check)


def parse_dumpsys_input(text):
    lines = text.splitlines()
    descriptor = None
    in_eh = False
    in_dev = False
    for raw in lines:
        s = raw.strip()
        if s.startswith("Event Hub State:"):
            in_eh = True
            in_dev = False
            continue
        if in_eh and s.startswith("Input Reader State"):
            break
        if not in_eh:
            continue
        if re.match(r"^\d+:\s+", s):
            in_dev = s.split(":", 1)[1].strip().startswith(TARGET_DEVICE)
            continue
        if in_dev and s.startswith("Descriptor:"):
            descriptor = s.split("Descriptor:", 1)[1].strip()
            break

    if not descriptor:
        return None

    in_ir = False
    in_reader_dev = False
    in_axes = False
    in_affine = False
    max_x = max_y = 2492
    affine = list(IDENTITY)

    for raw in lines:
        s = raw.strip()
        if s.startswith("Input Reader State"):
            in_ir = True
            continue
        if not in_ir:
            continue
        if s.startswith("UnwantedInteractionBlocker:") or s.startswith("Input Dispatcher State:"):
            break
        if s.startswith("Device ") and ":" in s:
            if in_reader_dev:
                break
            in_reader_dev = s.split(":", 1)[1].strip() == TARGET_DEVICE
            in_axes = in_affine = False
            continue
        if not in_reader_dev:
            continue

        if s == "Raw Touch Axes:":
            in_axes, in_affine = True, False
        elif s == "Affine Transformation:":
            in_affine, in_axes = True, False
        elif s.endswith(":"):
            in_axes = in_affine = False
        elif in_axes and s.startswith("X:"):
            m = re.search(r"max=(\d+)", s)
            if m:
                max_x = int(m.group(1))
        elif in_axes and s.startswith("Y:"):
            m = re.search(r"max=(\d+)", s)
            if m:
                max_y = int(m.group(1))
        elif in_affine and s.startswith("X scale:"):
            affine[0] = float(s.split(":", 1)[1])
        elif in_affine and s.startswith("X ymix:"):
            affine[1] = float(s.split(":", 1)[1])
        elif in_affine and s.startswith("X offset:"):
            affine[2] = float(s.split(":", 1)[1])
        elif in_affine and s.startswith("Y xmix:"):
            affine[3] = float(s.split(":", 1)[1])
        elif in_affine and s.startswith("Y scale:"):
            affine[4] = float(s.split(":", 1)[1])
        elif in_affine and s.startswith("Y offset:"):
            affine[5] = float(s.split(":", 1)[1])

    return {
        "descriptor": descriptor,
        "raw_max_x": max_x,
        "raw_max_y": max_y,
        "affine": tuple(affine),
    }


def _uleb128(buf, off):
    res, shift = 0, 0
    while True:
        b = buf[off]
        off += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, off
        shift += 7


def _parse_dex_tx(dex, stub_desc, field_name):
    if len(dex) < 112 or dex[:4] != b"dex\n":
        return None
    str_cnt, str_off, typ_cnt, typ_off, _, _, fld_cnt, fld_off, _, _, cls_cnt, cls_off = struct.unpack_from(
        "<IIIIIIIIIIII", dex, 56
    )

    def get_str(idx):
        o = struct.unpack_from("<I", dex, str_off + idx * 4)[0]
        _, p = _uleb128(dex, o)
        end = dex.find(b"\x00", p)
        return dex[p:end].decode("utf-8", errors="replace")

    def get_type(idx):
        return get_str(struct.unpack_from("<I", dex, typ_off + idx * 4)[0])

    def get_field_name(idx):
        return get_str(struct.unpack_from("<HHI", dex, fld_off + idx * 8)[2])

    def skip_val(pos):
        hdr = dex[pos]
        pos += 1
        vtype = hdr & 0x1F
        varg = hdr >> 5
        if vtype in (0x00, 0x02, 0x03, 0x04, 0x06):
            n = varg + 1
            val = int.from_bytes(dex[pos : pos + n], "little", signed=True)
            pos += n
            return pos, (val if vtype == 0x04 else None)
        if vtype in (0x10, 0x11, 0x17, 0x18, 0x19, 0x1A, 0x1B):
            return pos + varg + 1, None
        if vtype == 0x1C:
            cnt, pos = _uleb128(dex, pos)
            for _ in range(cnt):
                pos, _ = skip_val(pos)
            return pos, None
        if vtype == 0x1D:
            _, pos = _uleb128(dex, pos)
            cnt, pos = _uleb128(dex, pos)
            for _ in range(cnt):
                _, pos = _uleb128(dex, pos)
                pos, _ = skip_val(pos)
            return pos, None
        return pos, None

    for i in range(cls_cnt):
        base = cls_off + i * 32
        cidx, _, _, _, _, _, cdoff, svoff = struct.unpack_from("<IIIIIIII", dex, base)
        if get_type(cidx) != stub_desc:
            continue
        if cdoff <= 0 or svoff <= 0:
            return None
        p = cdoff
        sf_cnt, p = _uleb128(dex, p)
        _, p = _uleb128(dex, p)
        _, p = _uleb128(dex, p)
        _, p = _uleb128(dex, p)
        target_order = -1
        fidx = 0
        for sf in range(sf_cnt):
            diff, p = _uleb128(dex, p)
            _, p = _uleb128(dex, p)
            fidx += diff
            if get_field_name(fidx) == field_name:
                target_order = sf
                break
        if target_order < 0:
            return None
        vp = svoff
        arr_sz, vp = _uleb128(dex, vp)
        for idx in range(arr_sz):
            vp, val = skip_val(vp)
            if idx == target_order:
                return val
    return None


def resolve_tx_code():
    jar_bytes = adb("exec-out", "cat /system/framework/framework.jar", binary=True)
    with tempfile.NamedTemporaryFile(suffix=".jar") as tf:
        tf.write(jar_bytes)
        tf.flush()
        with zipfile.ZipFile(tf.name) as zf:
            for name in zf.namelist():
                if not name.endswith(".dex"):
                    continue
                code = _parse_dex_tx(zf.read(name), STUB_DESCRIPTOR, TX_FIELD_NAME)
                if code is not None:
                    return code
    raise RuntimeError(f"Could not resolve {TX_FIELD_NAME} from /system/framework/framework.jar")


def float_bits(val):
    return struct.unpack("<i", struct.pack("<f", float(val)))[0]


def apply_matrix(matrix, descriptor=None, tx_code=None):
    info = parse_dumpsys_input(adb_shell("dumpsys input"))
    if not info:
        raise RuntimeError(f"Input device '{TARGET_DEVICE}' not found in dumpsys input")
    desc = descriptor or info["descriptor"]
    tx = tx_code if tx_code is not None else resolve_tx_code()
    bits = [float_bits(v) for v in matrix]
    cmd = (
        f"for r in 0 1 2 3; do "
        f"service call input {tx} s16 '{desc}' i32 $r i32 1 "
        + " ".join(f"i32 {b}" for b in bits)
        + " || exit 1; done"
    )
    out = adb_shell(cmd)
    if "exception" in out.lower() or "error" in out.lower():
        raise RuntimeError(f"Binder call returned error:\n{out}")
    return parse_dumpsys_input(adb_shell("dumpsys input"))


def solve_affine(samples, w, h, span_x, span_y):
    def lstsq(A, b):
        m, k = len(A), len(A[0])
        ATA = [[sum(A[r][i] * A[r][j] for r in range(m)) for j in range(k)] for i in range(k)]
        ATb = [sum(A[r][i] * b[r] for r in range(m)) for i in range(k)]
        aug = [ATA[i] + [ATb[i]] for i in range(k)]
        for c in range(k):
            piv = max(range(c, k), key=lambda r: abs(aug[r][c]))
            aug[c], aug[piv] = aug[piv], aug[c]
            if abs(aug[c][c]) < 1e-12:
                raise RuntimeError("Degenerate calibration points (collinear)")
            for r in range(c + 1, k):
                fac = aug[r][c] / aug[c][c]
                for j in range(c, k + 1):
                    aug[r][j] -= fac * aug[c][j]
        x = [0.0] * k
        for r in range(k - 1, -1, -1):
            x[r] = (aug[r][k] - sum(aug[r][j] * x[j] for j in range(r + 1, k))) / aug[r][r]
        return x

    A = [[mx * span_x / w, my * span_y / h, 1.0] for (_, _, mx, my) in samples]
    bx = [tx * span_x / w for (tx, _, _, _) in samples]
    by = [ty * span_y / h for (_, ty, _, _) in samples]
    cx = lstsq(A, bx)
    cy = lstsq(A, by)
    matrix = (cx[0], cx[1], cx[2], cy[0], cy[1], cy[2])

    errs_before = [math.hypot(mx - tx, my - ty) for (tx, ty, mx, my) in samples]
    errs_after = []
    for (tx, ty, mx, my), row in zip(samples, A):
        rx_cal = sum(c * v for c, v in zip(cx, row))
        ry_cal = sum(c * v for c, v in zip(cy, row))
        errs_after.append(math.hypot(rx_cal * w / span_x - tx, ry_cal * h / span_y - ty))

    rms_b = math.sqrt(sum(e * e for e in errs_before) / len(errs_before))
    rms_a = math.sqrt(sum(e * e for e in errs_after) / len(errs_after))
    return matrix, rms_b, rms_a, errs_before, errs_after


def generate_grid_png(path, w=720, h=720):
    buf = bytearray(w * h * 3)

    def set_px(x, y, r, g, b):
        if 0 <= x < w and 0 <= y < h:
            idx = (y * w + x) * 3
            buf[idx], buf[idx + 1], buf[idx + 2] = r, g, b

    for y in range(h):
        for x in range(w):
            if x == w // 2 or y == h // 2:
                set_px(x, y, 60, 60, 60)
            elif x % 60 == 0 or y % 60 == 0:
                set_px(x, y, 35, 35, 35)
    for x in range(w):
        set_px(x, 0, 0, 255, 0)
        set_px(x, h - 1, 0, 255, 0)
    for y in range(h):
        set_px(0, y, 0, 255, 0)
        set_px(w - 1, y, 0, 255, 0)

    font = {
        1: ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
        2: ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
        3: ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
        4: ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
        5: ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
        6: ["01110", "10000", "10000", "11110", "10001", "10001", "01110"],
        7: ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
        8: ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
        9: ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    }
    m = 40
    targets = [
        (1, m, m, +24, +24),
        (2, w // 2, m, +24, +24),
        (3, w - m, m, -44, +24),
        (4, m, h // 2, +24, -14),
        (5, w // 2, h // 2, +24, +14),
        (6, w - m, h // 2, -44, -14),
        (7, m, h - m, +24, -52),
        (8, w // 2, h - m, +24, -52),
        (9, w - m, h - m, -44, -52),
    ]
    for num, cx, cy, dox, doy in targets:
        for dy in range(-20, 21):
            for dx in range(-20, 21):
                if 17 * 17 <= dx * dx + dy * dy <= 19 * 19:
                    set_px(cx + dx, cy + dy, 255, 40, 40)
        for d in range(-22, 23):
            set_px(cx + d, cy, 255, 255, 255)
            set_px(cx, cy + d, 255, 255, 255)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                set_px(cx + dx, cy + dy, 255, 255, 0)
        for ry, row in enumerate(font[num]):
            for rx, ch in enumerate(row):
                if ch == "1":
                    for dy in range(4):
                        for dx in range(4):
                            set_px(cx + dox + rx * 4 + dx, cy + doy + ry * 4 + dy, 255, 255, 255)

    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(buf[y * w * 3 : (y + 1) * w * 3])

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(bytes(raw), 6)))
        f.write(chunk(b"IEND", b""))
    return [(tx, ty) for (_, tx, ty, _, _) in targets]


def run_calibrate(timeout_s=45):
    info = parse_dumpsys_input(adb_shell("dumpsys input"))
    if not info:
        raise RuntimeError(f"Device '{TARGET_DEVICE}' not found")
    tx_code = resolve_tx_code()
    prev_affine = info["affine"]
    span_x = float(info["raw_max_x"] + 1)
    span_y = float(info["raw_max_y"] + 1)

    wm_out = adb_shell("wm size")
    m_sz = re.search(r"(\d+)x(\d+)", wm_out)
    w, h = (int(m_sz.group(1)), int(m_sz.group(2))) if m_sz else (720, 720)

    ev_line = adb_shell(
        "awk '/N: Name=\"s2716b_ts\"/{f=1} f && /H: Handlers=/{print $0; exit}' /proc/bus/input/devices"
    )
    m_ev = re.search(r"(event\d+)", ev_line)
    if not m_ev:
        raise RuntimeError("Could not locate /dev/input/event* for s2716b_ts")
    ev_path = f"/dev/input/{m_ev.group(1)}"

    with tempfile.NamedTemporaryFile(suffix=".png") as tf:
        targets = generate_grid_png(tf.name, w, h)
        adb("push", tf.name, "/sdcard/Download/q25_cal_grid.png")

    adb_shell("am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file:///sdcard/Download/q25_cal_grid.png")
    time.sleep(1.0)
    q = adb_shell("content query --uri content://media/external/images/media --projection _id --where \"_display_name='q25_cal_grid.png'\"")
    m_id = re.search(r"_id=(\d+)", q)
    if m_id:
        adb_shell(
            f"am start -a android.intent.action.VIEW -d content://media/external/images/media/{m_id.group(1)} -t image/png -p org.lineageos.glimpse"
        )
        time.sleep(1.2)
        adb_shell(f"input tap {w // 2} {h // 2}")
        time.sleep(0.4)

    print("Resetting live calibration to identity for raw measurement...")
    apply_matrix(IDENTITY, descriptor=info["descriptor"], tx_code=tx_code)

    print(f"\nTap each yellow target 1 through 9 cleanly (recording {timeout_s}s on {ev_path})...")
    proc = subprocess.Popen(
        ["adb", "shell", f"timeout {timeout_s} getevent -lt {ev_path}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    taps = []
    cur = None
    cx = cy = None
    try:
        for line in proc.stdout:
            m = re.match(r"^\[\s*([\d.]+)\]\s+\S+\s+(\S+)\s+(\S+)", line.strip())
            if not m:
                continue
            _, code, val = float(m.group(1)), m.group(2), m.group(3)
            if code == "ABS_MT_POSITION_X":
                cx = int(val, 16)
            elif code == "ABS_MT_POSITION_Y":
                cy = int(val, 16)
            elif code == "BTN_TOUCH" and val == "DOWN":
                cur = []
            elif code == "BTN_TOUCH" and val == "UP":
                if cur:
                    taps.append(cur[-1])
                    print(f"  Captured tap {len(taps)}/9 -> raw=({cur[-1][0]}, {cur[-1][1]})")
                    if len(taps) >= 9:
                        proc.terminate()
                        break
                cur = None
            elif code == "SYN_REPORT" and cur is not None and cx is not None and cy is not None:
                cur.append((cx, cy))
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
        apply_matrix(prev_affine, descriptor=info["descriptor"], tx_code=tx_code)
        raise

    if len(taps) != 9:
        apply_matrix(prev_affine, descriptor=info["descriptor"], tx_code=tx_code)
        raise RuntimeError(f"Expected 9 taps, captured {len(taps)}; restored previous calibration.")

    samples = [
        (tx, ty, rx * w / span_x, ry * h / span_y)
        for (tx, ty), (rx, ry) in zip(targets, taps)
    ]
    matrix, rms_b, rms_a, eb, ea = solve_affine(samples, w, h, span_x, span_y)

    print("\n=== 9-Point Calibration Result ===")
    for i, ((tx, ty, mx, my), b, a) in enumerate(zip(samples, eb, ea), 1):
        print(f"  #{i} target=({tx:3d},{ty:3d}) meas=({mx:5.1f},{my:5.1f}) err_before={b:4.1f}px -> err_after={a:4.1f}px")
    print(f"RMS error: {rms_b:.2f} px -> {rms_a:.2f} px")
    print(f"Matrix:    {', '.join(f'{v:.6f}' for v in matrix)}")

    apply_matrix(matrix, descriptor=info["descriptor"], tx_code=tx_code)
    print("Applied live! (To use in KernelSU module, copy these values to calibration.conf.)")


def print_status():
    info = parse_dumpsys_input(adb_shell("dumpsys input"))
    if not info:
        print(f"Device '{TARGET_DEVICE}' not found.", file=sys.stderr)
        return 1
    tx = resolve_tx_code()
    xs, xym, xo, yxm, ys, yo = info["affine"]
    print(f"Device:     {TARGET_DEVICE}")
    print(f"Descriptor: {info['descriptor']}")
    print(f"Raw range:  0..{info['raw_max_x']} x 0..{info['raw_max_y']}")
    print(f"Binder tx:  {tx} ({TX_FIELD_NAME})")
    print(f"Affine:     x_scale={xs:.3f} x_ymix={xym:.3f} x_offset={xo:.3f} | y_xmix={yxm:.3f} y_scale={ys:.3f} y_offset={yo:.3f}")
    return 0


def main():
    p = argparse.ArgumentParser(description="Zinwa Q25 native touchscreen calibration CLI")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--status", action="store_true", help="Inspect s2716b_ts descriptor, raw range, tx code, and live affine matrix")
    g.add_argument("--preset", action="store_true", help="Apply measured Q25 S2716B preset calibration live")
    g.add_argument("--reset", action="store_true", help="Reset calibration to identity (stock uncalibrated)")
    g.add_argument("--apply", nargs=6, type=float, metavar=("XS", "XYM", "XO", "YXM", "YS", "YO"), help="Apply custom 6 affine floats live")
    g.add_argument("--calibrate", action="store_true", help="Run interactive 9-point calibration wizard over ADB")
    args = p.parse_args()

    if args.status:
        return print_status()
    if args.preset:
        res = apply_matrix(Q25_PRESET)
        print("Applied Q25 preset:", res["affine"])
        return 0
    if args.reset:
        res = apply_matrix(IDENTITY)
        print("Reset to identity:", res["affine"])
        return 0
    if args.apply:
        res = apply_matrix(tuple(args.apply))
        print("Applied custom matrix:", res["affine"])
        return 0
    if args.calibrate:
        run_calibrate()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
