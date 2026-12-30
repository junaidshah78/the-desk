"""The desk's heartbeat. Runs in the dashboard process (or alone with `python -m desk engine`).

Schedule (New York time, trading days):
  08:30  premarket brief: regime, gaps, news on the watchlist, key levels
  09:30  opening range forms; no entries until 09:45
  09:45+ on every 5-minute bar close: SCOUT scan, then CHART/NEWS/SKEPTIC/SIZER on every watchlist name
  11:30-13:30  lunch: higher bar, half size
  15:30  no new entries
  15:55  MANAGER flattens everything
  16:15  end-of-day report
Every loop (30 s): MANAGER syncs fills, trails stops, enforces time stops; pending proposals expire.
"""

from __future__ import annotations

import threading
import time
import traceback

from . import analysis, wallet, clock, config, data, manager, news, pipeline, scout, store, universe


class Engine:
    def __init__(self):
        self.thread: threading.Thread | None = None
        self.stop_evt = threading.Event()
        self.last_scan_bar: str | None = None
        self.status = {"running": False, "phase": None, "last_loop": None, "last_scan": None, "error": None,
                       "scanning": False, "last_scan_summary": None}
        self._scan_lock = threading.Lock()

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, name="desk-engine", daemon=True)
        self.thread.start()
        self.status["running"] = True
        store.post("DESK", "Engine started.", kind="system")

    def stop(self):
        self.stop_evt.set()
        self.status["running"] = False
        store.post("DESK", "Engine stopped.", kind="system")

    def halted(self) -> bool:
        return bool(store.kv_get("halted", False))

    # ------------------------------------------------------------------ loop
    def _run(self):
        while not self.stop_evt.is_set():
            cfg = config.load()
            try:
                self.loop_once(cfg)
                self.status["error"] = None
            except Exception as e:
                self.status["error"] = f"{type(e).__name__}: {e}"
                traceback.print_exc()
            self.stop_evt.wait(cfg["engine"].get("loop_seconds", 30))

    def loop_once(self, cfg: dict):
        now = clock.now()
        ph = clock.phase(cfg, now)
        self.status.update(phase=ph, last_loop=now.isoformat())
        day = now.date().isoformat()
        # equity snapshot every 5 minutes
        if wallet.connected() and int(now.timestamp()) // 300 != store.kv_get("eq_slot", 0):
            try:
                a = wallet.account()
                store.record_equity(a["equity"], a["cash"], a["day_pnl"])
                store.kv_set("eq_slot", int(now.timestamp()) // 300)
            except Exception:
                pass
        if ph == "premarket" and not store.kv_get(f"premarket:{day}"):
            store.kv_set(f"premarket:{day}", True)
            self.premarket_brief(cfg)
        if ph in ("opening_range", "prime", "lunch", "afternoon", "no_new_entries", "flatten"):
            manager.tick(cfg)
            self.expire_proposals(cfg)
        elif store.open_trades() or store.trades(status="closing"):
            manager.tick(cfg)                 # finish closes / catch a trade left open while the PC slept
        else:
            try:
                wallet.process()              # expire day orders after the close
            except Exception:
                pass
        if ph in ("prime", "lunch", "afternoon") and not self.halted():
            bar = now.replace(second=0, microsecond=0)
            bar_id = f"{day} {bar.hour:02d}:{bar.minute - bar.minute % 5:02d}"
            # run once per 5-minute bar, 20+ seconds after it closes so the data has caught up
            if bar_id != self.last_scan_bar and now.second >= 20 and (now.minute % 5) in (0, 1, 2):
                self.last_scan_bar = bar_id
                self.scan_cycle(cfg)
        if now.hour == 16 and now.minute >= 15 and clock.is_trading_day(now.date()) and not store.kv_get(f"eod:{day}"):
            store.kv_set(f"eod:{day}", True)
            self.eod_report(cfg)

    # ------------------------------------------------------------------ jobs
    def scan_cycle(self, cfg: dict | None = None, force: bool = False) -> list[dict]:
        cfg = cfg or config.load()
        if not self._scan_lock.acquire(blocking=False):
            return []
        try:
            self.status["scanning"] = True
            data.clear_cache()
            # SCOUT picks today's in-play stocks on its own (movers, most active, news) every 30 minutes
            slot = f"{clock.today_str()}:{clock.now().hour}:{clock.now().minute // 30}"
            if cfg["scout"].get("auto_pick", True) and store.kv_get("auto_pick_slot") != slot:
                store.kv_set("auto_pick_slot", slot)
                try:
                    universe.pick(cfg)
                except Exception as e:
                    store.post("DESK", f"auto stock picking failed: {e}", kind="error")
            symbols = universe.active_symbols(cfg)
            flags = {f["symbol"]: f for f in scout.scan(cfg, symbols=symbols)}
            regime = analysis.market_regime(cfg)
            store.kv_set("regime", regime)
            acct = None
            if wallet.connected():
                try:
                    acct = wallet.account()
                except Exception:
                    acct = None
            results = []
            proxies = set(cfg.get("market_proxies", []))
            for sym in symbols:
                if sym in proxies and sym not in flags:
                    continue
                try:
                    r = pipeline.run(sym, cfg, regime, flags.get(sym), quiet_if_no_setup=True, account=acct)
                    results.append({k: v for k, v in r.items() if k != "analysis"})
                    if r.get("status") == "submitted" and acct:
                        acct = wallet.account()
                except Exception as e:
                    store.post("DESK", f"{sym}: pipeline error {type(e).__name__}: {e}", sym, kind="error")
            self.status["last_scan"] = clock.now().isoformat()
            self.status["last_scan_summary"] = {
                "names": len(results), "flags": len(flags),
                "ideas": sum(1 for r in results if r.get("proposal_id")),
                "pending": sum(1 for r in results if r.get("status") == "pending"),
                "placed": sum(1 for r in results if r.get("status") == "submitted"),
            }
            n_setups = sum(1 for r in results if r.get("proposal_id"))
            if force or n_setups:
                store.post("DESK", f"Scan done: {len(results)} names, {len(flags)} flags, {n_setups} setups. "
                           f"Regime {regime['regime']} ({regime['score']:+.2f}).", kind="system")
            return results
        finally:
            self.status["scanning"] = False
            self._scan_lock.release()

    def expire_proposals(self, cfg: dict):
        now = time.time()
        for p in store.proposals(day=clock.today_str(), status="pending"):
            if p.get("expires_ts") and now > p["expires_ts"]:
                store.update_proposal(p["id"], status="expired")
                store.post("EXECUTOR", f"#{p['id']} {p['symbol']} expired without approval. The setup is stale.", p["symbol"])

    def premarket_brief(self, cfg: dict):
        try:
            if cfg["scout"].get("auto_pick", True):
                try:
                    universe.pick(cfg)
                except Exception as e:
                    store.post("DESK", f"auto stock picking failed: {e}", kind="error")
            regime = analysis.market_regime(cfg)
            store.kv_set("regime", regime)
            snaps = data.snapshot(cfg["watchlist"])
            prox = " ".join(f"{s} {v['change_pct']:+.2f}%" for s, v in regime["proxies"].items() if v.get("change_pct") is not None)
            store.post("DESK", f"Premarket brief. Regime {regime['regime']} ({regime['score']:+.2f}). {prox}. "
                       "Entries open at 9:45 after the opening range.", kind="brief", data=regime)
            movers = sorted(snaps.values(), key=lambda v: -abs(v.get("change_pct") or 0))[:5]
            for m in movers:
                nb = news.brief(m["symbol"], hours=16)
                store.post("NEWS", f"{m['symbol']} {m['change_pct']:+.2f}% vs prior close: {nb['reason']}"
                           + (" EARNINGS AHEAD." if nb["earnings_upcoming"] else ""), m["symbol"])
        except Exception as e:
            store.post("DESK", f"premarket brief failed: {e}", kind="error")

    def eod_report(self, cfg: dict):
        from . import reports
        try:
            r = reports.day_report(clock.today_str())
            store.post("EXECUTOR", r["text"], kind="eod", data=r)
        except Exception as e:
            store.post("DESK", f"EOD report failed: {e}", kind="error")


ENGINE = Engine()


def kill_switch(reason: str = "kill switch") -> dict:
    """Halt new entries, cancel the desk's working orders and close the desk's positions (never anything else)."""
    store.kv_set("halted", True)
    res = {"halted": True}
    if wallet.connected():
        closed, errors = [], []
        for t in store.open_trades():
            try:
                if t["status"] == "submitted":
                    wallet.cancel(t["entry_order_id"])
                    store.update_trade(t["id"], status="cancelled", exit_reason=reason)
                else:
                    o = wallet.close(t["symbol"])
                    store.update_trade(t["id"], status="closing", exit_reason=reason, exit_order_id=o["id"] if o else None)
                closed.append(t["symbol"])
            except Exception as e:
                errors.append(f"{t['symbol']}: {e}")
        res.update(closed=closed, errors=errors)
    store.post("DESK", f"KILL SWITCH: {reason}. Desk orders cancelled, desk positions closed, new entries halted. "
               "Positions the desk did not open were left alone.", kind="system")
    return res


def resume() -> None:
    store.kv_set("halted", False)
    store.post("DESK", "Desk resumed. New entries allowed.", kind="system")
