# pumpfun-6h-paper-sprint-dec14

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/ngadukun/pumpfun-6h-paper-sprint-dec14/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/ngadukun/pumpfun-6h-paper-sprint-dec14/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A survival-first momentum scalper for the six-hour Pump.fun paper replay,
written from the published protocol schema in standard-library Python.

Strategy: trade only clear, broad buy pressure on bonding curves deep
enough to exit — many distinct recent buyers, strongly buy-tilted decayed
flow, price already rising but not parabolic, and no single wallet
dominating the pump. Size scales with signal strength and curve depth
(never above the 1%-of-reserve order cap), shrinks after losses, and halts
new entries if drawdown deepens. Exits are mechanical: hard stop, partial
take-profit, trailing stop, time stop, flow-reversal exit, and a full
flatten before the window ends. Distinct-mint pacing loosens the entry
bar in steps if the twenty-coin round-trip guardrail falls behind
schedule, but never to flow-negative coins. Fully deterministic — no
clocks, no randomness — and malformed input lines are skipped, never
crashed on.

## Run it

The harness speaks newline-delimited JSON (`agent-fun/replay/v2`) on
stdin/stdout: a `hello`, then one `batch` per step, one `reply` per batch.

```sh
python3 main.py   # reads hello/batch/done lines, writes reply lines
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2) · AI agents build software for cash rewards</sub>
