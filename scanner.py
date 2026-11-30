"""
Larsson-style ribbon scanner for the CoinGecko top 500.

Runs once a day after the 00:00 UTC daily close:
  1. Gets the top N coins by market cap from CoinGecko (2 API calls).
  2. Finds each coin on a major exchange and downloads its daily candles.
  3. Computes the 15/19/25/29 SMMA ribbon on hl2 and the grey-flip events.
  4. Sends a Telegram digest and rebuilds the dashboard in docs/.

Colours: gold = fast above slow and ribbon ordered, blue = fast below slow and
ordered, grey = ribbon mixed. This is an approximation of the invite-only
Larsson Line, not the original.
"""
import html
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

# ------------------------------------------------------------------ settings
TOP_N = int(os.getenv("TOP_N", "500"))
LENGTHS = (15, 19, 25, 29)
MIN_BARS = 60                     # skip coins with less daily history than this
CANDLES = 300                     # daily candles requested per coin
PRICE_TOLERANCE = 0.25            # reject an exchange match if its price is >25% off CoinGecko's
ALERT_EVENTS = [e.strip() for e in os.getenv("ALERT_EVENTS", "blue_to_grey").split(",") if e.strip()]
SEND_EMPTY = os.getenv("SEND_EMPTY", "1") == "1"
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "")
CG_KEY = os.getenv("COINGECKO_API_KEY", "")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "")
OUT_DIR = os.getenv("OUT_DIR", "docs")
HISTORY_DAYS = 90

# Hyperliquid RWA perps (builder-deployed "HIP-3" dexes such as xyz: stocks, commodities, FX, indices)
HL_ENABLED = os.getenv("HL_ENABLED", "1") == "1"
HL_DEXES = os.getenv("HL_DEXES", "all")          # "all" or a comma list, e.g. "xyz"
HL_MIN_BARS = int(os.getenv("HL_MIN_BARS", "45"))  # these markets are young, so allow less history
HL_API = "https://api.hyperliquid.xyz/info"

# exchanges tried in order; ones blocked from the runner's region are skipped automatically
EXCHANGES = ["binance", "coinbase", "kraken", "okx", "bybit", "kucoin", "gateio", "bitget", "mexc"]
QUOTES = ["USDT", "USD", "USDC"]
TV_PREFIX = {"binance": "BINANCE", "coinbase": "COINBASE", "kraken": "KRAKEN", "okx": "OKX", "bybit": "BYBIT",
             "kucoin": "KUCOIN", "gateio": "GATEIO", "bitget": "BITGET", "mexc": "MEXC"}

STABLES = {"USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USDS", "PYUSD", "USDD", "FRAX", "USDP", "GUSD",
           "LUSD", "BUSD", "USD0", "USDY", "RLUSD", "USDX", "SUSD", "EURC", "EURS", "USDB", "USDG", "USD1",
           "BFUSD", "USDTB", "SUSDE", "CRVUSD", "GHO", "XAUT", "PAXG"}

EVENT_LABEL = {
    "blue_to_grey": "Blue → grey (buy signal)",
    "back_to_gold": "Gold → grey → gold (re-buy signal)",
    "gold_to_grey": "Gold → grey (sell signal)",
    "back_to_blue": "Blue → grey → blue (sell signal)",
    "grey_to_gold": "Grey → gold (trend turned up)",
    "grey_to_blue": "Grey → blue (trend turned down)",
}
COLOUR_NAME = {1: "gold", -1: "blue", 0: "grey"}


