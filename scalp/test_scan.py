import random
import unittest
from unittest.mock import patch
import scan


def sample(side=1):
    rng = random.Random(0)
    price = 100
    bars = []
    for i in range(163):
        bars.append(dict(t=i*scan.MIN, o=price-side*.01, h=price+.2,
                         l=price-.2, c=price, v=22 if i==162 else 10))
        price += side*rng.gauss(-.08 if i<150 else .08, .18)
    return bars


END = 163*scan.MIN


def book(mid, width=.01):
    return dict(time=END, levels=[[dict(px=mid+d*width/2, sz=300)] for d in (-1,1)])


class Scanner(unittest.TestCase):
    def test_both_sides(self):
        for side in (1,-1):
            x = scan.signal("TEST",sample(side),END)
            self.assertEqual(x["side"],side)
            self.assertAlmostEqual(x["rsi"],56.4 if side==1 else 43.6,places=1)
            self.assertIn("TEST",scan.message(scan.check_book(x,book(x["price"]),END)))

    def test_unclosed_bar_ignored(self):
        bars = sample()
        self.assertEqual(scan.signal("X",bars,END),scan.signal("X",bars+[dict(t=END)],END))

    def test_bad_data(self):
        bars = sample()
        for bad in (bars[:-1],bars[:130]+bars[131:],bars[-80:],bars[:-1]+[dict(bars[-1],v=10)]):
            self.assertIsNone(scan.signal("X",bad,END))

    def test_execution_filters(self):
        x = scan.signal("X",sample(),END)
        for b in (book(x["price"],.1),book(x["price"]+2),
                  dict(book(x["price"]),time=0),dict(time=END,levels=[[],[]])):
            self.assertIsNone(scan.check_book(x,b,END))
        self.assertIsNone(scan.check_book(x,book(x["price"]),END+8*scan.MIN))

    def test_delivery(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        def api(kind,**kw):
            return sample() if kind=="candleSnapshot" else book(sample()[-1]["c"])
        with TemporaryDirectory() as td, patch.object(scan,"STATE",Path(td)/"alerts.json"), \
             patch.object(scan,"now",return_value=END), patch.object(scan,"info",side_effect=api), \
             patch.object(scan,"markets",return_value=(["A","B"],2)), patch.object(scan.time,"sleep"), \
             patch.object(scan,"telegram") as tg, patch.dict(scan.os.environ,{},clear=True):
            scan.main(False)
            scan.main(True)
            scan.main(True)
            self.assertEqual(sum(c.args[0]=="sendMessage" for c in tg.call_args_list),1)

    def test_price_cross_alone_is_silent(self):
        bars = sample()
        bars[-2]["c"] = 80
        bars[-1]["c"] = 90
        rows = scan.indicators([b["c"] for b in bars])
        self.assertLess(bars[-2]["c"], rows[-2][2])
        self.assertGreater(bars[-1]["c"], rows[-1][2])
        self.assertLess(rows[-1][1], 0)
        self.assertIsNone(scan.signal("X", bars, END))

    def test_strictly_prior_rsi(self):
        bars = sample()
        orig = scan.indicators([b["c"] for b in bars])
        for gap in (0, 1, 15, 16):
            rows = [(50, *r[1:]) for r in orig]
            rows[-1-gap] = (28, *rows[-1-gap][1:])
            with patch.object(scan,"indicators",return_value=rows):
                x = scan.signal("X",bars,END)
                self.assertEqual(bool(x), gap in (1,15))
                if x:
                    self.assertEqual(x["confirmed"]-x["rsi_time"],gap*scan.MIN)
                    self.assertEqual(x["rsi"],50)

    def test_cross_rsi_does_not_gate(self):
        for side in (1,-1):
            bars = sample(side)
            rows = scan.indicators([b["c"] for b in bars])
            for value in (18, 49, 50, 51, 82):
                rows[-1] = (value,*rows[-1][1:])
                with patch.object(scan,"indicators",return_value=rows):
                    x = scan.signal("X",bars,END)
                    self.assertEqual(x["confirmed"], END)
                    self.assertEqual(x["rsi_time"], END-10*scan.MIN)

    def test_volume_after_cross_cannot_trigger(self):
        bars=sample()
        bars[-1]["v"]=10
        bars.append(dict(bars[-1],t=END,v=40))
        self.assertIsNone(scan.signal("X",bars,END+scan.MIN))
