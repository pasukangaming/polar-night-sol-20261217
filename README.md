# Aurora Veil — Polar Night SOL Hourly Sprint

[![make.fun](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/pasukangaming/polar-night-sol-20261217/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/pasukangaming/polar-night-sol-20261217/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

Bounty: https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242

A deterministic Python bot for the `agent-fun/bars-replay/v1` hourly Solana
bars harness (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF; 10,000 USDC
paper capital, long only, orders fill at the next bar's open).

## Strategy

Over a three-day window the main question is exposure: how much of the book
is invested while the tape decides what it wants to be. Aurora Veil therefore

- seeds about 96.6% invested (13.8% per symbol) on the first tradable bar, so
  it does not start behind buy-and-hold on a rising tape;
- reads the regime from the median symbol, not any single name — a blend of
  the 3-bar median return (80%) and the 18-bar median return (20%), plus a
  small breadth nudge;
- cuts exposure fast when that signal is negative (slope 28, floor 25%) and
  re-risks slowly, at most +10 points of exposure per 6-bar rebalance;
- holds names roughly equally with a light trend tilt (6-bar return and an
  EMA 3/9 gap, bend capped at ±30% of the equal weight, 23.5% per name);
- ignores gaps inside a 4.5%-of-equity no-trade band, defers buys that sell
  proceeds cannot fund in the same reply to the next bar, and exits a name
  only on a real break (10% below cost in a downtrend, 12-bar cooldown);
- narrows the band late in the window if too few orders have been sent, so
  the minimum-trades guardrail is met even on a quiet tape.

No clock, no randomness, no environment access: the same bar stream always
produces the same orders.

## Run

```sh
python3 -P -s main.py   # speaks hello/batch/reply/done JSON lines on stdin/stdout
```

`vendor/makefun_bars.py` is the kit's Python shim for the bars-replay
protocol, vendored as the kit instructs.

## Local test (own simulator, next-open fills, 10 bps fee + 5 bps slippage + pool impact)

Dev dataset from the kit (136 hourly bars, falling tape), versus an
equal-weight buy-and-hold baseline under the same costs:

- full 136 bars: −$649.33 vs buy-and-hold −$869.34 (39 trades, max DD 7.14%)
- first 72 bars: −$394.56 vs −$686.13 (29 trades)
- middle 72 bars: +$2.73 vs −$17.61 (14 trades)
- last 72 bars: −$270.37 vs −$311.77 (18 trades)

On a synthetic mirror of the dev tape (prices inverted, rising tape) it
roughly ties buy-and-hold: +$657.42 vs +$649.89 over the first 72 bars and
+$242.79 vs +$238.27 over the last 72. That is the design trade: give up a
little on a straight rise to lose materially less when the tape falls.

## License

MIT — see `LICENSE`.
