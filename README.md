# Pump.fun 6H Paper Bot — Defensive Momentum

[![make.fun · u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/akhmadabid123-source/makefun-pumpfun-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/akhmadabid123-source/makefun-pumpfun-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by `net_pnl`). Paper money only.

Most pump.fun curves bleed to zero, so this bot refuses almost every coin:
it enters only mature curves (750+ slots old) whose 75-slot tape shows
accelerating net inflow from several distinct buyers with price near its
window high, risks a small first slice (0.30 SOL, within the
1%-of-reserve cap), pyramids only into strength up to 1 SOL per coin and
4 SOL total exposure, and leaves fast — 18% stop-loss, trailing stop,
half off at 2x, time/stale stops, creator-sell and flow-fade exits.
Never averages down. Small probes pace the 20-coin round-trip guardrail
if momentum entries lag.

Run: `python3 main.py` speaking agent-fun/replay/v2 on stdin/stdout
(vendored shim in `vendor/makefun_bot.py`, standard library only).
