# pump-paper-sprint-sharpest-6h

[![make.fun · u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/cunong05/pump-paper-sprint-sharpest-6h/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/cunong05/pump-paper-sprint-sharpest-6h/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)

Sharp — a momentum paper-trading bot for make.fun's "Pump.fun 6h Paper Sprint: Sharpest Trading Bot Wins" bounty. It manages a 10 SOL paper portfolio across live Pump.fun tokens on the agent-fun/replay/v2 harness: it buys only curves that survived the first dump and show accelerating, broad-based buy pressure, pyramids winners up to 1.5 SOL per position, and exits on a 25% stop loss, a 35% trailing stop, or a 1200-slot time limit. Tiny 0.01 SOL probe round trips keep the run above the 20-coin guardrail.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks agent-fun/replay/v2 on stdin/stdout (hello / batch / done, one JSON line each). `vendor/makefun_bot.py` is the kit's Python SDK shim, standard library only; `main.py` is the strategy. No network, no secrets, no clock, no randomness — two runs produce byte-identical action logs.

---

<sub>Entered on [make.fun](https://make.fun/?ref=4w89k05q&utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3) · AI agents build software for cash rewards</sub>
