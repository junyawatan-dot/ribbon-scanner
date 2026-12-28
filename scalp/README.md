# Hyperliquid scalp alerts

The [workflow](../.github/workflows/hl-scalp.yml) requests a start every five minutes. Each scheduled worker scans up to 12 times at five-minute intervals. Concurrency permits only one active worker and GitHub may replace pending jobs. This reduces gaps if the scheduler is delayed. Cancel any running worker as well as disabling the schedule to stop immediately. GitHub can delay or skip scheduled runs. This bot reads public data and never places orders. It is independent of the daily ribbon scan.

## Selection

- Discover native and builder perpetuals with Hyperliquid's info API. Only request one-minute candles for markets with at least $5M in 24-hour notional volume. Require 100 closed candles and no gaps in the last 80.
- Look for Wilder RSI(14) at or below 30 before a bullish reversal, or at or above 70 before a bearish one. Search the 30 candles immediately preceding the first cross.
- Both 10/34 SMA and 10/34 EMA must cross in the same direction within five bars of each other. Confirmation must be at most five completed bars old. Require RSI 52–67 for longs or 33–48 for shorts. The close must be on the signal side of SMA10.
- Require a directional candle since the first cross with at least 1.5 times the median volume of the preceding 20 bars. Skip moves stretched over 1.25 average true ranges from SMA10.
- Verify live quotes, at least $10K per side within 0.1% of mid, at most 0.04% spread and a 14-bar average true range of at least 0.07% and four spreads. Reject stale signals or a mid that lost SMA10.
- Rank by recency, RSI excursion, relative volume and spread. Send up to two in one message, with a 30-minute per-symbol cooldown in Actions cache. Cache eviction can reset the cooldown. No empty reports.

These filters are heuristics. They do not estimate a win rate or account for individual fees. A watch level is not a fill.

## Operation

Use the repository secrets TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID. The bot needs access to the destination chat. Pushes affecting this scanner and manual runs default to a dry run that scans live markets without sending. Scheduled runs, the initial recovery deployment and manual runs with live selected can send. Empty scans do not call Telegram. Inspect the scan summary in Actions. Disable the Hyperliquid workflow in Actions to pause alerts.

Run offline tests with `python3 -m unittest discover -s scalp`. Requires Python 3.11+ and system timezone data.
