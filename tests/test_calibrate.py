"""Run with: python3 -m unittest discover tests"""
import random
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import calibrate_q25_adb as cal

SPAN = 2493.0
ACTIVE = (0.980, -0.007, 17.751, 0.020, 0.984, 10.291)


def synthetic(panel, scatter=3):
    rng = random.Random(7)
    return [(x, y, panel(x, y)[0] + rng.gauss(0, scatter), panel(x, y)[1] + rng.gauss(0, scatter))
            for _ in range(3) for x, y in cal.TARGETS]


class Decide(unittest.TestCase):
    def test_real_sessions_keep_the_preset(self):
        rows = [list(map(float, l.split(","))) for l in (HERE / "q25_touch_taps.csv").read_text().splitlines()
                if not l.startswith("#")]
        for session, none, preset, active in ((1, 17.5, 16.6, 19.8), (2, 20.1, 15.6, 17.6)):
            taps = [(x, y, rx * 720 / SPAN, ry * 720 / SPAN) for s, x, y, rx, ry in rows if s == session]
            choice, matrix, px = cal.decide(taps, ACTIVE, SPAN, SPAN)
            self.assertEqual((choice, matrix), ("preset", cal.Q25_PRESET))
            for got, want in ((px["none"], none), (px["preset"], preset), (px["current"], active)):
                self.assertAlmostEqual(got, want, delta=0.06)

    def test_finds_the_right_correction(self):
        choice, m, _ = cal.decide(synthetic(lambda x, y: (x - 25, y + 20)), ACTIVE, SPAN, SPAN)
        self.assertEqual((choice, m[0], m[4]), ("new", 1.0, 1.0))
        choice, m, _ = cal.decide(synthetic(lambda x, y: (x * 1.06 - 40, y * 0.95 + 30)), ACTIVE, SPAN, SPAN)
        self.assertEqual(choice, "new")
        self.assertAlmostEqual(m[0], 1 / 1.06, delta=0.02)
        self.assertEqual(cal.decide(synthetic(lambda x, y: (x, y)), ACTIVE, SPAN, SPAN)[0], "none")


class Touches(unittest.TestCase):
    def test_clean_tap_counts_and_a_slide_is_asked_again(self):
        s = cal.Session(SPAN, SPAN)
        s.started = True

        def tap(slide):
            x, y = (v * SPAN / 720 for v in s.order[len(s.taps)])
            ev = lambda t, c, v: f"[ {t}] EV_X {c} {v}"
            pos = lambda t, dx: [ev(t, "ABS_MT_POSITION_X", f"{int(x + dx):08x}"),
                                 ev(t, "ABS_MT_POSITION_Y", f"{int(y):08x}"), ev(t, "SYN_REPORT", "0")]
            cal.read_touches([ev(1.0, "BTN_TOUCH", "DOWN"), *pos(1.0, 0), *pos(1.1, slide), ev(1.1, "BTN_TOUCH", "UP")], s)

        tap(200)
        self.assertEqual((len(s.taps), s.again), (0, True))
        while not s.done:
            tap(0)
        self.assertEqual(len(s.taps), 48)
        self.assertTrue(s.state()["done"])


if __name__ == "__main__":
    unittest.main()
