"""python -m unittest tests.test_tracked_fit
The tracked screen with an airline logo beside it leaves 94 px: on the wall 'left the gate 9:25 AM' came out as '9:25...' and the big word's g ran into it."""
import datetime, unittest

from PIL import Image

from app import scenes
from app.draw import Canvas, W, font

BASE = datetime.datetime.combine(datetime.date.today(), datetime.time(12)).timestamp()
ORD = {"code": "ORD", "city": "Chicago"}
BDL = {"code": "BDL", "city": "Hartford"}


class Logo:
    def fit(self, *a): return Image.new("RGBA", (28, 26), (200, 0, 0, 255))


class Fit(unittest.TestCase):
    def test_logo_shows_the_same_words(self):
        for kw in (dict(departs=BASE - 120, taxi=True), dict(part=.4, lands=BASE + 5400, near="Winston-Salem, NC"), dict(part=.4, lands=BASE + 5400, late=25, to_gate="B16", belt="3"), dict(status="landed", lands=BASE - 600, to_gate="B6"),
                   dict(departs=BASE + 2400, late=25, gate="H11"), dict(departs=BASE + 3 * 86400, live=False), dict(departs=BASE - 120)):
            with self.subTest(kw):
                said = []
                class Spy(Canvas):
                    def text(self, x, y, text, name=None, *a, **k):
                        w = super().text(x, y, text, name, *a, **k) if name else super().text(x, y, text, **k)
                        said.append((x - w if "r" in a else x, y, text, name, w)); return w
                scenes.draw("tracked", Spy(), 0, {"who": "Test", "number": "AA3678", "logo": "airline:AAL", "from": ORD, "to": BDL, "now": BASE, "live": True, **kw}, Logo())
                for x, y, text, name, w in said:
                    self.assertFalse(text.endswith("..."), text); self.assertLessEqual(x + w, W, text)
                big = next(t for t in said if t[1] == scenes.BIG_Y); small = [t for t in said if t[1] == scenes.SUB_Y]
                if small:
                    m, pad, top, _ = font(big[3]).mask(big[2]); n, _, top2, _ = font(small[0][3]).mask(small[0][2])
                    self.assertLessEqual(scenes.BIG_Y - top + m.getbbox()[3], scenes.SUB_Y - top2 + n.getbbox()[1], "big word's tail reaches the small line")


if __name__ == "__main__":
    unittest.main()