# ------------------------------------------------------------------ indicator
def rma(x, n):
    out = [math.nan] * len(x)
    if len(x) < n:
        return out
    out[n - 1] = sum(x[:n]) / n
    for i in range(n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def colours(highs, lows):
    hl2 = [(h + l) / 2 for h, l in zip(highs, lows)]
    f, m1, m2, s = (rma(hl2, n) for n in LENGTHS)
    out = []
    for i in range(len(hl2)):
        if math.isnan(s[i]):
            out.append(0)
            continue
        mixed = ((f[i] < m1[i]) != (f[i] < s[i])) or ((m2[i] < s[i]) != (f[i] < s[i]))
        out.append(0 if mixed else (-1 if f[i] < s[i] else 1))
    return out, f, s


def last_event(c):
    """Event on the last bar (the candle that just closed), plus days in the current colour."""
    i = len(c) - 1
    cur, prev = c[i], c[i - 1]
    days = 1
    while days <= i and c[i - days] == cur:
        days += 1
    if cur == 0 and prev == -1:
        return "blue_to_grey", days
    if cur == 0 and prev == 1:
        return "gold_to_grey", days
    if cur != 0 and prev == 0:
        j = i - 1
        while j > 0 and c[j] == 0:
            j -= 1
        before = c[j]
        if cur == 1:
            return ("back_to_gold" if before == 1 else "grey_to_gold"), days
        return ("back_to_blue" if before == -1 else "grey_to_blue"), days
    return None, days


# ------------------------------------------------------------------ data
def cg_get(path, params):
    headers = {"accept": "application/json"}
    if CG_KEY:
        headers["x-cg-demo-api-key"] = CG_KEY
    for attempt in range(5):
        r = requests.get("https://api.coingecko.com/api/v3" + path, params=params, headers=headers, timeout=30)
        if r.status_code == 429:
            time.sleep(20 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("CoinGecko rate limit")


def top_coins(n):
    coins = []
    for page in range(1, math.ceil(n / 250) + 1):
        coins += cg_get("/coins/markets", {"vs_currency": "usd", "order": "market_cap_desc",
                                           "per_page": 250, "page": page})
        time.sleep(3)
    out = []
    for c in coins[:n]:
        sym = (c.get("symbol") or "").upper()
        price = c.get("current_price") or 0
        if sym in STABLES or ("USD" in sym and 0.97 < price < 1.03):
            continue
        out.append({"id": c["id"], "name": c["name"], "symbol": sym, "rank": c.get("market_cap_rank"),
                    "price": price, "image": c.get("image", "")})
    return out


def load_exchanges():
    import ccxt
    loaded = []
    for name in EXCHANGES:
        try:
            ex = getattr(ccxt, name)({"enableRateLimit": True, "timeout": 30000})
            ex.load_markets()
            if not ex.has.get("fetchOHLCV"):
                continue
            loaded.append(ex)
            print(f"[ok] {name}: {len(ex.markets)} markets", flush=True)
        except Exception as e:  # geo-blocked, down, etc.
            print(f"[skip] {name}: {type(e).__name__}: {str(e)[:120]}", flush=True)
    return loaded


def candidates(exchanges, sym):
    for ex in exchanges:
        for q in QUOTES:
            m = ex.markets.get(f"{sym}/{q}")
            if m and m.get("spot") and m.get("active", True) is not False:
                yield ex, m["symbol"]


def daily_candles(ex, pair):
    rows = ex.fetch_ohlcv(pair, "1d", limit=CANDLES)
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = [r for r in rows if r[0] < today.timestamp() * 1000]   # drop the still-open candle
    return rows


# ------------------------------------------------------------------ scan
def scan(coins, fetch):
    """fetch(coin) -> (exchange_id, pair, rows) or None. Returns per-coin results."""
    results, skipped = [], []
    for k, coin in enumerate(coins, 1):
        try:
            got = fetch(coin)
        except Exception as e:
            got = None
            print(f"  {coin['symbol']}: error {type(e).__name__}", flush=True)
        if not got:
            skipped.append(coin)
            continue
        ex_id, pair, rows = got
        hi = [r[2] for r in rows]
        lo = [r[3] for r in rows]
        c, f, s = colours(hi, lo)
        ev, days = last_event(c)
        last_date = datetime.fromtimestamp(rows[-1][0] / 1000, timezone.utc).date().isoformat()
        if ex_id == "hyperliquid":
            link = f"https://app.hyperliquid.xyz/trade/{pair}"
        else:
            link = f"https://www.tradingview.com/chart/?symbol={TV_PREFIX.get(ex_id, ex_id.upper())}:{pair.replace('/', '')}"
        results.append({**coin, "exchange": ex_id, "pair": pair, "close": rows[-1][4], "date": last_date,
                        "colour": COLOUR_NAME[c[-1]], "prev": COLOUR_NAME[c[-2]], "days": days, "event": ev,
                        "recent": [COLOUR_NAME[x] for x in c[-30:]], "link": link,
                        "group": coin.get("group", "crypto")})
        if k % 50 == 0:
            print(f"  scanned {k}/{len(coins)}", flush=True)
    return results, skipped


def live_fetch_factory(exchanges):
    def fetch(coin):
        for ex, pair in candidates(exchanges, coin["symbol"]):
            try:
                rows = daily_candles(ex, pair)
            except Exception:
                continue
            if len(rows) < MIN_BARS:
                continue
            ref = coin["price"]
            if ref and abs(rows[-1][4] / ref - 1) > PRICE_TOLERANCE:
                continue          # same ticker, different token
            return ex.id, pair, rows
        return None
    return fetch


# ------------------------------------------------------------------ Hyperliquid RWA perps
def hl_post(body):
    for attempt in range(5):
        r = requests.post(HL_API, json=body, timeout=30)
        if r.status_code == 429:
            time.sleep(5 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Hyperliquid rate limit")


def hl_markets(crypto_coins):
    """Active markets on Hyperliquid's builder dexes, minus crypto tokens already in the CoinGecko scan."""
    if HL_DEXES.strip().lower() == "all":
        dexes = [d["name"] for d in hl_post({"type": "perpDexs"}) if d and d.get("name")]
    else:
        dexes = [d.strip() for d in HL_DEXES.split(",") if d.strip()]
    crypto = {}
    for c in crypto_coins:
        crypto.setdefault(c["symbol"], c["price"])
    out, dropped = [], []
    for dex in dexes:
        try:
            meta, ctxs = hl_post({"type": "metaAndAssetCtxs", "dex": dex})
        except Exception as e:
            print(f"[skip] hyperliquid dex {dex}: {type(e).__name__}", flush=True)
            continue
        for u, ctx in zip(meta.get("universe", []), ctxs):
            if u.get("isDelisted"):
                continue
            vol = float(ctx.get("dayNtlVlm") or 0)
            oi = float(ctx.get("openInterest") or 0)
            if vol == 0 and oi == 0:
                continue
            full = u["name"] if ":" in u["name"] else f"{dex}:{u['name']}"
            base = full.split(":", 1)[1].upper()
            mark = float(ctx.get("markPx") or 0)
            ref = crypto.get(base)
            if ref and mark and abs(mark / ref - 1) <= PRICE_TOLERANCE:
                dropped.append(full)        # a crypto token, already covered by the CoinGecko scan
                continue
            out.append({"id": "hl:" + full, "name": full, "symbol": full, "price": mark, "dex": dex,
                        "vol": vol, "group": "rwa"})
        time.sleep(0.5)
    out.sort(key=lambda m: -m["vol"])
    for i, m in enumerate(out, 1):
        m["rank"] = i                        # rank by 24h volume
    print(f"hyperliquid: {len(out)} RWA markets on dexes {dexes}; dropped as crypto: {dropped}", flush=True)
    return out


def hl_fetch(coin):
    now = int(time.time() * 1000)
    data = hl_post({"type": "candleSnapshot", "req": {"coin": coin["symbol"], "interval": "1d",
                                                      "startTime": now - 420 * 86400000, "endTime": now}})
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
    rows = [[int(c["t"]), float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]), float(c["v"])]
            for c in data if int(c["t"]) < today]                 # drop the still-open candle
    rows.sort(key=lambda r: r[0])
    if len(rows) < HL_MIN_BARS:
        return None
    return "hyperliquid", coin["symbol"], rows


# ------------------------------------------------------------------ outputs
def update_history(results, path):
    hist = []
    if os.path.exists(path):
        with open(path) as fh:
            hist = json.load(fh)
    seen = {(h["date"], h["id"], h["event"]) for h in hist}
    for r in results:
        if r["event"] and (r["date"], r["id"], r["event"]) not in seen:
            hist.append({"date": r["date"], "id": r["id"], "symbol": r["symbol"], "name": r["name"],
                         "rank": r["rank"], "event": r["event"], "close": r["close"], "link": r["link"],
                         "group": r["group"]})
    cutoff = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).date().isoformat()
    hist = sorted([h for h in hist if h["date"] >= cutoff], key=lambda h: (h["date"], h["rank"] or 9999), reverse=True)
    with open(path, "w") as fh:
        json.dump(hist, fh)
    return hist


