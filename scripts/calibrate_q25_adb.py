#!/usr/bin/env python3
"""
Zinwa Q25 (Synaptics S2716B / s2716b_ts) native Android TouchAffineTransformation
calibrator and diagnostic CLI over ADB.

Requires zero kernel patches or daemons: applies Android's built-in
TouchAffineTransformation directly via IInputManager.setTouchCalibrationForInputDevice,
persisting across reboots and OTA / LineageOS updates in /data/system/input-manager-state.xml.
"""

import argparse
import json
import math
import random
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from statistics import median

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
    return (cx[0], cx[1], cx[2], cy[0], cy[1], cy[2])


# Uneven spacing on purpose: the panel's vertical error repeats about every 104 px, and an even
# grid could always land on the same part of it.
TARGETS = [
    (20, 20), (262, 34), (455, 20), (700, 41),
    (20, 214), (233, 268), (498, 239), (700, 292),
    (33, 452), (286, 425), (441, 507), (687, 478),
    (20, 700), (219, 672), (484, 700), (700, 655),
]
PASSES = 3
PANEL = 720
MIN_GAIN_PX = 1.0  # smaller gains did not carry over between two sessions of one Q25
PORT = 8765


def error_px(matrix, p, span_x, span_y):
    """Distance from the target (tx, ty) to the measured point (mx, my) once corrected."""
    tx, ty, mx, my = p
    a, b, c, d, e, f = matrix
    rx, ry = mx * span_x / PANEL, my * span_y / PANEL
    return math.hypot((a * rx + b * ry + c) * PANEL / span_x - tx, (d * rx + e * ry + f) * PANEL / span_y - ty)


def rms(values):
    return math.sqrt(sum(v * v for v in values) / len(values))


def decide(taps, current, span_x, span_y):
    """Compare no calibration, the preset, the one in use and a new fit.

    Taps are reduced to their median per target. The new fit is scored on targets it did not use,
    and has to win by MIN_GAIN_PX. Returns (choice, matrix, {option: error in px}).
    """
    groups = {}
    for tx, ty, mx, my in taps:
        groups.setdefault((tx, ty), []).append((mx, my))
    pts = [(*t, median(x for x, _ in g), median(y for _, y in g)) for t, g in groups.items()]
    if len(pts) < 6:
        raise RuntimeError("Not enough targets")

    def offset(ps):
        return (1.0, 0.0, sum(p[0] - p[2] for p in ps) / len(ps) * span_x / PANEL,
                0.0, 1.0, sum(p[1] - p[3] for p in ps) / len(ps) * span_y / PANEL)

    def affine(ps):
        return solve_affine(ps, PANEL, PANEL, span_x, span_y)

    def held_out(fit):
        return rms([error_px(fit(pts[:i] + pts[i + 1:]), p, span_x, span_y) for i, p in enumerate(pts)])

    off, aff = held_out(offset), held_out(affine)
    new_fit, new_px = (affine, aff) if aff < off - MIN_GAIN_PX else (offset, off)
    known = {"none": IDENTITY, "preset": Q25_PRESET, "current": tuple(current)}
    scores = {k: rms([error_px(m, p, span_x, span_y) for p in pts]) for k, m in known.items()}
    best = min(known, key=scores.get)
    scores["new"] = new_px
    if new_px < scores[best] - MIN_GAIN_PX:
        return "new", new_fit(pts), scores
    return best, known[best], scores


PAGE = b"""<!doctype html><meta name=viewport content="width=device-width,user-scalable=no">
<style>html,body{margin:0;height:100%;background:#000;overflow:hidden;touch-action:none}
canvas{position:fixed;inset:0;width:100vw;height:100vh}button{position:fixed;left:25%;top:40%;width:50%;height:20%;font-size:20px}</style>
<canvas id=c></canvas><button id=b>Start</button><script>
let c=document.getElementById('c'),g=c.getContext('2d'),px=v=>Math.round(v*devicePixelRatio);
function draw(s){let W=c.width=px(innerWidth),H=c.height=px(innerHeight);g.fillStyle='#ccc';g.font='24px sans-serif';g.textAlign='center';
 if(s.done){g.fillText('Done. Results are on the computer.',W/2,H/2);return}
 let x=s.x,y=s.y;g.fillText(s.i+' / '+s.n+(s.again?'  tap again':''),W/2,y>300&&y<420?H/2-90:H/2);
 g.strokeStyle='#fff';g.lineWidth=2;g.beginPath();g.moveTo(x-28,y);g.lineTo(x+28,y);g.moveTo(x,y-28);g.lineTo(x,y+28);g.stroke();
 g.fillStyle='#fd0';g.beginPath();g.arc(x,y,5,0,7);g.fill()}
async function loop(){let v=-1;for(;;){try{let s=await(await fetch('/next')).json();if(s.v!=v){v=s.v;draw(s)}if(s.done)return}catch(e){}
 await new Promise(r=>setTimeout(r,60))}}
document.getElementById('b').onclick=async e=>{e.target.remove();try{await document.documentElement.requestFullscreen()}catch(_){}
 await new Promise(r=>setTimeout(r,1500));await fetch('/start?'+px(innerWidth)+'x'+px(innerHeight));loop()}
</script>"""


