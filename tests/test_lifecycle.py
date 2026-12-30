"""Offline test of the money path with the real Desk Wallet and a scripted price feed:
proposal -> bracket order -> fill -> breakeven -> trailing stop -> exit -> P&L/R in the journal and the wallet.
Also: pessimistic fills (touch is not a fill, gaps fill worse, stop beats target in one bar, no filling on
old prints), no-chase, unfilled-entry timeout, time stop, flat by the close, leftover trades, kill switch, reset.

    .venv/Scripts/python.exe -m pytest tests -q      (or: .venv/Scripts/python.exe tests/test_lifecycle.py)
"""

import datetime as dt
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from desk import clock, config, data, engine, executor, manager, store, wallet  # noqa: E402


class Feed:
    """Scripted 1-minute bars. Bar i starts at the minute after the test began + i minutes."""

    def __init__(self):
        self.base = (time.time() // 60 + 1) * 60
        self.rows, self.last = [], 100.0
        self.t = time.time()                  # "now" for the wallet: moves to the end of each new bar

    def bar(self, o, h, l, c, minute=None):
        ts = self.base + 60 * (len(self.rows) if minute is None else minute)
        self.rows.append((ts, o, h, l, c))
        self.rows.sort()
        self.last = c
        self.t = max(self.t, ts + 59)

    def frame(self):
        if not self.rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        idx = pd.to_datetime([r[0] for r in self.rows], unit="s", utc=True).tz_convert(clock.NY)
        return pd.DataFrame({"open": [r[1] for r in self.rows], "high": [r[2] for r in self.rows],
                             "low": [r[3] for r in self.rows], "close": [r[4] for r in self.rows],
                             "volume": [1000.0] * len(self.rows)}, index=idx)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        store.DB_PATH = Path(self.tmp) / "t.db"
        store.DATA_DIR = Path(self.tmp)
        store._local.conn = None
        store._initialized = False
        wallet._ready = False
        self.feed = f = Feed()
        wallet._now = lambda: f.t
        data.bars = lambda sym, tf="5Min", days=None: f.frame() if tf == "1Min" else pd.DataFrame()
        data.last_price = lambda sym: f.last
        data.snapshot = lambda syms: {s: {"price": f.last} for s in syms}
        data.bars_multi = lambda syms, tf="5Min", days=None: {}
        self.phase = "prime"
        clock.phase = lambda cfg, t=None: self.phase
        clock.entries_allowed = lambda cfg, t=None: self.phase in ("prime", "lunch", "afternoon")
        clock.is_open = lambda t=None: True
        real_now = dt.datetime.now(clock.NY)
        clock.now = lambda: real_now.replace(hour=11, minute=0)
        self.cfg = config.load()
        wallet.reset(100_000)                 # the test wallet, independent of the user's own balance
        self.cash0 = wallet.account()["cash"]

    def proposal(self, side="long", entry=100.0, stop=99.0, target=102.5, qty=50, tf="15Min"):
        return store.add_proposal({"symbol": "TEST", "side": side, "setup": "orb_breakout", "timeframe": tf,
                                   "entry": entry, "stop": stop, "target": target, "qty": qty, "score": 80,
                                   "verdict": "BUY", "status": "pending", "analysis": {"timeframes": {"5Min": {"atr": 0.4}}},
                                   "skeptic": {}, "expires_ts": time.time() + 600})

    def trade(self):
        return store.trades()[0]

    def open_long(self):
        self.feed.last = 100.2                       # above the 100 limit: not filled on submit
        executor.submit(self.proposal(), "test")
        self.assertEqual(self.trade()["status"], "submitted")
        self.feed.bar(100.2, 100.3, 99.95, 100.1)    # trades through 100 -> filled at 100
        manager.tick(self.cfg)
        t = self.trade()
        self.assertEqual(t["status"], "open")
        self.assertAlmostEqual(t["entry_price"], 100.0)
        return t

    # ---------------------------------------------------------------- the full winning path
    def test_long_breakeven_trail_target(self):
        self.open_long()
        self.feed.bar(100.1, 101.2, 100.8, 101.1)    # +1.1R -> stop to breakeven
        manager.tick(self.cfg)
        t = self.trade()
        self.assertAlmostEqual(t["stop"], 100.01, places=2)
        self.assertAlmostEqual(wallet.get_order(t["stop_order_id"])["stop_price"], 100.01, places=2)
        self.feed.bar(101.1, 101.85, 101.5, 101.8)   # +1.8R -> trail 1x ATR (0.4)
        manager.tick(self.cfg)
        self.assertAlmostEqual(self.trade()["stop"], 101.4, places=2)
        self.feed.bar(101.9, 102.6, 101.9, 102.4)    # trades through the 102.5 target
        manager.tick(self.cfg)
        t = self.trade()
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["exit_reason"], "target hit")
        self.assertAlmostEqual(t["pnl"], 2.5 * 50, places=2)
        self.assertAlmostEqual(t["r_multiple"], 2.5, places=2)
        a = wallet.account()
        self.assertAlmostEqual(a["cash"], self.cash0 + 125, places=2)
        self.assertAlmostEqual(a["equity"], a["cash"], places=6)
        self.assertEqual(wallet.positions(), [])
        self.assertEqual(wallet.get_order(t["stop_order_id"])["status"], "canceled")   # OCO

    # ---------------------------------------------------------------- pessimistic fills
    def test_short_stop_gapped_fills_worse(self):
        self.feed.last = 99.8
        executor.submit(self.proposal(side="short", entry=100.0, stop=101.0, target=97.5), "test")
        self.feed.bar(99.9, 100.1, 99.8, 99.9)       # trades through 100 on the upside -> short filled at 100
        manager.tick(self.cfg)
        self.assertEqual(self.trade()["status"], "open")
        self.feed.bar(101.5, 101.8, 101.3, 101.6)    # gaps over the 101 stop
        manager.tick(self.cfg)
        t = self.trade()
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["exit_reason"], "stop loss")
        self.assertGreater(t["exit_price"], 101.5)    # filled at the gap + costs, not at 101
        self.assertLess(t["pnl"], -50)
        self.assertAlmostEqual(wallet.account()["cash"], self.cash0 + t["pnl"], places=2)

    def test_stop_beats_target_in_the_same_bar(self):
        self.open_long()
        self.feed.bar(100.1, 103.0, 98.5, 102.0)     # one wild bar touches both
        manager.tick(self.cfg)
        t = self.trade()
        self.assertEqual(t["exit_reason"], "stop loss")
        self.assertLess(t["pnl"], 0)

    def test_touch_is_not_a_fill(self):
        self.feed.last = 100.2
        executor.submit(self.proposal(), "test")
        self.feed.bar(100.2, 100.3, 100.0, 100.1)    # low exactly at the limit: not first in line
        manager.tick(self.cfg)
        self.assertEqual(self.trade()["status"], "submitted")

    def test_no_fill_on_prices_before_the_order(self):
        self.feed.last = 100.2
        self.feed.bar(100.0, 100.1, 99.0, 100.2, minute=-3)     # printed before the order existed
        executor.submit(self.proposal(), "test")
        manager.tick(self.cfg)
        self.assertEqual(self.trade()["status"], "submitted")

    def test_marketable_entry_pays_the_spread(self):
        self.feed.last = 99.9                         # already below the 100 buy limit
        executor.submit(self.proposal(), "test")
        manager.tick(self.cfg)
        t = self.trade()
        self.assertEqual(t["status"], "open")
        self.assertGreater(t["entry_price"], 99.9)    # paid half the spread + slippage
        self.assertLessEqual(t["entry_price"], 100.0)

    # ---------------------------------------------------------------- desk rules
    def test_no_chase(self):
        pid = self.proposal()
        self.feed.last = 100.5                        # 0.5R past the entry
        with self.assertRaises(ValueError):
            executor.submit(pid, "test")
        self.assertEqual(store.get_proposal(pid)["status"], "expired")

    def test_unfilled_entry_cancelled(self):
        self.feed.last = 100.2
        executor.submit(self.proposal(), "test")
        t = self.trade()
        store.update_trade(t["id"], submitted_ts=time.time() - 3600)
        manager.tick(self.cfg)
        self.assertEqual(self.trade()["status"], "cancelled")
        self.assertEqual(wallet.get_order(t["entry_order_id"])["status"], "canceled")

    def test_time_stop(self):
        t = self.open_long()
        store.update_trade(t["id"], entry_ts=time.time() - 100 * 60)   # 15m setups: 90 min max
        self.feed.last = 100.4
        manager.tick(self.cfg)
        manager.tick(self.cfg)
        t = self.trade()
        self.assertEqual(t["status"], "closed")
        self.assertIn("time stop", t["exit_reason"])
        self.assertLess(t["exit_price"], 100.4)       # market exit pays the spread

    def test_flat_by_close(self):
        self.open_long()
        self.phase = "flatten"
        manager.tick(self.cfg)
        manager.tick(self.cfg)
        t = self.trade()
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["exit_reason"], "flat by the close")
        self.assertEqual(wallet.positions(), [])

    def test_leftover_trade_from_yesterday_is_closed(self):
        t = self.open_long()
        store.update_trade(t["id"], day="2000-01-03")
        manager.tick(self.cfg)
        manager.tick(self.cfg)
        self.assertEqual(self.trade()["status"], "closed")
        self.assertIn("left over", self.trade()["exit_reason"])

    def test_kill_switch(self):
        self.open_long()
        engine.kill_switch("test")
        self.assertTrue(store.kv_get("halted"))
        self.assertEqual(wallet.positions(), [])
        self.assertTrue(engine.ENGINE.halted())

    def test_entries_blocked_outside_window(self):
        pid = self.proposal()
        self.phase = "no_new_entries"
        with self.assertRaises(ValueError):
            executor.submit(pid, "test")

    def test_buying_power(self):
        self.feed.last = 100.2
        with self.assertRaises(wallet.BrokerError):
            wallet.submit_bracket("TEST", "long", 1_000_000, 100, 99, 102.5)

    def test_reset_only_when_flat(self):
        self.open_long()
        with self.assertRaises(wallet.BrokerError):
            wallet.reset(5000)
        engine.kill_switch("test")
        a = wallet.reset(5000)
        self.assertEqual(a["equity"], 5000)
        self.assertEqual(a["total_pnl"], 0)

    def test_alpaca_is_data_only(self):
        """No desk or dashboard code may import Alpaca's trading client: Alpaca is a data source only."""
        root = Path(__file__).resolve().parent.parent
        for f in list((root / "desk").glob("*.py")) + list((root / "dashboard").glob("*.py")):
            src = f.read_text(encoding="utf-8")
            self.assertNotIn("alpaca.trading", src, f"{f.name} imports Alpaca trading")
            self.assertNotIn("TradingClient", src, f"{f.name} uses Alpaca's TradingClient")

    def test_paper_lock(self):
        with self.assertRaises(ValueError):
            c = config.load()
            c["paper"] = False
            config.save(c)


if __name__ == "__main__":
    unittest.main(verbosity=2)
