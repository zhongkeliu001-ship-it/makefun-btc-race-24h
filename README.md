[![BTC 24h race bounty](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![entry rank](https://make.fun/badge/btc-race-24h-20261201-1800/zhongkeliu001-ship-it/makefun-btc-race-24h/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![reward pool](https://make.fun/badge/btc-race-24h-20261201-1800/zhongkeliu001-ship-it/makefun-btc-race-24h/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)

# makefun-btc-race-24h

EMA trend-following bot for the make.fun BTC 24h race
(`btc-race-24h-20261201-1800`): 1-minute cbBTC/USDC, $1,000 starting
capital, long only. `main.py` is the whole bot (Python 3.13, standard
library only); `vendor/makefun_bars.py` is the kit's protocol shim, copied
byte for byte.

## Strategy

Slow trend following with a trend-strength gate and volatility sizing:

- **Trend (EMA 21 / 65).** Entries only on the upward cross of EMA(21)
  above EMA(65), and only while the close sits above EMA(100), so the bot
  never buys into a downtrend.
- **Strength (ADX 14 ≥ 25).** Entries (and adds) need ADX ≥ 25, so chop
  with no real trend is skipped entirely.
- **Volatility sizing.** The first entry spends 80% of cash; when the
  1-minute ATR(14) runs above the 0.8% target the size is cut, down to a
  50% floor. The position is capped at 95% of equity.
- **Pyramiding.** Once, at least 30 bars after entry, if the trend is
  still bullish, ADX is still ≥ 25 and the close is 0.5% above the blended
  entry cost, the bot adds the remaining cash up to the 95% cap.
- **Exits.** EMA(21) crossing back below EMA(65), a trailing stop 1.2%
  below the highest close since entry, or a fixed stop-loss 1.0% below
  the blended cost. No take-profit: in a real trend the trailing stop is
  what banks the move.
- **Caps.** Every order carries `max_slippage_bps` 300.

## Local check

Grade on the kit's frozen 24 h dev window (1,440 bars) with the kit CLI:

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot <repo> --driver process --worktree
```

## Dev-window result

| metric | value |
|---|---|
| net PnL (after all fees) | +$24.69 |
| trades | 6 |
| max drawdown | 0.80% |
| win rate | 100% (2 round trips, both profitable) |

(From `grade-local` on the dev window; see the run log. The dev gate needs
net PnL > $0; the race guardrail needs ≥ 1 trade and max drawdown ≤ 25%
on the 24 h race window.)

## Files

- `main.py` — the bot (entry point, speaks `agent-fun/bars-replay/v1`)
- `vendor/makefun_bars.py` — the kit's Python protocol shim (unmodified)
- `LICENSE` — MIT
