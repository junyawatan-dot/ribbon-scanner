"""Read-only Hyperliquid 1m scanner. Python 3.11+, standard library only."""
import argparse
import json
import os
import statistics
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

MIN = 60_000
STATE = Path(".scalp-state/alerts.json")
VOLUME_FLOOR = 5_000_000
MAX_SPREAD = .0004
COOLDOWN = 30 * MIN
ET = ZoneInfo("America/Toronto")


def now():
    return int(time.time() * 1000)


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.load(response)


def info(kind, **kw):
    for attempt in range(3):
        try:
            return post("https://api.hyperliquid.xyz/info", dict(type=kind, **kw))
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def telegram(method, **kw):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    if not token or not chat:
        raise RuntimeError("Missing Telegram secrets")
    try:
        result = post(f"https://api.telegram.org/bot{token}/{method}",
                      dict(chat_id=chat, **kw))
        if result.get("ok"):
            return
    except Exception:
        pass
    raise RuntimeError(f"Telegram {method} failed. Check bot and chat access.") from None


def markets():
    dexes = [""] + [d["name"] for d in info("perpDexs") if d and d.get("name")]
    pool = {}
    for dex in dict.fromkeys(dexes):
        try:
            meta, ctx = info("metaAndAssetCtxs", dex=dex)
            for asset, data in zip(meta["universe"], ctx, strict=True):
                if asset.get("isDelisted"):
                    continue
                coin = asset["name"]
                if dex and ":" not in coin:
                    coin = dex + ":" + coin
                pool[coin] = float(data.get("dayNtlVlm") or 0)
        except (OSError, ValueError, KeyError, TypeError):
            if not dex:
                raise
            print(f"::warning::Unavailable perp DEX {dex}")
    return sorted((s for s in pool if pool[s] >= VOLUME_FLOOR),
                  key=pool.get, reverse=True), len(pool)


def indicators(prices):
    gain = loss = 0.

    rows = []
    for i, p in enumerate(prices):
        if i:
            diff = p-prices[i-1]
            n = min(i, 14)
            gain += (max(diff, 0)-gain)/n
            loss += (max(-diff, 0)-loss)/n
        rsi = 100*gain/(gain+loss) if gain+loss else 50
        short = statistics.fmean(prices[max(0, i-9):i+1])
        long = statistics.fmean(prices[max(0, i-33):i+1])
        rows.append((rsi, short-long, short, long))
    return rows


def signal(coin, candles, end):
    # API timestamps are bar opens. Exclude all live bars and stale/gapped feeds.
    bars = sorted((b for b in candles if b["t"]+MIN <= end), key=lambda b:b["t"])
    if len(bars) < 100 or any(b["t"] != end-i*MIN
                              for i, b in enumerate(reversed(bars[-80:]), 1)):
        return
    close = [float(b["c"]) for b in bars]
    vol = [float(b["v"]) for b in bars]
    ind = indicators(close)
    # Only a closed 10/34 SMA crossover creates an event.
    side = 1 if ind[-1][1] > 0 else -1
    confirm = next((i for i in range(len(bars)-1, len(bars)-7, -1)
                    if side*ind[i][1] > 0 >= side*ind[i-1][1]), None)
    if confirm is None or ind[-1][1] == 0:
        return
    # Freeze qualification at the crossover. RSI on that bar is display only.
    prior = range(confirm-15, confirm)
    hit = min(prior, key=lambda i: (side*ind[i][0], -i))
    extreme = ind[hit][0]
    if side*(50-extreme) < 20:
        return
    rsi, _, fast, slow = ind[confirm]
    base = statistics.median(vol[confirm-22:confirm-2])
    if base <= 0:
        return
    burst = max((vol[i] for i in range(confirm-2, confirm+1)
                 if side*(close[i]-float(bars[i]["o"])) > 0), default=0)/base
    if burst < 1.5:
        return
    atr = statistics.fmean(max(float(bars[i]["h"]),close[i-1]) -
                           min(float(bars[i]["l"]),close[i-1]) for i in range(-14,0))
    if atr <= 0 or abs(close[-1]-close[confirm]) > 1.25*atr:
        return
    return dict(coin=coin, side=side, extreme=extreme, rsi=rsi, fast=fast,
                slow=slow, atr=atr, burst=burst, price=close[-1],
                rsi_time=bars[hit]["t"]+MIN, cross_price=close[confirm],
                confirmed=bars[confirm]["t"]+MIN, end=end)