class Session:
    """Walks through the targets, in a new random order on each pass, as raw touches come in."""

    def __init__(self, span_x, span_y):
        self.span = span_x, span_y
        self.order = [t for _ in range(PASSES) for t in random.sample(TARGETS, len(TARGETS))]
        self.taps, self.again, self.started, self.size, self.version = [], False, False, None, 0

    @property
    def done(self):
        return len(self.taps) == len(self.order)

    def state(self):
        if self.done:
            return {"v": self.version, "done": True}
        x, y = self.order[len(self.taps)]
        return {"v": self.version, "x": x, "y": y, "i": len(self.taps) + 1, "n": len(self.order), "again": self.again}

    def touch(self, path):
        """path: [(time, raw x, raw y)] of one finished touch."""
        if not self.started or self.done or not path:
            return
        tx, ty = self.order[len(self.taps)]
        pts = [(x * PANEL / self.span[0], y * PANEL / self.span[1]) for _, x, y in path]
        mx, my = median(x for x, _ in pts), median(y for _, y in pts)
        self.again = (path[-1][0] - path[0][0] > 1.5 or math.hypot(mx - tx, my - ty) > 100
                      or any(math.dist(p, pts[0]) > 40 for p in pts))
        if not self.again:
            self.taps.append((tx, ty, mx, my))
        self.version += 1


def read_touches(stream, session):
    x = y = None
    down, path = False, []
    for line in stream:
        m = re.match(r"\[\s*([\d.]+)\]\s+(\S+)\s+(\S+)\s+(\S+)", line.strip())
        if not m:
            continue
        code, val = m[3], m[4]
        if code == "ABS_MT_POSITION_X":
            x = int(val, 16)
        elif code == "ABS_MT_POSITION_Y":
            y = int(val, 16)
        elif code == "BTN_TOUCH":
            if val == "UP" and down:
                session.touch(path)
            down, path = val == "DOWN", []
        elif code == "SYN_REPORT" and down and x is not None and y is not None:
            path.append((float(m[1]), x, y))


def run_calibrate():
    info = parse_dumpsys_input(adb_shell("dumpsys input"))
    if not info:
        raise RuntimeError(f"Device '{TARGET_DEVICE}' not found")
    span_x, span_y = info["raw_max_x"] + 1.0, info["raw_max_y"] + 1.0
    m_ev = re.search(r"\d+: " + TARGET_DEVICE + r"\b.*?Path: (/dev/input/event\d+)", adb_shell("dumpsys input"), re.S)
    if not m_ev:
        raise RuntimeError(f"Could not locate the input node of {TARGET_DEVICE}")

    session = Session(span_x, span_y)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body, kind = PAGE, "text/html"
            if self.path.startswith("/start"):
                session.size, session.started = self.path.split("?")[1], True
                body = b"{}"
            elif self.path == "/next":
                body, kind = json.dumps(session.state()).encode(), "application/json"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    adb("reverse", f"tcp:{PORT}", f"tcp:{PORT}")
    # getevent reads the digitizer upstream of Android's matrix, so the active calibration can stay on.
    events = subprocess.Popen(["adb", "shell", "-tt", f"getevent -lt {m_ev[1]}"], stdout=subprocess.PIPE, text=True)
    threading.Thread(target=read_touches, args=(events.stdout, session), daemon=True).start()
    try:
        adb_shell(f"am start -a android.intent.action.VIEW -d http://localhost:{PORT}/")
        print(f"Unlock the phone, press Start in its browser and tap the {len(session.order)} yellow dots. Ctrl+C cancels.")
        while not session.done:
            if events.poll() is not None:
                raise RuntimeError("The connection with the phone was lost")
            time.sleep(0.2)
        time.sleep(1)  # let the page show that it is over
    finally:
        events.kill()
        adb("reverse", "--remove", f"tcp:{PORT}", check=False)
        server.shutdown()
    if session.size != f"{PANEL}x{PANEL}":
        raise RuntimeError(f"The page was not full screen ({session.size}); targets were misplaced. Nothing was changed.")

    choice, matrix, scores = decide(session.taps, info["affine"], span_x, span_y)
    print("\nAverage error (the new fit is scored on targets it did not use):")
    for k in ("new", "preset", "current", "none"):
        print(f"  {k:8s}{scores[k]:5.1f} px{'  <- best' if k == choice else ''}")
    if choice != "new":
        print(f"The new calibration does not win by {MIN_GAIN_PX:g} px or more, so it is not worth keeping.")
    if choice == "current":
        print("The calibration in use stays.")
        return
    print("\nFor the module's calibration.conf:")
    for name, v in zip(("X_SCALE", "X_YMIX", "X_OFFSET", "Y_XMIX", "Y_SCALE", "Y_OFFSET"), matrix):
        print(f"{name}={v:.6g}")
    live = None
    try:
        live = apply_matrix(matrix, descriptor=info["descriptor"])
    except RuntimeError as e:
        print(f"\n{e}")
    if live and all(abs(a - b) < (0.5 if i in (2, 5) else 0.01) for i, (a, b) in enumerate(zip(live["affine"], matrix))):
        print("\nApplied.")
    else:
        print("\nNot applied: this needs root (adb root). Without it, copy the values above to calibration.conf.")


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
    g.add_argument("--calibrate", action="store_true", help="Measure the panel (16 targets x 3 taps) and apply the best calibration")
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
