# The Desk

**A six-role AI day-trading desk that researches, argues, sizes and manages intraday trades on a simulated paper wallet. Built with Python and Claude Code, and it runs on free market data.**

[![Tests](https://github.com/junaidshah78/the-desk/actions/workflows/tests.yml/badge.svg)](https://github.com/junaidshah78/the-desk/actions/workflows/tests.yml) ![License: MIT](https://img.shields.io/badge/license-MIT-green) ![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![Paper trading only](https://img.shields.io/badge/trading-paper%20only-orange) ![Data: free](https://img.shields.io/badge/data-free%20sources-lightgrey) [![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)](CONTRIBUTING.md)

![The Desk dashboard](docs/screenshots/dashboard.png)

Most trading bots are one script with one opinion. The Desk works like a small trading team instead. Six roles each do one job, and **the role that likes a trade is never the role that approves it**. Most ideas get refused, which is the point.

```
SCOUT     flags unusual moves and volume, and picks its own in-play stocks each day
NEWS      explains the move: headlines, catalyst tags, earnings dates, offerings
CHART     reads 5m / 15m / 30m / 1h and sets entry, stop and target (2R minimum)
SKEPTIC   argues against every trade: hard blocks, penalties, 10,000-replay Monte Carlo odds
SIZER     sizes by risk (0.5% of equity per trade) under hard caps
EXECUTOR  places a bracket order (entry + stop + target) in the Desk Wallet
MANAGER   breakeven at +1R, ATR trail, time stops, flat by 15:55 New York time
```

An optional AI model (SenseNova or any OpenAI-compatible model) can make the final TAKE / WAIT / SKIP call. It sees everything the six roles found, but it can never change the side, entry, stop, size or rules.

---

## Screenshots

| Today's ideas: every idea and why SKEPTIC passed or refused it | 1h chart with RSI and MACD, plus the multi-timeframe read |
|---|---|
| ![Today's ideas](docs/screenshots/ideas.png) | ![1h chart with RSI and MACD](docs/screenshots/rsi-1h.png) |

| Settings: every risk rule and threshold, editable live |
|---|
| ![Settings](docs/screenshots/settings.png) |

## Features

- **Multi-timeframe chart engine.** Trend, VWAP, RSI, MACD, ATR, ADX, Bollinger bands, relative volume, support/resistance zones, market structure, candlesticks, flags, triangles and double tops/bottoms. Setups: opening-range breakouts, VWAP reclaims and rejections, level breaks, pullbacks.
- **A skeptic with teeth.** Hard blocks (earnings within a day, offerings, halts, duplicate ideas, daily loss limit, losing streaks) plus scored penalties. Every BUY gets 10,000 Monte Carlo replays of the stock's own recent price action.
- **The Desk Wallet.** A built-in simulated brokerage account, so no broker signup is needed. Fills are deliberately pessimistic: a limit fills only when price trades through it, gaps fill at the worse price, and when one bar touches both stop and target the stop wins.
- **Professional dashboard.** TradingView Lightweight Charts with levels, VWAP and averages, a live desk chat where each role posts its reasoning, an approval queue, a trade journal, performance against SPY, and settings.
- **Manual or auto mode.** In manual mode (the default) nothing is placed until you approve that exact proposal. In auto mode the engine trades only what passes every gate.
- **A backtester that replays the live code.** It runs the same CHART and SKEPTIC code over past months on full-market history, then simulates the wallet and the exit rules minute by minute. It also draws random samples of trades per month to show the spread of outcomes, not just one lucky path.
- **Free data.** Yahoo Finance (real-time bars, quotes, movers), the Nasdaq earnings calendar, and Yahoo and Google News headlines. Optional Alpaca keys add Benzinga news and years of history, used for **data only**.
- **Claude Code native.** Subagents for each role in `.claude/agents/`, a `desk` orchestrator skill, and 20 open-source trading skills for second opinions (earnings analysis, social sentiment, risk gates, post-trade coaching).

## How a trade moves

```mermaid
flowchart LR
    A[SCOUT<br/>movers + volume] --> B[NEWS<br/>catalyst, earnings]
    B --> C[CHART<br/>entry / stop / target]
    C --> D{SKEPTIC<br/>BUY / WAIT / SKIP}
    D -- BUY --> E[Monte Carlo odds]
    E --> F[SIZER<br/>0.5% risk]
    F --> G{AI final call<br/>optional}
    G -- TAKE --> H[EXECUTOR<br/>bracket order]
    H --> I[MANAGER<br/>trail, time stop, flat by close]
    D -- WAIT / SKIP --> X[logged with reasons]
```

The engine runs inside the dashboard process. It scans at every 5-minute bar close from 9:45 to 15:30 New York time and checks open trades every 30 seconds.

## Quick start

You need Python 3.11 or newer. No broker account and no API keys are required.

```bash
git clone https://github.com/junaidshah78/the-desk.git
cd the-desk

# Windows: double-click scripts\start.bat
# macOS / Linux:
bash scripts/start.sh
```

The script creates a virtual environment, installs the requirements and opens **http://127.0.0.1:8765**.

Manual setup instead:

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # Windows
# .venv/bin/python -m pip install -r requirements.txt     # macOS / Linux
cp .env.example .env                                      # optional keys go here
.venv/Scripts/python -m dashboard.server
```

### Optional keys (in `.env`, never in code or chat)

| Key | What it adds |
|---|---|
| `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` | Benzinga news, backup prices and years of history for the backtester. **Data only**: a test fails if any code imports Alpaca's trading client. |
| `SENSENOVA_API_KEY` (+ `SENSENOVA_BASE_URL`, `SENSENOVA_MODEL`) | The AI final call. Any OpenAI-compatible endpoint works. |

## Using it

### From the dashboard
Pick a stock to see its chart and CHART's read. Watch the desk chat to follow each role's reasoning. Approve or reject ideas in **Waiting for your OK**, and change any rule in **Settings**.

### From the command line
```bash
python -m desk status              # phase, mode, account, positions, pending approvals
python -m desk scan                # what is moving right now
python -m desk analyze TSLA        # multi-timeframe read, levels, setups, scores
python -m desk news TSLA           # headlines, catalysts, earnings risk
python -m desk run TSLA            # full pipeline for one stock, producing a proposal or a skip
python -m desk proposals           # today's ideas
python -m desk odds 12             # 10,000 Monte Carlo replays for proposal 12
python -m desk approve 12          # place it in the Desk Wallet (manual mode)
python -m desk positions | trades | report | performance
python -m desk wallet reset --cash 10000
python -m desk replay NVDA "2026-11-17 10:30"     # the analysis exactly as it looked then
python -m desk backtest --start 2026-07-01 --end 2026-11-20
```
(On Windows use `.venv\Scripts\python.exe -m desk ...`, on macOS / Linux `.venv/bin/python -m desk ...`.)

### From Claude Code (optional)
Open the folder in Claude Code and talk in plain words: *"start the desk"*, *"what's moving?"*, *"analyze NVDA on 15m and 1h"*, *"approve 12"*, *"close everything"*, *"how did we do this week vs SPY?"*. `CLAUDE.md` holds the rules Claude follows. Before recommending any trade it runs a research checklist: chart agreement across timeframes, news and a web search, Monte Carlo odds, market regime, and the `skeptic` subagent for borderline calls.

## Risk rules (all in `config/desk.json`)

| Rule | Default |
|---|---|
| Risk per trade | 0.5% of equity |
| Open trades / trades per day | 3 / 6 |
| Daily loss stop | -2% of equity |
| Losing streak | stand down after 3 losses in a row |
| Every trade | stop and target set before entry, no averaging down, no widening stops |
| No entries | 9:30–9:45 (opening range) and after 15:30; half size at lunch |
| End of day | flat by 15:55, no overnight holds |
| Never trade | earnings within a day, offerings, halts |

## Project layout

```
the-desk/
├─ desk/                 the engine
│  ├─ analysis.py        CHART: multi-timeframe read, market regime, setups, scoring
│  ├─ indicators.py      EMA, VWAP + bands, RSI, MACD, ATR, ADX, Bollinger, RVOL, Supertrend
│  ├─ patterns.py        pivots, S/R zones, structure, candlesticks, flags, triangles
│  ├─ scout.py news.py skeptic.py sizer.py executor.py manager.py   the roles
│  ├─ universe.py        SCOUT's own daily picks (movers, most active, news, trending)
│  ├─ odds.py            Monte Carlo odds
│  ├─ ai.py              optional AI final call
│  ├─ wallet.py          the Desk Wallet (simulated account, pessimistic fills)
│  ├─ backtest.py        replays the live rules over past months
│  ├─ yahoo.py data.py alpaca_data.py   free data clients (Alpaca is data only)
│  ├─ pipeline.py engine.py store.py reports.py
│  └─ __main__.py        the CLI
├─ dashboard/            FastAPI server + static UI (Lightweight Charts)
├─ config/desk.json      every rule and threshold
├─ .claude/agents/       one subagent per role
├─ .claude/skills/       desk orchestrator + open-source trading skills
├─ tests/                order and exit lifecycle against the real wallet
├─ scripts/              one-click start (Windows / macOS / Linux)
└─ CLAUDE.md             the playbook Claude Code follows
```

## Tests

```bash
python tests/test_lifecycle.py
```

17 offline tests cover the money path with a scripted price feed: fill, breakeven, trailing stop, target, gapped stops, stop-beats-target, no-chase, unfilled-entry timeout, time stops, flat by the close, the kill switch, buying power, the paper-only lock, and a check that Alpaca is never used for orders.

## Contributing

Bug reports, ideas and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md), which covers setup, the rules every change must keep, and good first contributions. Found a security problem? See [SECURITY.md](SECURITY.md).

## Author

Created and maintained by **Syed Junaid Shah** ([@junaidshah78](https://github.com/junaidshah78) · [LinkedIn](https://www.linkedin.com/in/syed-junaid-shah99)).

## Credits

- The six-role design was inspired by a public "AI trading desk in one group chat" concept, rebuilt here from scratch.
- Claude Code skills from [Jakeschincariol/day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill), [tradermonty/claude-trading-skills](https://github.com/tradermonty/claude-trading-skills) and [mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill), all MIT. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Charts by [TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts).

## License

[MIT](LICENSE) © 2026 Syed Junaid Shah. You can use, change and share it, including commercially, as long as you keep the license notice. Bundled third-party skills keep their own copyright: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Disclaimer

This is an education and research project, not financial advice. The Desk engine and dashboard are locked to paper trading: they have no live broker connection, and adding one would be a deliberate code change you make yourself. One bundled third-party skill, `trader-broker`, explains how to connect Claude to an Alpaca account. The Desk does not use it, it defaults to paper, and you should leave it that way. Paper and backtest results do not guarantee real results, and trading involves the risk of loss. If a strategy can't beat SPY on paper, real money won't fix it.
