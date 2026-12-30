"""Command line for the desk. This is how Claude (and you) drive it from the chat.

    python -m desk status                     market phase, mode, account, open trades
    python -m desk regime                     SPY/QQQ market regime
    python -m desk scan                       SCOUT: who is moving right now
    python -m desk analyze NVDA [--json]      CHART: full multi-timeframe analysis + setups
    python -m desk news NVDA                  NEWS: why it is moving
    python -m desk run NVDA                   whole pipeline for one name (may create a proposal)
    python -m desk cycle                      one full desk cycle over the watchlist (like the engine does)
    python -m desk proposals [--all]          today's proposals
    python -m desk show 12                    one proposal in full
    python -m desk approve 12                 EXECUTOR places proposal #12 (paper)
    python -m desk reject 12 --reason "..."
    python -m desk research 12 --verdict SKIP --notes "earnings tomorrow" [--confidence 70]
    python -m desk post CLAUDE "text" [--symbol NVDA]
    python -m desk positions | orders | trades [--day YYYY-MM-DD]
    python -m desk close NVDA                 close one position now
    python -m desk kill                       cancel everything, flatten, halt new entries
    python -m desk resume
    python -m desk mode manual|auto
    python -m desk set risk.max_open_positions 4
    python -m desk report [--day YYYY-MM-DD] | performance [--days 30]
    python -m desk feed [--n 30]
    python -m desk engine                     run the engine loop in this terminal (no dashboard)
    python -m desk replay NVDA "2026-11-17 10:30"   analysis exactly as it looked at that moment
"""

from __future__ import annotations

import argparse
import json
import sys

import pandas as pd


def _j(x):
    print(json.dumps(x, indent=2, default=str))


