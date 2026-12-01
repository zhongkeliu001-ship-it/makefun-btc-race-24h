"""BTC 24h race bot (account 1): EMA trend following with ADX filter.

Strategy: slow trend following on 1-minute cbBTC/USDC bars.

* Trend: EMA(21) above EMA(65) is bullish; entries only on the upward
  cross, and only while the close sits above EMA(100) (long-term trend
  filter), so the bot never buys into a downtrend.
* Strength: ADX(14) must be >= 25 at entry, so it only trades when the
  trend is actually strong; chop (low ADX) is skipped entirely.
* Sizing: the first entry spends 80% of cash, scaled down by 1-minute
  volatility -- ATR(14) above the 0.8% target cuts the size, down to a
  50% floor -- and the position is capped at 95% of equity.
* Pyramiding: once, at least 30 bars after entry, if the trend is still
  bullish, ADX is still >= 25 and the close is 0.5% above the blended
  entry cost, the bot adds the remaining cash up to the 95% cap.
* Exits: EMA(21) crossing back below EMA(65), a trailing stop 1.2%
  below the highest close since entry, a fixed stop-loss 1.0% below
  the blended cost, or ADX(14) collapsing below 15 (the trend died).
  No take-profit: in a real trend the trailing stop is what banks
  the move.
* Every order carries max_slippage_bps 300.

Only the Python standard library is used.  No network, no wall clock, no
files outside the repository, no randomness: the same bars always produce
the same orders.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- strategy parameters (checked on the kit's 24 h dev window; the
# neighbourhood around them stays profitable throughout, so this is a
# plateau, not a knife-edge) ---
EMA_FAST = 21
EMA_SLOW = 65
EMA_LONG = 100
ADX_PERIOD = 14
ADX_MIN = 25.0            # trend-strength gate for entries (and adds)
ADX_EXIT = 15.0           # exit when ADX collapses below this: trend dead
ATR_PERIOD = 14
VOL_TARGET = 0.008        # 0.8% per-minute ATR: above it, size shrinks
VOL_MIN_FRAC = 0.50       # volatility sizing never cuts below 50% of base
INIT_FRAC = 0.80          # first entry: 80% of cash
MAX_POS_BPS = 9500        # position cap: 95% of equity
PYRAMID_GAP = 30          # bars between entry and the one add
PYRAMID_GAIN_BPS = 50     # add only 0.5% above blended entry cost
TRAIL_BPS = 120           # trailing stop: 1.2% below peak close since entry
STOP_BPS = 100            # fixed stop-loss: 1.0% below blended cost
MAX_SLIPPAGE_BPS = 300    # 3%: far above any 1-minute move seen in dev


class _Ema:
    """Plain exponential moving average, seeded on the first close."""

    def __init__(self, period):
        self.k = 2.0 / (period + 1)
        self.value = None
        self.prev = None

    def add(self, close):
        self.prev = self.value
        if self.value is None:
            self.value = close
        else:
            self.value += self.k * (close - self.value)


class _Adx:
    """Wilder ADX(14) from true range and directional movement."""

    def __init__(self, period):
        self.period = period
        self.n = 0
        self.tr_sum = 0.0
        self.plus_sum = 0.0
        self.minus_sum = 0.0
        self.atr = 0.0
        self.plus_dm = 0.0
        self.minus_dm = 0.0
        self.dx_sum = 0.0
        self.dx_n = 0
        self.adx = None
        self.prev_close = None
        self.prev_high = None
        self.prev_low = None

    def add(self, high, low, close):
        if self.prev_close is None:
            self.prev_high, self.prev_low, self.prev_close = high, low, close
            return
        tr = max(high - low, abs(high - self.prev_close),
                 abs(low - self.prev_close))
        up = high - self.prev_high
        down = self.prev_low - low
        plus = up if up > down and up > 0.0 else 0.0
        minus = down if down > up and down > 0.0 else 0.0
        self.n += 1
        if self.n <= self.period:
            self.tr_sum += tr
            self.plus_sum += plus
            self.minus_sum += minus
            if self.n == self.period:
                self.atr = self.tr_sum / self.period
                self.plus_dm = self.plus_sum / self.period
                self.minus_dm = self.minus_sum / self.period
                self._update_dx()
        else:
            p = self.period
            self.atr = (self.atr * (p - 1) + tr) / p
            self.plus_dm = (self.plus_dm * (p - 1) + plus) / p
            self.minus_dm = (self.minus_dm * (p - 1) + minus) / p
            self._update_dx()
        self.prev_high, self.prev_low, self.prev_close = high, low, close

    def _update_dx(self):
        if self.atr <= 0.0:
            dx = 0.0
        else:
            di_plus = 100.0 * self.plus_dm / self.atr
            di_minus = 100.0 * self.minus_dm / self.atr
            total = di_plus + di_minus
            dx = 100.0 * abs(di_plus - di_minus) / total if total > 0.0 else 0.0
        self.dx_n += 1
        if self.dx_n <= self.period:
            self.dx_sum += dx
            if self.dx_n == self.period:
                self.adx = self.dx_sum / self.period
        else:
            self.adx = (self.adx * (self.period - 1) + dx) / self.period


class _Atr:
    """Wilder ATR(14), used only for volatility-based position sizing."""

    def __init__(self, period):
        self.period = period
        self.n = 0
        self.sum = 0.0
        self.value = None
        self.prev_close = None

    def add(self, high, low, close):
        if self.prev_close is None:
            self.prev_close = close
            return
        tr = max(high - low, abs(high - self.prev_close),
                 abs(low - self.prev_close))
        self.n += 1
        if self.n <= self.period:
            self.sum += tr
            if self.n == self.period:
                self.value = self.sum / self.period
        else:
            self.value = (self.value * (self.period - 1) + tr) / self.period
        self.prev_close = close


class Bot:
    def __init__(self, hello):
        self.hello = hello
        sym = hello["symbols"][0]
        self.price_scale = sym["price_scale"]
        self.qty_scale = sym["qty_scale"]
        self.quote_scale = hello["capital"]["quote_scale"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.ema_fast = _Ema(EMA_FAST)
        self.ema_slow = _Ema(EMA_SLOW)
        self.ema_long = _Ema(EMA_LONG)
        self.adx = _Adx(ADX_PERIOD)
        self.atr = _Atr(ATR_PERIOD)
        self.peak_since_entry = None   # highest close since the current entry
        self.entry_seq = -10 ** 9
        self.pyramided = False

    # -- helpers --------------------------------------------------------
    def _size_frac(self, close):
        """Entry size as a fraction of cash: 80% base, cut when the
        1-minute ATR runs above the 0.8% target, never below 50%."""
        frac = INIT_FRAC
        if self.atr.value is not None and close > 0.0:
            vol = self.atr.value / close
            if vol > VOL_TARGET:
                frac = min(frac, max(VOL_MIN_FRAC, VOL_TARGET / vol))
        return frac

    def _qty_for_usd(self, close, usd_units, max_qty=None):
        """Base qty worth about usd_units at `close` (ceiling so the value
        is never below it after truncation)."""
        if close is None or close <= 0 or usd_units <= 0:
            return 0
        num = usd_units * 10 ** (self.qty_scale + self.price_scale)
        den = close * 10 ** self.quote_scale
        qty = (num + den - 1) // den
        if max_qty is not None and qty > max_qty:
            qty = max_qty
        return qty

    # -- main decision --------------------------------------------------
    def on_batch(self, state, batch):
        # Only act on a batch that carries a fresh CBBTC bar.
        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
                break
        if bar is None:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        close_usd = close / 10 ** self.price_scale
        high_usd = int(bar["h"]) / 10 ** self.price_scale
        low_usd = int(bar["l"]) / 10 ** self.price_scale
        self.ema_fast.add(close_usd)
        self.ema_slow.add(close_usd)
        self.ema_long.add(close_usd)
        self.adx.add(high_usd, low_usd, close_usd)
        self.atr.add(high_usd, low_usd, close_usd)
        if state.warming_up:
            return []

        holding = state.positions.get(SYMBOL)
        qty_left = holding.qty if holding is not None else 0
        cost_left = holding.cost if holding is not None else 0
        if qty_left <= 0:
            qty_left = 0
            cost_left = 0
            self.peak_since_entry = None
            self.pyramided = False
        pos_val = state.value(SYMBOL, qty_left) if qty_left > 0 else 0
        equity = state.equity
        cash_left = state.cash
        orders = []

        fast = self.ema_fast.value
        slow = self.ema_slow.value
        long_ = self.ema_long.value
        prev_fast = self.ema_fast.prev
        prev_slow = self.ema_slow.prev
        adx_now = self.adx.adx
        if fast is None or slow is None or long_ is None:
            return []
        bullish = fast > slow
        prev_bullish = (prev_fast is not None and prev_slow is not None
                        and prev_fast > prev_slow)
        cross_up = bullish and not prev_bullish
        cross_down = (not bullish) and prev_bullish
        trend_ok = close_usd > long_
        strong = adx_now is not None and adx_now >= ADX_MIN

        def buy(units):
            nonlocal cash_left, pos_val
            room = state.weight_room(SYMBOL)
            units = min(units, cash_left, room)
            if units < self.min_notional:
                return False
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": units,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            cash_left -= units
            pos_val += units
            return True

        def sell_all():
            nonlocal qty_left, cost_left, pos_val
            if qty_left <= 0:
                return False
            orders.append({"side": "sell", "symbol": SYMBOL, "qty": qty_left,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            qty_left = 0
            cost_left = 0
            pos_val = 0
            self.peak_since_entry = None
            self.pyramided = False
            return True

        # --- exits (checked before entries, on the same bar) ---
        if qty_left > 0:
            if self.peak_since_entry is None:
                self.peak_since_entry = close_usd
            elif close_usd > self.peak_since_entry:
                self.peak_since_entry = close_usd
            stop_hit = (cost_left > 0
                        and pos_val * 10000 <= cost_left * (10000 - STOP_BPS))
            trail_hit = (self.peak_since_entry is not None
                         and close_usd * 10000
                         <= self.peak_since_entry * (10000 - TRAIL_BPS))
            # The trend itself died: ADX collapsed below 15 while holding,
            # so there is no trend left to follow -- exit with the cross.
            trend_dead = adx_now is not None and adx_now < ADX_EXIT
            if cross_down or stop_hit or trail_hit or trend_dead:
                sell_all()
                return orders

        # --- entries ---
        if qty_left <= 0:
            if cross_up and trend_ok and strong:
                frac = self._size_frac(close_usd)
                if buy(int(cash_left * frac)):
                    self.entry_seq = state.seq
                    self.peak_since_entry = close_usd
                    self.pyramided = False
        elif not self.pyramided and state.seq - self.entry_seq >= PYRAMID_GAP:
            # Pyramid once: trend still bullish and strong, price 0.5%
            # above the blended entry cost, add up to the 95% cap.
            # Blended entry price in raw units: cost is quote units, so
            # price_raw = cost * 10^(qty+price scales) / (qty * 10^quote).
            if qty_left > 0 and cost_left > 0:
                avg_price = (cost_left * 10 ** (self.qty_scale + self.price_scale)
                             // (qty_left * 10 ** self.quote_scale))
            else:
                avg_price = 0
            if (bullish and strong and avg_price > 0
                    and close * 10000
                    >= avg_price * (10000 + PYRAMID_GAIN_BPS)):
                room = MAX_POS_BPS * equity // 10000 - pos_val
                if room > 0 and buy(room):
                    self.pyramided = True

        return orders


_BOT = None


def on_hello(state):
    global _BOT
    _BOT = Bot(state.hello)


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


makefun_bars.run(on_batch, on_hello=on_hello)
