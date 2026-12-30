"""The Desk dashboard: FastAPI backend + the engine in one process.

    .venv\\Scripts\\python.exe -m dashboard.server        ->  http://127.0.0.1:8765
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi import Body, FastAPI, HTTPException  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from desk import ai, analysis, wallet, clock, config, data, engine, executor, news, reports, research, scout, store, universe  # noqa: E402

app = FastAPI(title="The Desk", docs_url="/api/docs")
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def _no_cache(request, call_next):
    """Always serve the latest dashboard files (browsers otherwise keep old CSS/JS after an update)."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(500, f"{type(e).__name__}: {e}")


@app.on_event("startup")
def _start():
    a = wallet.account()
    from desk import alpaca_data
    extra = " + Alpaca news/history (data only)" if alpaca_data.available() else ""
    store.post("DESK", f"Dashboard online. Live data: Yahoo Finance + Nasdaq{extra}. Trading in the Desk Wallet "
               f"(simulated paper money, balance ${a['equity']:,.2f}).", kind="system")
    engine.ENGINE.start()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# ------------------------------------------------------------------ status / account

@app.get("/api/status")
def status():
    cfg = config.load()
    out = {
        "time_ny": clock.now().isoformat(), "phase": clock.phase(cfg), "mode": cfg["mode"],
        "halted": store.kv_get("halted", False), "engine": engine.ENGINE.status, "data_source": data.source(),
        "broker_connected": wallet.connected(), "paper": True, "regime": store.kv_get("regime"),
        "minutes_to_close": round(clock.minutes_to_close(), 1) if clock.is_open() else None,
        "research_mode": cfg["research"]["mode"], "venue": "Desk Wallet (simulated)",
        "ai": {"configured": ai.configured(), "provider": ai.settings()["name"], "model": ai.settings()["model"],
               "enabled": cfg.get("ai", {}).get("enabled", True)},
    }
    if wallet.connected():
        try:
            out["account"] = wallet.account()
        except Exception as e:
            out["broker_error"] = str(e)
    return out


@app.get("/api/positions")
def positions():
    if not wallet.connected():
        return []
    pos = _safe(wallet.positions)
    trades = {t["symbol"]: t for t in store.open_trades()}
    for p in pos:
        t = trades.get(p["symbol"])
        if t:
            p.update({"trade_id": t["id"], "stop": t["stop"], "target": t["target"], "setup": t["setup"],
                      "timeframe": t["timeframe"], "initial_stop": t["initial_stop"], "entry_ts": t["entry_ts"]})
            risk = abs((t["planned_entry"] or p["avg_entry"]) - t["initial_stop"]) or 1e-9
            side = 1 if p["side"] == "long" else -1
            p["r_now"] = round((p["price"] - p["avg_entry"]) * side / risk, 2) if p["price"] else None
    return pos


@app.get("/api/orders")
def orders(status: str = "open"):
    if not wallet.connected():
        return []
    return _safe(wallet.orders, status)


# ------------------------------------------------------------------ market data / analysis

@app.get("/api/bars")
def bars(symbol: str, tf: str = "5Min", days: int | None = None):
    if tf not in ("1Min", "5Min", "15Min", "30Min", "1Hour", "1Day"):
        raise HTTPException(400, "bad timeframe")
    return _safe(analysis.chart_payload, symbol, tf, days)


@app.get("/api/analysis")
def get_analysis(symbol: str):
    return JSONResponse(_safe(analysis.analyze, symbol, None, store.kv_get("regime")))


@app.get("/api/news")
def get_news(symbol: str):
    return _safe(news.brief, symbol)


@app.get("/api/watchlist")
def watchlist():
    cfg = config.load()
    picks = {p["symbol"]: p for p in universe.todays_picks()}
    syms = universe.active_symbols(cfg)
    snaps = _safe(data.snapshot, syms)
    last = store.kv_get("scout_last") or {}
    heat = {r["symbol"]: r for r in last.get("rows", [])}
    out = []
    for s in syms:
        v = snaps.get(s, {"symbol": s})
        h = heat.get(s, {})
        v.update({"rvol_day": h.get("rvol_day"), "move_1h": h.get("move_1h"), "flag": h.get("flag"), "heat": h.get("heat"),
                  "auto": s in picks, "why": picks.get(s, {}).get("why"), "name": picks.get(s, {}).get("name")})
        out.append(v)
    return out


@app.post("/api/watchlist")
def set_watchlist(body: dict = Body(...)):
    syms = [s.strip().upper() for s in body.get("symbols", []) if s.strip()]
    if not syms:
        raise HTTPException(400, "empty watchlist")
    config.update("watchlist", syms)
    store.post("YOU", f"Watchlist set to {', '.join(syms)}.", kind="system")
    return {"watchlist": syms}