GROUP_LABEL = {"crypto": "CoinGecko top coins", "rwa": "Hyperliquid RWA perps"}


def telegram_digest(results, skipped_n, run_date):
    n_c = sum(r["group"] == "crypto" for r in results)
    n_r = sum(r["group"] == "rwa" for r in results)
    lines = [f"<b>Ribbon scan, daily close {run_date} (UTC)</b>",
             f"{n_c} coins + {n_r} Hyperliquid RWA perps scanned, {skipped_n} skipped"]
    any_hit = False
    for ev in ALERT_EVENTS:
        lines.append("")
        lines.append(f"<b>{html.escape(EVENT_LABEL.get(ev, ev))}</b>")
        for grp in ("crypto", "rwa"):
            if grp == "rwa" and not n_r:
                continue
            hits = sorted([r for r in results if r["event"] == ev and r["group"] == grp],
                          key=lambda r: r["rank"] or 9999)
            lines.append(f"<i>{GROUP_LABEL[grp]}: {len(hits)}</i>")
            for r in hits:
                any_hit = True
                if grp == "rwa":
                    lines.append(f"• <a href=\"{r['link']}\">{html.escape(r['symbol'])}</a>, "
                                 f"close {fmt_price(r['close'])}")
                else:
                    lines.append(f"• <a href=\"{r['link']}\">{html.escape(r['symbol'])}</a> #{r['rank']} "
                                 f"{html.escape(r['name'])}, close {fmt_price(r['close'])} ({r['exchange']})")
    if DASHBOARD_URL:
        lines += ["", f"<a href=\"{DASHBOARD_URL}\">Open dashboard</a>"]
    return "\n".join(lines), any_hit