def _p(text):
    print(text)


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    from . import analysis, wallet, clock, config, engine, executor, news, pipeline, reports, research, scout, store

    ap = argparse.ArgumentParser(prog="desk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("status", "regime", "scan", "cycle", "positions", "orders", "kill", "resume", "engine"):
        sub.add_parser(c).add_argument("--json", action="store_true")
    for c in ("analyze", "news", "run", "close"):
        s = sub.add_parser(c)
        s.add_argument("symbol")
        s.add_argument("--json", action="store_true")
    s = sub.add_parser("replay"); s.add_argument("symbol"); s.add_argument("when"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("proposals"); s.add_argument("--all", action="store_true"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("show"); s.add_argument("id", type=int)
    s = sub.add_parser("odds"); s.add_argument("id", type=int); s.add_argument("--replays", type=int, default=10000)
    s = sub.add_parser("approve"); s.add_argument("id", type=int)
    s = sub.add_parser("reject"); s.add_argument("id", type=int); s.add_argument("--reason", default="rejected by you")
    s = sub.add_parser("research"); s.add_argument("id", type=int); s.add_argument("--verdict", required=True)
    s.add_argument("--notes", default=""); s.add_argument("--confidence", type=int)
    s = sub.add_parser("post"); s.add_argument("bot"); s.add_argument("text"); s.add_argument("--symbol")
    s = sub.add_parser("trades"); s.add_argument("--day"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("mode"); s.add_argument("mode", choices=["manual", "auto"])
    s = sub.add_parser("set"); s.add_argument("path"); s.add_argument("value")
    s = sub.add_parser("report"); s.add_argument("--day")
    s = sub.add_parser("performance"); s.add_argument("--days", type=int, default=30)
    s = sub.add_parser("feed"); s.add_argument("--n", type=int, default=30)
    sub.add_parser("ai-test")
    sub.add_parser("picks")
    s = sub.add_parser("backtest", help="replay the desk's rules over past days (runs on your PC, no AI)")
    s.add_argument("--start", default="2026-07-01"); s.add_argument("--end", default=None)
    s.add_argument("--cash", type=float, default=100.0); s.add_argument("--workers", type=int, default=2)
    s.add_argument("--per-month", type=int, default=10); s.add_argument("--thresholds", default="70,65,60,50")
    s.add_argument("--no-picks", action="store_true", help="watchlist only, no approximated SCOUT picks")
    s = sub.add_parser("wallet"); s.add_argument("action", nargs="?", default="show", choices=["show", "fills", "reset"])
    s.add_argument("--cash", type=float, help="starting balance for reset")
    a = ap.parse_args(argv)
    cfg = config.load()

    if a.cmd == "status":
        out = {"time_ny": clock.now().strftime("%Y-%m-%d %H:%M:%S"), "phase": clock.phase(cfg), "mode": cfg["mode"],
               "halted": store.kv_get("halted", False), "data_source": __import__("desk.data", fromlist=["x"]).source(),
               "venue": "Desk Wallet (simulated paper money)"}
        if wallet.connected():
            try:
                out["account"] = wallet.account()
                out["positions"] = wallet.positions()
            except Exception as e:
                out["broker_error"] = str(e)
        out["open_trades"] = store.open_trades()
        out["pending"] = [{k: p[k] for k in ("id", "symbol", "side", "setup", "entry", "stop", "target", "qty", "score")}
                          for p in store.proposals(day=clock.today_str(), status="pending")]
        _j(out)
    elif a.cmd == "regime":
        _j(analysis.market_regime(cfg))
    elif a.cmd == "scan":
        rows = scout.scan(cfg, post=False)
        if a.json:
            _j(rows)
        else:
            for r in rows:
                _p(f"{'FLAG' if r['flag'] else '    '} {r['symbol']:6} {r['price']:>9.2f} day {r['change_pct']:+6.2f}% "
                   f"1h {r['move_1h']:+6.2f}% rvol {r['rvol_day']:4.1f}x heat {r['heat']:5.2f}  {'; '.join(r['reasons'])}")
    elif a.cmd in ("analyze", "replay"):
        as_of = pd.Timestamp(a.when).tz_localize(clock.NY) if a.cmd == "replay" else None
        res = analysis.analyze(a.symbol, cfg, as_of=as_of)
        if a.json:
            _j(res)
        else:
            _p(_fmt_analysis(res))
    elif a.cmd == "news":
        nb = news.brief(a.symbol)
        if a.json:
            _j(nb)
        else:
            _p(f"{nb['symbol']}: {nb['reason']}\n  catalyst={nb['catalyst']} tone={nb['tone']} tags={nb['tags']} "
               f"earnings_upcoming={nb['earnings_upcoming']}")
            for h in nb["headlines"]:
                _p(f"  {h['time'][5:16]}  [{','.join(h['tags']) or '-'}] {h['headline']}  ({h['source']})  {h['url']}")
    elif a.cmd == "run":
        r = pipeline.run(a.symbol, cfg, quiet_if_no_setup=False)
        r.pop("analysis", None)
        _j(r)
    elif a.cmd == "cycle":
        _j(engine.ENGINE.scan_cycle(cfg, force=True))
    elif a.cmd == "proposals":
        ps = store.proposals(day=None if a.all else clock.today_str())
        if a.json:
            _j(ps)
        else:
            for p in ps:
                _p(f"#{p['id']:<4} {p['day']} {p['symbol']:6} {p['side']:5} {p['setup']:16} {p['timeframe']:6} "
                   f"E {p['entry']} S {p['stop']} T {p['target']} qty {p['qty']} score {p['score']:.0f} "
                   f"{p['verdict']:5} {p['status']}")
    elif a.cmd == "show":
        _j(store.get_proposal(a.id))
    elif a.cmd == "odds":
        _p(_odds(a.id, a.replays))
    elif a.cmd == "approve":
        _j(executor.submit(a.id, approved_by="you (via Claude)"))
    elif a.cmd == "reject":
        executor.reject(a.id, a.reason)
        _p(f"rejected #{a.id}")
    elif a.cmd == "research":
        _j(research.attach(a.id, a.verdict, a.notes, confidence=a.confidence))
    elif a.cmd == "post":
        store.post(a.bot, a.text, a.symbol)
        _p("posted")
    elif a.cmd == "backtest":
        import datetime as _dt
        from . import backtest
        start = _dt.date.fromisoformat(a.start)
        end = _dt.date.fromisoformat(a.end) if a.end else clock.now().date() - _dt.timedelta(days=1)
        r = backtest.run(start, end, a.cash, tuple(int(x) for x in a.thresholds.split(",")), a.per_month,
                         not a.no_picks, a.workers, log=_p)
        _p(backtest.summary(r))
    elif a.cmd == "wallet":
        if a.action == "reset":
            res = wallet.reset(a.cash)
            if a.cash:
                config.update("wallet.start_cash", a.cash)
            store.post("YOU", f"Wallet reset to ${res['equity']:,.2f}.", kind="system")
            _j(res)
        elif a.action == "fills":
            _j(wallet.fills(50))
        else:
            wallet.process()
            _j({"account": wallet.account(), "positions": wallet.positions(), "open_orders": wallet.orders("open")})
    elif a.cmd == "positions":
        _j(wallet.positions())
    elif a.cmd == "orders":
        _j(wallet.orders("open"))
    elif a.cmd == "trades":
        _j(store.trades(day=a.day))
    elif a.cmd == "close":
        _j(wallet.close(a.symbol))
        for t in store.open_trades():
            if t["symbol"] == a.symbol.upper():
                store.update_trade(t["id"], status="closing", exit_reason="closed on request")
    elif a.cmd == "kill":
        _j(engine.kill_switch("kill switch from the chat"))
    elif a.cmd == "resume":
        engine.resume()
        _p("resumed")
    elif a.cmd == "mode":
        config.update("mode", a.mode)
        store.post("DESK", f"Mode set to {a.mode.upper()}.", kind="system")
        _p(f"mode = {a.mode}")
    elif a.cmd == "set":
        try:
            v = json.loads(a.value)
        except json.JSONDecodeError:
            v = a.value
        config.update(a.path, v)
        _p(f"{a.path} = {v!r}")
    elif a.cmd == "report":
        _p(reports.day_report(a.day)["text"])
    elif a.cmd == "performance":
        r = reports.performance(a.days)
        r.pop("pnl_curve", None)
        r.pop("equity", None)
        _j(r)
    elif a.cmd == "ai-test":
        from . import ai
        s_ = ai.settings()
        print(f"provider={s_['name']} base={s_['base']} model={s_['model'] or '(not set)'} key={'set' if s_['key'] else 'NOT SET'}")
        _j(ai.ping())
    elif a.cmd == "picks":
        from . import universe
        for p_ in universe.pick(cfg, post=False):
            _p(f"{p_['symbol']:6} {p_['price']:>9} avg ${p_['avg_dollar_volume_m']}M/day  {p_['name'][:28]:28}  {p_['why'][:100]}")
    elif a.cmd == "feed":
        for f in store.feed(limit=a.n):
            t = pd.Timestamp(f["ts"], unit="s", tz="UTC").tz_convert(clock.NY).strftime("%m-%d %H:%M")
            _p(f"{t} {f['bot']:8} {f['text']}")
    elif a.cmd == "engine":
        import time
        engine.ENGINE.start()
        _p("engine running; Ctrl+C to stop")
        try:
            while True:
                time.sleep(5)
        except KeyboardInterrupt:
            engine.ENGINE.stop()


def _odds(pid: int, replays: int = 10000) -> str:
    """Time Machine: Monte-Carlo replays of the rest of the session, ending at this setup's time stop."""
    from . import odds, store
    p = store.get_proposal(pid)
    if not p:
        return f"no proposal #{pid}"
    as_of = (p.get("analysis") or {}).get("as_of")
    return odds.run(p["symbol"], p["side"], p["setup"], p["timeframe"], p["entry"], p["stop"], p["target"],
                    as_of, replays, as_json=False)


def _fmt_analysis(r: dict) -> str:
    if not r.get("ok"):
        return f"{r['symbol']}: {r.get('error')}"
    L = [f"=== {r['symbol']} {r['price']}  (as of {r['as_of'][:16]}, source {r['source']}) ===", r["summary"], ""]
    L.append("TF     trend  bias     str       close     ema9     ema21    ema50    vwap     rsi   adx   rvol  structure  candles / patterns")
    for tf, t in r["timeframes"].items():
        if not t.get("ok"):
            continue
        pats = [c["pattern"] for c in t["candles"]] + [p["pattern"] for p in t["patterns"]]
        L.append(f"{tf:6} {t['trend_score']:+d}     {t['bias']:8} {t['strength']:9} {t['close']:<9} {t['ema9']:<8} {t['ema21']:<8} "
                 f"{t['ema50']:<8} {str(t.get('vwap', '-')):<8} {t['rsi']:<5} {t['adx']:<5} {t['rvol']:<5} "
                 f"{t['structure']['trend']:10} {', '.join(pats)}")
    d = r["day"]
    L.append("")
    L.append("Day levels: " + ", ".join(f"{k}={v}" for k, v in d.items() if k != "session"))
    L.append("Strong levels: " + ", ".join(f"{l['price']} ({l['source']})" for l in r["levels"] if l["strength"] >= 2.5))
    rg = r["regime"]
    L.append(f"Market: {rg['regime']} ({rg['score']:+.2f}) " + " ".join(f"{s} {v['change_pct']}%" for s, v in rg["proxies"].items()))
    L.append("")
    if not r["setups"]:
        L.append("Setups: none triggered on closed bars.")
    for s in r["setups"]:
        L.append(f"SETUP {s['side'].upper():5} {s['setup']:16} {s['timeframe']:6} E {s['entry']} S {s['stop']} T {s['target']} "
                 f"{s['rr']}R score {s['score']} {'REJECTED: ' + s['rejected'] if s['rejected'] else ''}")
        L.append(f"      breakdown {s['breakdown']}  |  {'; '.join(s['reasons'])}  |  target: {s['target_note']}")
    return "\n".join(L)


if __name__ == "__main__":
    main()
