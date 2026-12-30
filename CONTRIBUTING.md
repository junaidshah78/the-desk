# Contributing to The Desk

Thanks for helping. Bug reports, ideas, docs and code are all welcome, and small pull requests are the easiest to review.

## Set up

You need Python 3.11 or newer. No API keys are required.

```bash
git clone https://github.com/<your-username>/the-desk.git   # your fork
cd the-desk
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt          # Windows: .venv\Scripts\python
.venv/bin/python tests/test_lifecycle.py
.venv/bin/python -m dashboard.server                         # http://127.0.0.1:8765
```

## Make a change

1. Open an issue first for anything large, so we agree on the approach.
2. Fork the repo and create a branch: `git checkout -b fix-short-description`.
3. Make the change. Add or update a test if it touches orders, fills, exits or risk limits.
4. Run `python tests/test_lifecycle.py`. All tests must pass.
5. Open a pull request that says what changed and why.

## Rules every change must keep

- **Paper only.** No live broker connection and no import of a trading client. A test enforces this.
- **Every trade has a stop and a target before entry.** No averaging down and no widening stops.
- **Pessimistic fills.** Don't make the simulated wallet kinder than a real market.
- **The role that likes a trade never approves it.** SKEPTIC stays independent of CHART.
- **No secrets.** Keys live only in `.env`, which git ignores. Never paste one in an issue or pull request.
- **No profit claims.** Share backtests with their dates, settings and losing periods.

## Good first contributions

- Tests for the indicators in `desk/indicators.py` and the patterns in `desk/patterns.py`
- New chart setups in `desk/analysis.py`, with backtest results
- Another free data source behind `desk/data.py`
- Dashboard accessibility and mobile layout
- Clearer docs, especially for macOS and Linux

## Third-party skills

Everything in `.claude/skills/` except `desk/` is copied from other MIT projects. Please send fixes for those to the original repositories listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

By contributing, you agree that your work is released under the [MIT License](LICENSE).