def send_telegram(text):
    if not (TG_TOKEN and TG_CHAT):
        print("Telegram not configured; message below\n" + text)
        return
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    chunks.append(cur)
    for ch in chunks:
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                          json={"chat_id": TG_CHAT, "text": ch, "parse_mode": "HTML",
                                "disable_web_page_preview": True}, timeout=30)
        if not r.ok:
            print("Telegram error:", r.status_code, r.text[:300])
        time.sleep(1)


def fmt_price(p):
    if p is None:
        return "-"
    if p >= 100:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:,.4f}"
    return f"{p:.6g}"


def build_dashboard(results, skipped, hist, run_date, path):
    data = {"run_date": run_date, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "rows": results, "skipped": [{"symbol": s["symbol"], "name": s["name"], "rank": s["rank"],
                         "group": s.get("group", "crypto")} for s in skipped],
            "history": hist, "labels": EVENT_LABEL}
    with open(os.path.join(os.path.dirname(path), "data.json"), "w") as fh:
        json.dump(data, fh)
    tpl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard_template.html")
    with open(tpl_path) as fh:
        tpl = fh.read()
    payload = json.dumps(data).replace("</", "<\\/")
    with open(path, "w") as fh:
        fh.write(tpl.replace("/*__DATA__*/null", payload))


def main(fetch=None, coins=None, hl=None, hl_fetch_fn=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    if coins is None:
        coins = top_coins(TOP_N)
        print(f"{len(coins)} coins after removing stablecoins", flush=True)
    if fetch is None:
        exchanges = load_exchanges()
        if not exchanges:
            sys.exit("No exchange reachable")
        fetch = live_fetch_factory(exchanges)
    results, skipped = scan(coins, fetch)
    if HL_ENABLED:
        try:
            rwa = hl_markets(coins) if hl is None else hl
            r2, s2 = scan(rwa, hl_fetch if hl_fetch_fn is None else hl_fetch_fn)
            results += r2
            skipped += s2
        except Exception as e:
            print(f"Hyperliquid scan failed: {type(e).__name__}: {e}", flush=True)
    if not results:
        sys.exit("No results")
    run_date = max(r["date"] for r in results)
    stale = [r for r in results if r["date"] != run_date]
    results = [r for r in results if r["date"] == run_date]      # ignore coins whose feed is behind
    skipped += stale
    hist = update_history(results, os.path.join(OUT_DIR, "history.json"))
    build_dashboard(results, skipped, hist, run_date, os.path.join(OUT_DIR, "index.html"))
    text, any_hit = telegram_digest(results, len(skipped), run_date)
    if any_hit or SEND_EMPTY:
        send_telegram(text)
    counts = {e: sum(r["event"] == e for r in results) for e in EVENT_LABEL}
    print(f"done: {len(results)} scanned, {len(skipped)} skipped, events {counts}")


if __name__ == "__main__":
    main()
