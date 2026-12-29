# Hyperliquid scalp alerts

The [workflow](../.github/workflows/hl-scalp.yml) requests a start every five minutes. Each scheduled worker scans up to 12 times at five-minute intervals. Concurrency permits only one active worker and GitHub may replace pending jobs. This reduces gaps if the scheduler is delayed. Cancel any running worker as well as disabling the schedule to stop immediately. GitHub can delay or skip scheduled runs. This bot reads public data and never places orders. It is independent of the daily ribbon scan.

## Selection

- Discover native and builder perpetuals with Hyperliquid's info API. Only request one-minute candles for markets with at least $5M in 24-hour notional volume. Require 100 closed candles and no gaps in the last 80.
- The trigger is a completed 1-minute SMA10 crossing above SMA34 for a bullish alert or below it for a bearish alert. Use closing prices. A price crossing a line cannot create a signal. EMA confirmation is unnecessary.
- Check Wilder RSI(14) in the 15 candles strictly before that cross. Require a low of 30 or less for bullish or a high of 70 or more for bearish. RSI on the crossover candle is displayed only. The two timestamps in the alert are bar closes in Toronto time.
- Accept crosses up to five bars old that still hold. Require a directional candle on the crossover or either of the preceding two bars with 1.5 times the median volume of the preceding 20 bars. Later volume cannot qualify an old cross.
- Verify live quotes, at least $10K per side within 0.1% of mid, at most 0.04% spread and a 14-bar average true range of at least 0.07% and four spreads. Reject stale signals or moves over 1.25 average true ranges from the crossover close.
- Rank by recency, RSI excursion, relative volume and spread. Send up to two in one message, with a 30-minute per-symbol cooldown in Actions cache. Cache eviction can reset the cooldown. No empty reports.

These filters are heuristics. They do not estimate a win rate or account for individual fees. A watch level is not a fill.

## Operation

Use the repository secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID. The bot needs access to the destination chat. Pushes affecting this scanner and manual runs default to a dry run that scans live markets without sending. Scheduled runs, the scanner upgrade deployment and manual runs with live selected can send. Empty scans do not call Telegram. Inspect the scan summary in Actions. Disable the Hyperliquid workflow in Actions to pause alerts.

Run offline tests with `python3 -m unittest discover -s scalp`. Requires Python 3.11+ and system timezone data.