@app.post("/api/scan")
def scan_now():
    if engine.ENGINE.status.get("scanning"):
        return {"started": False, "reason": "a scan is already running"}
    import threading
    threading.Thread(target=engine.ENGINE.scan_cycle, kwargs={"force": True}, daemon=True).start()
    return {"started": True}


@app.get("/api/scout")
def scout_rows():
    return store.kv_get("scout_last") or {"rows": []}


# ------------------------------------------------------------------ feed / proposals / trades

@app.get("/api/feed")
def feed(since: int = 0, limit: int = 200):
    return store.feed(since, limit)


@app.post("/api/feed")
def post_feed(body: dict = Body(...)):
    txt = (body.get("text") or "").strip()
    if not txt:
        raise HTTPException(400, "empty")
    return {"id": store.post("YOU", txt, body.get("symbol"))}


@app.get("/api/proposals")
def proposals(all: bool = False):
    return store.proposals(day=None if all else clock.today_str(), limit=200)


@app.post("/api/proposals/{pid}/approve")
def approve(pid: int):
    return _safe(executor.submit, pid, "you (dashboard)")


@app.post("/api/proposals/{pid}/reject")
def reject(pid: int, body: dict = Body(default={})):
    _safe(executor.reject, pid, body.get("reason") or "rejected on the dashboard")
    return {"ok": True}


@app.post("/api/proposals/{pid}/research")
def add_research(pid: int, body: dict = Body(...)):
    return _safe(research.attach, pid, body.get("verdict", "SKIP"), body.get("notes", ""), "you")


@app.get("/api/trades")
def trades(day: str | None = None, limit: int = 300):
    return store.trades(day=day, limit=limit)


@app.get("/api/performance")
def performance(days: int = 30):
    return _safe(reports.performance, days)


@app.get("/api/report")
def report(day: str | None = None):
    return _safe(reports.day_report, day)


@app.get("/api/portfolio_history")
def portfolio_history(period: str = "1M", timeframe: str = "1D"):
    if not wallet.connected():
        return {"timestamp": [], "equity": []}
    return _safe(wallet.portfolio_history, period, timeframe)


# ------------------------------------------------------------------ wallet

@app.get("/api/wallet")
def wallet_info():
    return {"account": _safe(wallet.account), "fills": wallet.fills(100), "settings": config.load().get("wallet", {})}


@app.post("/api/wallet/reset")
def wallet_reset(body: dict = Body(default={})):
    try:
        cash = float(body.get("start_cash") or 0) or None
    except (TypeError, ValueError):
        raise HTTPException(400, "start_cash must be a number")
    try:
        a = wallet.reset(cash)
    except wallet.BrokerError as e:
        raise HTTPException(400, str(e))
    if cash:
        config.update("wallet.start_cash", cash)
    store.post("YOU", f"Wallet reset to ${a['equity']:,.2f}.", kind="system")
    return a


# ------------------------------------------------------------------ controls

@app.post("/api/close/{symbol}")
def close(symbol: str):
    res = _safe(wallet.close, symbol)
    for t in store.open_trades():
        if t["symbol"] == symbol.upper():
            store.update_trade(t["id"], status="closing", exit_reason="closed on the dashboard",
                               exit_order_id=res["id"] if res else None)
    store.post("YOU", f"Close {symbol.upper()} now.", symbol.upper())
    return {"ok": True, "order": res}


@app.post("/api/kill")
def kill():
    return engine.kill_switch("kill switch on the dashboard")


@app.post("/api/resume")
def resume():
    engine.resume()
    return {"ok": True}


@app.post("/api/mode")
def set_mode(body: dict = Body(...)):
    m = body.get("mode")
    if m not in ("manual", "auto"):
        raise HTTPException(400, "mode must be manual or auto")
    config.update("mode", m)
    store.post("YOU", f"Mode set to {m.upper()}." + (" The desk will place paper trades that pass every gate." if m == "auto" else
                                                     " Every trade waits for your approval."), kind="system")
    return {"mode": m}


@app.post("/api/engine/{action}")
def engine_ctl(action: str):
    if action == "start":
        engine.ENGINE.start()
    elif action == "stop":
        engine.ENGINE.stop()
    else:
        raise HTTPException(400, "start or stop")
    return engine.ENGINE.status


@app.get("/api/config")
def get_config():
    return config.load()


@app.put("/api/config")
def put_config(body: dict = Body(...)):
    body["paper"] = True
    _safe(config.save, body)
    store.post("YOU", "Settings updated.", kind="system")
    return config.load()


def main():
    port = int(os.getenv("DESK_PORT", "8765"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
