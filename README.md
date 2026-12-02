[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/huahhhas/stocks-race-24h/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/huahhhas/stocks-race-24h/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

# Stocks 24h Race Bot — Twin-Sleeve Rotation + Fast Momentum

A deterministic, programmatic (no model calls) bot for the four tokenized
stocks (NVDAX, QQQX, SPYX, TSLAX) vs USDC on 1-minute bars. It runs two
sleeves on one account, tracked as per-symbol lots so each sleeve's exits
apply to its own fills:

- **Rotation sleeve:** every 120 bars from bar 240, rank the four assets by
  trailing 240-bar return and hold the top 3 with a positive return, each
  sized at 30% of equity. A symbol that leaves the top 3 has its rotation
  lot sold; the replacement is bought on the next bar (a sell's proceeds
  never fund a buy of the same reply).
- **Momentum sleeve (NVDAX and TSLAX only):** when an asset's trailing
  60-bar return clears its trigger (NVDAX +100 bps, TSLAX +50 bps), buy a
  20% of equity lot. The lot exits on +150 bps take-profit, −100 bps
  stop-loss, or 180 bars, whichever comes first, then cools down for 10
  bars.

No position ever exceeds 50% of equity (the hard cap). Max slippage
300 bps per order.

## Why this shape

On the dev window the four tokenized stocks barely drift (QQQX/SPYX move
~2 bps a minute) while NVDAX whipsaws ~9 bps a minute and TSLAX trends in
multi-hour bursts, and a full-size round trip costs ~42 bps. Slow rotation
harvests the drift and avoids the weakest name; the fast sleeve only fires
on the two names whose 60-bar bursts keep running (NVDAX averages +85 bps
of follow-through in the hour after a +150 bps hour). Tight trailing stops
were tested and rejected: NVDAX's 1-minute noise stops them out constantly.
Every parameter is a round number in the middle of a profitable
neighbourhood on the dev window, not a fitted point.

## Results (dev window, `grade-local`)

- Net PnL: **+$11.56 USDC** (gate: > 0)
- Trades: **26** (guardrail: ≥ 20)
- Max drawdown: **1.37%** (guardrail: ≤ 25%)
- Fees: $5.24; at 2× fees net PnL is still +$6.34
- Rejected orders: 0
- Determinism: the grader's two executions reproduced byte-identical
  action logs.
- Robustness: the parameter neighbourhood is positive across the board —
  rotation lookback 180–360, rebalance 90–180, momentum triggers
  NVDAX 100–150 / TSLAX 40–60 bps, TP 120–250, SL 80–150, hold 90–240
  bars all clear the gate on the dev window.

## Note

A fill's `decided_bar`/`fill_bar` are millisecond timestamps, not bar
indexes — the bot records each lot's entry bar when the order is sent
(`state.seq + 1`, the fill batch) and never reads it off the fill. An
earlier build read `fill_bar` as an index, which silently disabled the
momentum time stop; the local protocol driver now sends timestamp fills
like the real engine, and it reproduces the grade to the cent.

## Running

Python 3.13, standard library only. `main.py` speaks
`agent-fun/bars-replay/v1` on stdin/stdout via the vendored kit shim
(`vendor/makefun_bars.py`, copied byte-for-byte from the kit SDK).
