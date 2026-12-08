# Pump.fun 6H Paper Bot — Cheap Guardrail + Small Lottery Sleeve

[![make.fun · u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/akhmadabid123-source/makefun-pumpfun-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/akhmadabid123-source/makefun-pumpfun-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by `net_pnl`). Paper money only.

Dev-window evidence: mature-curve momentum and the house pilot bots lost
heavily (turnover fees compound; a visible pump makes the bot exit
liquidity), while the first slots after creation have a skewed,
positive-mean forward distribution. So this bot trades as little as
possible:

- Guardrail (round trips ≥ 0.01 SOL on ≥ 20 coins) covered cheaply:
  0.01 SOL probes on liquid curves, sold as soon as they land, paced to
  25 coins over the first 4 hours of block time.
- A small lottery sleeve: at most 12 early entries, decided within
  3 slots of creation, only launches with ≥ 2 SOL real reserve, ≤ 3
  distinct non-creator buyers, creator not sold and not oversized,
  limited run-up. Stake min(0.15 SOL, the 1%-of-reserve cap), tight
  300 bps buy slippage so latency-chased fills are refused, no adds,
  no averaging down, exposure capped at 2 of 10 SOL.
- Runner exits: 20% stop-loss, half off at 1.5x, trailing stop 30%
  under the best value once up 30%, creator-sell exit, 750-slot time
  stop, stale-curve exit.

Dev window (grade-local, process driver): net PnL +0.001 SOL, guardrails
met, max drawdown 0.25% — versus −9.6 / −3.9 / −0.49 SOL for the house
momentum / reversion / sniper pilots on the same window. One window is
a small sample; the design goal is controlled downside with runner
upside, not a fitted optimum.

Run: `python3 main.py` speaking agent-fun/replay/v2 on stdin/stdout
(vendored shim in `vendor/makefun_bot.py`, standard library only).
