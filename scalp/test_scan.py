import random
import unittest
from unittest.mock import patch
import scan


def sample(side=1):
    rng = random.Random(0)
    price = 100
    bars = []
    for i in range(168):
        bars.append(dict(t=i*scan.MIN, o=price-side*.01, h=price+.2,
                         l=price-.2, c=price, v=22 if i==167 else 10))
        price += side*rng.gauss(-.08 if i<150 else .08, .18)
    return bars


END = 168*scan.MIN


def book(mid, width=.01):
    return dict(time=END, levels=[[dict(px=mid+d*width/2, sz=300)] for d in (-1,1)])


class Scanner(unittest.TestCase):
    def test_both_sides(self):
        for side in (1,-1):
            x = scan.signal("TEST",sample(side),END)
            self.assertEqual(x["side"],side)
            self.assertAlmostEqual(x["rsi"],62.506 if side==1 else 37.494,places=3)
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
        for b in (book(x["price"],.1),book(x["fast"]-.05),book(x["price"]+2),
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