def check_book(item, book, at):
    if not book or abs(at-book["time"]) > 15_000 or at-item["confirmed"] >= 7*MIN:
        return
    bids, asks = book["levels"]
    if not bids or not asks:
        return
    bid, ask = float(bids[0]["px"]), float(asks[0]["px"])
    mid = (bid+ask)/2
    spread = (ask-bid)/mid
    depth = min(sum(float(x["px"])*float(x["sz"]) for x in levels
                    if abs(float(x["px"])/mid-1) <= .001) for levels in (bids,asks))
    atr = item["atr"]
    if not 0 <= spread <= MAX_SPREAD or depth < 10_000 or atr/mid < max(.0007, 4*spread):
        return
    if abs(mid-item["cross_price"]) > 1.25*atr or abs(mid-item["price"]) > atr:
        return
    score = min(4,item["burst"]) + abs(50-item["extreme"])/10 - (at-item["confirmed"])/MIN*.45 - spread*2000
    return dict(item, mid=mid, score=score, spread=spread)


def message(x):
    coin = x["coin"]
    bullish = x["side"] == 1
    direction = "BULLISH" if bullish else "BEARISH"
    move = "above" if bullish else "below"
    zone = "oversold" if bullish else "overbought"
    def stamp(ms):
        return datetime.fromtimestamp(ms/1000, ET).strftime("%H:%M ET")
    return (f"{direction} CROSS · {coin} · 1m\n"
            f"{stamp(x['rsi_time'])} RSI14 {x['extreme']:.1f} ({zone})\n"
            f"{stamp(x['confirmed'])} SMA10 crossed {move} SMA34\n"
            f"SMA10 {x['fast']:.7g} · SMA34 {x['slow']:.7g} · RSI at cross {x['rsi']:.1f}\n"
            f"Mid {x['mid']:.6g} · volume {x['burst']:.1f}×\n"
            f"Spread {x['spread']*100:.3f}% · https://app.hyperliquid.xyz/trade/{urllib.parse.quote(coin, safe=':')}")


def main(live):
    if live and "GITHUB_ACTIONS" in os.environ and not all(os.getenv(k) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")):
        raise RuntimeError("Missing Telegram credentials")
    coins, total = markets()
    if not coins:
        raise RuntimeError("No liquid markets returned")
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    candidates, failures = [], 0
    def read(s):
        end = now()//MIN*MIN
        bars = info("candleSnapshot", req=dict(coin=s, interval="1m",
                    startTime=end-180*MIN, endTime=end-1))
        return signal(s, bars, end)
    for s in coins:
        if now()-state.get(s,0) < COOLDOWN:
            continue
        start = time.monotonic()
        try:
            item = read(s)
            if item:
                candidates.append(item)
        except (OSError, TypeError, ValueError, KeyError) as err:
            failures += 1
            print("Skipped", s, type(err).__name__)
        # Keep snapshot traffic below the REST weight limit.
        time.sleep(max(0,1.35-(time.monotonic()-start)))
    ranked = []
    for item in candidates:
        try:
            if now()//MIN*MIN != item["end"]:
                item = read(item["coin"])
                time.sleep(1.35)
            if item:
                book = info("l2Book", coin=item["coin"])
                hit = check_book(item, book, now())
                if hit:
                    ranked.append(hit)
        except (OSError, TypeError, ValueError, KeyError):
            failures += 1
    picks = [x for x in sorted(ranked,key=lambda x:-x["score"])
             if now()-x["confirmed"] < 7*MIN and now()-x["end"] < 90_000][:2]
    print(f"Markets {total}, liquid {len(coins)}, data errors {failures}, candidates {len(candidates)}, selected {len(picks)}, live {live}")
    if failures > .2*len(coins):
        raise RuntimeError("Too many market data errors")
    if picks and live:
        telegram("sendMessage", text="\n\n".join(map(message,picks)),
                 disable_web_page_preview=True)
        print("Telegram accepted the setup alert")
        state.update({x["coin"]:now() for x in picks})
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps({k:v for k,v in state.items() if now()-v < COOLDOWN}))
        if "GITHUB_OUTPUT" in os.environ:
            with open(os.environ["GITHUB_OUTPUT"],"a") as fh:
                print("sent=true", file=fh)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    main(parser.parse_args().live)
