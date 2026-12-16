# Pump.fun 6H Paper Sprint — Dec 16

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/Kroco365/pump-fun-6h-paper-sprint-dec16/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/Kroco365/pump-fun-6h-paper-sprint-dec16/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)

A deterministic paper-trading bot for the make.fun `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by net PnL). Paper money only; no real funds.

## Strategy sketch

The bot watches every bonding curve in the replay, tracks each coin's peak
price, its dip from that peak, the recovery off the trough, and the recent
buy/sell flow. It buys once per coin — never averaging down — only when a
liquid coin (at least 10 SOL of real quote reserves, at least 100 slots
old) has pulled back 12–55% from its peak, bounced at least 2% off the
trough, and buyers are stepping back in: buy flow over the last 200 slots
at least 80% of sell flow, from at least five distinct buyers. Each order
is sized at most 0.2 SOL and inside the 1%-of-real-reserves cap.
Positions exit on a +9% take-profit, a −6% stop-loss, a 9% trailing
give-back once up 6%, or 800 slots maximum holding time, whichever comes
first. Orders fill two slots after the decision, so entries require
enough flow and liquidity to survive the delay and the roughly 1.25%
per-side trading fee plus transaction fee.

On the published dev window this graded +0.470 SOL net over 119 round
trips (52.9% win rate, 2.49% maximum drawdown, still +0.11 SOL without
its three best coins). The dev window is one small sample; the final
window is fresh chain data, so that number is not a forecast.

## Determinism

No randomness, no wall clock, no network, no files outside the repository.
The same event stream always produces the same orders, byte for byte.

## Layout

- `main.py` — the whole bot: replay protocol v2 on stdin/stdout plus strategy.
- `LICENSE` — MIT.
- `.makefun/owner.json` — payout wallet claim file.
