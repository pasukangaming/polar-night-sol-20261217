# SPDX-License-Identifier: MIT
"""Aurora Veil: a regime-aware bot for hourly Solana bars (agent-fun/bars-replay/v1).

The idea, in one breath: a three-day final window is mostly a question of how
much of the book is exposed while the tape decides what it wants to be. So the
bot starts invested, watches the median symbol rather than any single name,
cuts exposure quickly when that median turns down, and only creeps back up
when the median has actually repaired. Names are held roughly equally with a
small tilt toward whichever ones are trending, because picking a hero coin on
hourly bars is mostly a way to pay fees for variance.

Everything is a pure function of the bars seen so far: no clock, no random
numbers, no environment. The same hello/batch stream always produces the same
orders, byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# --- tuning knobs (v3: two-speed median read, check in more often) ----------
SEED_WEIGHT = 0.135         # per-symbol weight on the first tradable bar
REBALANCE_EVERY = 6         # bars between scheduled rebalances
LOOKBACK = 4                # fast bars for the median-return regime read
SLOW_LOOKBACK = 12          # slow bars blended into the same read
FAST_SHARE = 0.65           # weight of the fast median in the blended signal
BASE_EXPOSURE = 0.95        # exposure when the blended signal is exactly zero
UP_SLOPE = 5.0              # exposure gained per unit of positive signal
DOWN_SLOPE = 20.0           # exposure shed per unit of negative signal
BREADTH_WEIGHT = 0.08       # exposure nudge from the share of symbols rising
MIN_EXPOSURE = 0.32
MAX_EXPOSURE = 0.96
RERISK_STEP = 0.09          # most exposure may rise at one rebalance
TILT_FACTOR = 2.0           # how hard the trend score bends equal weights
TILT_CAP = 0.35             # largest bend, as a fraction of the equal weight
NAME_CAP = 0.235            # self-imposed per-symbol cap (harness allows 0.25)
BAND = 0.04                 # no-trade band, as a fraction of equity
STOP_LOSS = 0.06            # exit a name down this far from cost in a downtrend
COOLDOWN = 12               # bars a stopped name stays out
SLIPPAGE_CAP_BPS = 300
QUIET_BAR = 36              # from here, make sure the trade guardrail is met
QUIET_ORDERS = 12
QUIET_BAND = 0.008


def _median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


class AuroraVeil:
    """Stateful strategy; one instance per run."""

    def __init__(self):
        self.closes = {}        # symbol -> list of raw closes, oldest first
        self.seeded = False
        self.exposure = SEED_WEIGHT * 7  # refined once the universe is known
        self.cooldown_until = {}  # symbol -> first seq it may be bought again
        self.deferred = {}      # symbol -> buy notional waiting for sell proceeds
        self.orders_sent = 0
        self.last_rebalance = -10**9

    # -- history -------------------------------------------------------------
    def _record(self, batch):
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]))

    def _ret(self, symbol, bars):
        hist = self.closes.get(symbol, [])
        if len(hist) <= bars or hist[-1 - bars] <= 0:
            return None
        return hist[-1] / hist[-1 - bars] - 1.0

    def _ema_gap(self, symbol, fast=3, slow=9):
        hist = self.closes.get(symbol, [])
        if len(hist) < 4:
            return 0.0
        def ema(span):
            k = 2.0 / (span + 1.0)
            acc = float(hist[0])
            for px in hist[1:]:
                acc += k * (px - acc)
            return acc
        slow_ema = ema(slow)
        return ema(fast) / slow_ema - 1.0 if slow_ema > 0 else 0.0

    def _trend_score(self, symbol):
        six = self._ret(symbol, 6)
        return 0.6 * (six if six is not None else 0.0) + 0.4 * self._ema_gap(symbol)

    # -- regime read -----------------------------------------------------------
    def _target_exposure(self, symbols):
        fast = [r for r in (self._ret(s, LOOKBACK) for s in symbols) if r is not None]
        if not fast:
            return self.exposure
        slow = [r for r in (self._ret(s, SLOW_LOOKBACK) for s in symbols) if r is not None]
        # A fast median alone whipsaws on one noisy hour; a slow one alone
        # brakes after the damage. Blend them, fast in charge.
        signal = _median(fast)
        if slow:
            signal = FAST_SHARE * signal + (1.0 - FAST_SHARE) * _median(slow)
        breadth = sum(1 for r in fast if r > 0) / len(fast)
        slope = UP_SLOPE if signal >= 0 else DOWN_SLOPE
        wanted = BASE_EXPOSURE + slope * signal + BREADTH_WEIGHT * (breadth - 0.5)
        wanted = _clamp(wanted, MIN_EXPOSURE, MAX_EXPOSURE)
        if wanted > self.exposure:
            # Re-risk slowly: one good median read is not a regime yet.
            wanted = min(wanted, self.exposure + RERISK_STEP)
        return wanted

    def _target_weights(self, state, symbols):
        live = [s for s in symbols
                if state.close(s) is not None and state.seq >= self.cooldown_until.get(s, 0)]
        if not live:
            return {}
        scores = {s: self._trend_score(s) for s in live}
        middle = _median(list(scores.values()))
        equal = self.exposure / len(live)
        weights = {}
        for s in live:
            bend = _clamp(TILT_FACTOR * (scores[s] - middle), -TILT_CAP, TILT_CAP)
            weights[s] = _clamp(equal * (1.0 + bend), equal * 0.35, NAME_CAP)
        total = sum(weights.values())
        if total > 0:
            scale = self.exposure / total
            weights = {s: min(w * scale, NAME_CAP) for s, w in weights.items()}
        return weights

    # -- order plumbing --------------------------------------------------------
    def _emit(self, orders, order):
        orders.append(order)
        self.orders_sent += 1

    def _seed_orders(self, state, symbols):
        orders = []
        equity = state.equity
        for s in symbols:
            if state.close(s) is None:
                continue
            notional = int(equity * SEED_WEIGHT)
            room = state.weight_room(s)
            notional = min(notional, room, state.cash // max(1, len(symbols)))
            if notional >= 1_000_000:  # harness minimum notional, quote units
                self._emit(orders, {"side": "buy", "symbol": s,
                                    "notional_quote_units": notional,
                                    "max_slippage_bps": SLIPPAGE_CAP_BPS})
        self.seeded = True
        self.exposure = SEED_WEIGHT * len(symbols)
        self.last_rebalance = state.seq
        return orders

    def _stop_orders(self, state, symbols):
        orders = []
        for s in symbols:
            held = state.positions.get(s)
            if not held or held.qty <= 0 or held.cost <= 0:
                continue
            value = state.value(s, held.qty)
            six = self._ret(s, 6)
            if value < held.cost * (1.0 - STOP_LOSS) and six is not None and six < 0:
                self._emit(orders, {"side": "sell", "symbol": s, "qty": held.qty,
                                    "max_slippage_bps": SLIPPAGE_CAP_BPS})
                self.cooldown_until[s] = state.seq + COOLDOWN
                self.deferred.pop(s, None)
        return orders

    def _rebalance_orders(self, state, symbols, band):
        weights = self._target_weights(state, symbols)
        equity = state.equity
        sells, buys = [], []
        for s in symbols:
            held = state.positions.get(s)
            held_value = state.value(s, held.qty) if held else 0
            wanted = int(equity * weights.get(s, 0.0))
            gap = wanted - held_value
            if gap < -band * equity and held and held.qty > 0:
                # Sell the overweight slice; keep at least a dust-free remainder.
                frac = min(1.0, -gap / held_value) if held_value else 0.0
                qty = int(held.qty * frac)
                if qty > 0 and state.value(s, qty) >= 1_000_000:
                    sells.append({"side": "sell", "symbol": s, "qty": qty,
                                  "max_slippage_bps": SLIPPAGE_CAP_BPS})
            elif gap > band * equity:
                buys.append((s, gap))
        orders = []
        for o in sells:
            self._emit(orders, o)
        # Sell proceeds do not fund buys in the same reply, so spend only the
        # cash already on hand and defer the rest to the next bar.
        cash = state.cash
        self.deferred = {}
        for s, gap in buys:
            spend = min(gap, state.weight_room(s), cash)
            if spend >= 1_000_000:
                self._emit(orders, {"side": "buy", "symbol": s,
                                    "notional_quote_units": int(spend),
                                    "max_slippage_bps": SLIPPAGE_CAP_BPS})
                cash -= int(spend)
            rest = gap - max(0, spend)
            if rest >= 1_000_000:
                self.deferred[s] = int(rest)
        return orders

    def _deferred_orders(self, state):
        orders = []
        cash = state.cash
        still = {}
        for s in sorted(self.deferred):
            if state.seq < self.cooldown_until.get(s, 0):
                continue
            spend = min(self.deferred[s], state.weight_room(s), cash)
            if spend >= 1_000_000:
                self._emit(orders, {"side": "buy", "symbol": s,
                                    "notional_quote_units": int(spend),
                                    "max_slippage_bps": SLIPPAGE_CAP_BPS})
                cash -= int(spend)
            rest = self.deferred[s] - max(0, spend)
            if rest >= 1_000_000:
                still[s] = int(rest)
        self.deferred = still
        return orders

    # -- protocol callback -----------------------------------------------------
    def on_batch(self, state, batch):
        self._record(batch)
        if state.warming_up:
            return []
        symbols = sorted(state.symbols)
        if not self.seeded:
            return self._seed_orders(state, symbols)
        stops = self._stop_orders(state, symbols)
        if stops:
            return stops[:16]
        quiet = state.seq >= QUIET_BAR and self.orders_sent < QUIET_ORDERS
        due = state.seq - self.last_rebalance >= (4 if quiet else REBALANCE_EVERY)
        if due:
            self.exposure = self._target_exposure(symbols)
            self.last_rebalance = state.seq
            return self._rebalance_orders(state, symbols, QUIET_BAND if quiet else BAND)[:16]
        if self.deferred:
            return self._deferred_orders(state)[:16]
        return []


_bot = AuroraVeil()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
