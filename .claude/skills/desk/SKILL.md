---
name: desk
description: >-
  Run the six-role AI day-trading desk (Scout, News, Chart, Skeptic, Sizer, Executor + Manager) on the Desk
  Wallet (simulated paper money) for 15m/30m/1h intraday setups. Use when the user says "start the desk", "run the desk",
  "what's moving", "find me a trade", "analyze <ticker>", "review the desk", "approve <id>", "how are my
  trades", "close <ticker>", "kill switch", "day report", "how did we do", or anything about managing the
  trading day.
argument-hint: "[start | review | analyze TICKER | approve ID | report]"
---

# desk — the head trader's playbook

All commands: `.venv/Scripts/python.exe -m desk <cmd>` from the project root. Read CLAUDE.md for the hard rules.

## "start the desk" / beginning of the day
1. `desk status` — confirm `broker_connected: true`, the phase, the mode, and that `halted` is false.
   Trades go to the Desk Wallet (`desk wallet` shows balance and fills); no broker or broker keys exist.
2. Make sure the dashboard (and so the engine) is running: `scripts\start.ps1` in a separate terminal, or
   start it in the background with `.venv/Scripts/python.exe -m dashboard.server`.
3. `desk regime` and `desk scan` — summarize the tape in 3 lines: regime, leaders/laggards, who is moving and why.
4. Before 09:45 ET: no entries. Use the time to read news on the top movers (`desk news SYM`) and post a
   game plan to the feed: `desk post CLAUDE "Game plan: ..."`.

## "review the desk" / a proposal is pending
For every pending proposal (`desk status` → `pending`), run the deep-research checklist in CLAUDE.md:
show → analyze → news + web search → (last30days if the name is hyped) → odds → regime → verdict.
Spawn the `skeptic` subagent for an independent case against the trade when the call is close.
Then `desk research <id> --verdict ... --notes ...` and present it to the user. In manual mode, ask:
"Approve #<id>? (yes/no)". Only an explicit yes for that id is approval → `desk approve <id>`.

## "find me a trade" / "what do you see in X"
`desk analyze X` → explain the multi-timeframe read: trend on 15m/30m/1h, VWAP, key levels above/below,
patterns, and the best setup with entry/stop/target/R and its score breakdown. If no setup: say what would
make one (e.g. "a 15m close above 382.10 with volume flips it to a breakout long, stop 379.80").
`desk run X` creates a proposal if the full pipeline agrees.

## While trades are open
`desk positions` and `desk feed --n 20`. MANAGER moves stops (breakeven at +1R, trail from +1.5R), enforces
time stops and flattens at 15:55. Report R-multiples, not just dollars. If the user wants out: `desk close SYM`.
Emergencies: `desk kill` (cancels everything, flattens, halts), `desk resume` to re-enable.

## End of day
`desk report` → the day log. `desk performance --days 30` weekly. Compare with SPY. Use the
trade-performance-coach / signal-postmortem skills to find which setups earn and which to cut, and suggest
config changes (never apply them without the user's OK).

## Tuning (only on request)
`desk set skeptic.buy_threshold 75`, `desk set risk.risk_per_trade_pct 0.25`, `desk set watchlist '["NVDA","TSLA"]'`,
`desk mode auto` (paper trades placed automatically when every gate passes).
