"""The final say: SenseNova (or any OpenAI-compatible model) gives the last TAKE / WAIT / SKIP.

The six desk bots do all the work: SCOUT finds it, NEWS explains it, CHART builds the trade,
SKEPTIC attacks it, SIZER sizes it. Only a trade that passed all of them reaches the AI, together with
everything they found. The AI can only say yes (TAKE) or no (WAIT / SKIP). It can never change the
side, the entry, the stop, the target, the size, or any risk rule — those stay in code.

.env:
    SENSENOVA_API_KEY=sk-...
    SENSENOVA_BASE_URL=https://token.sensenova.ai/v1   (international; China accounts: https://token.sensenova.cn/v1)
    SENSENOVA_MODEL=sensenova-6.8-flash
(AI_API_KEY / AI_BASE_URL / AI_MODEL work too, for any other OpenAI-compatible provider.)
"""

from __future__ import annotations

import json
import os
import re
import time

import requests

from . import clock, config, store

SYSTEM = """You are the head trader making the FINAL call on an intraday US-stock paper-trading desk.
Six specialist bots already researched this trade (scanner, news, multi-timeframe chart analysis,
a skeptic who argued against it, Monte-Carlo odds, and position sizing). You see all of their findings.

Your only job: decide whether to TAKE this exact trade now, WAIT, or SKIP it.
- TAKE only when trend, location, momentum, news and odds line up and you would put your own money on it.
- WAIT when the idea is decent but something should improve first (a cleaner trigger, less extension).
- SKIP when there is a real reason it fails: event risk, fighting the market or the higher timeframe,
  a chase, poor odds, a stop inside normal noise, thin catalyst.
Most trades should NOT be taken. Missing a trade costs nothing; a bad trade costs money.
You cannot change the side, entry, stop, target or size. Never invent numbers that are not in the data.

Reply with ONLY one JSON object, no other text:
{"decision": "TAKE" | "WAIT" | "SKIP", "confidence": 0-100, "reason": "two or three short sentences in plain English",
 "main_risk": "one short phrase"}"""


def _env(name: str) -> str | None:
    """Read .env fresh every time, so adding the key works without restarting the dashboard."""
    from dotenv import dotenv_values
    v = (dotenv_values(config.ROOT / ".env").get(name) or "").strip()
    return v or os.getenv(name)


def settings() -> dict:
    key = _env("SENSENOVA_API_KEY") or _env("AI_API_KEY")
    if key and ("xxxx" in key or key.strip() in ("", "sk-")):
        key = None
    return {
        "key": key,
        "base": (_env("SENSENOVA_BASE_URL") or _env("AI_BASE_URL") or "https://token.sensenova.ai/v1").rstrip("/"),
        "model": _env("SENSENOVA_MODEL") or _env("AI_MODEL") or "",
        "name": "SenseNova" if _env("SENSENOVA_API_KEY") else "AI",
    }


def configured() -> bool:
    s = settings()
    return bool(s["key"] and s["model"])


_session = None


def _sess() -> requests.Session:
    """One reused connection: the TLS handshake to SenseNova alone can take ~7 s from far away."""
    global _session
    if _session is None:
        _session = requests.Session()
    return _session


def chat(messages: list[dict], max_tokens: int = 800, timeout: int = 90) -> str:
    s = settings()
    if not s["key"]:
        raise RuntimeError("SENSENOVA_API_KEY is not set in .env")
    if not s["model"]:
        raise RuntimeError("SENSENOVA_MODEL is not set in .env (e.g. sensenova-6.8-flash)")
    body = {"model": s["model"], "messages": messages, "temperature": 0.2, "max_tokens": max_tokens}
    headers = {"Authorization": f"Bearer {s['key']}", "Content-Type": "application/json"}
    last = None
    for attempt in range(2):                       # one retry, only for connection problems
        try:
            r = _sess().post(f"{s['base']}/chat/completions", json=body, headers=headers, timeout=(30, timeout))
            break
        except (requests.ConnectionError, requests.Timeout) as e:
            last = e
            global _session
            _session = None
    else:
        raise RuntimeError(f"cannot reach {s['base']}: {type(last).__name__}")
    if r.status_code >= 400:
        hint = " (check the key, and that the base URL matches your account: .ai = international, .cn = China)" if r.status_code in (401, 403) else ""
        raise RuntimeError(f"{s['name']} API error {r.status_code}: {r.text[:160]}{hint}")
    msg = r.json()["choices"][0]["message"]
    return msg.get("content") or msg.get("reasoning_content") or ""


def _parse(txt: str) -> dict:
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S)
    m = re.search(r"\{.*\}", txt, flags=re.S)
    if not m:
        raise ValueError(f"no JSON in reply: {txt[:150]}")
    d = json.loads(m.group(0))
    dec = str(d.get("decision", "")).upper().strip()
    if dec not in ("TAKE", "WAIT", "SKIP"):
        dec = "SKIP"
    return {"decision": dec, "confidence": int(d.get("confidence") or 0), "reason": str(d.get("reason", ""))[:600],
            "main_risk": str(d.get("main_risk", ""))[:160]}


def packet(p: dict, a: dict, nb: dict, sk: dict, sz: dict, account: dict | None, cfg: dict) -> dict:
    """Everything the six bots found, trimmed to what matters for the decision."""
    from . import reports
    tfs = {}
    for tf, r in a["timeframes"].items():
        if not r.get("ok"):
            continue
        tfs[tf] = {k: r.get(k) for k in ("trend_score", "bias", "strength", "rsi", "adx", "rvol", "above_vwap",
                                         "vwap_dist_atr", "ema21_slope_atr", "squeeze")}
        tfs[tf]["structure"] = r["structure"]["trend"]
        tfs[tf]["patterns"] = [c["pattern"] for c in r["candles"]] + [x["pattern"] for x in r["patterns"]]
    px = a["price"]
    lv = sorted([l for l in a["levels"] if l["strength"] >= 2.5], key=lambda l: abs(l["price"] - px))[:8]
    hist = reports.by_key([t for t in store.trades(limit=2000) if t["status"] == "closed"], "setup").get(p["setup"])
    o = sk.get("odds") or {}
    return {
        "time_new_york": clock.now().strftime("%H:%M"), "minutes_to_close": round(clock.minutes_to_close()),
        "session_phase": clock.phase(cfg),
        "trade": {"symbol": p.get("symbol") or a["symbol"], "side": p["side"], "setup": p["setup"], "chart": p["timeframe"],
                  "planned_hold": p.get("horizon"), "entry": p["entry"], "stop": p["stop"], "target": p["target"],
                  "reward_to_risk": p.get("rr"), "shares": sz.get("qty"), "dollars_at_risk": sz.get("risk_usd"),
                  "chart_reasons": p.get("reasons"), "target_note": p.get("target_note")},
        "chart_score": {"total": p.get("score"), "breakdown": p.get("breakdown")},
        "price_now": px, "timeframes": tfs,
        "key_levels_nearby": [{"price": l["price"], "what": l["source"], "pct_away": round((l["price"] / px - 1) * 100, 2)} for l in lv],
        "today": {k: a["day"].get(k) for k in ("open", "hod", "lod", "pdh", "pdl", "pdc", "gap_pct", "atr_daily", "daily_trend_score")},
        "market": {"regime": a["regime"].get("regime"), "score": a["regime"].get("score"),
                   "spy_qqq": a["regime"].get("proxies")},
        "news": {"has_catalyst": nb.get("catalyst"), "reason": nb.get("reason"), "tone": nb.get("tone"),
                 "earnings_upcoming": nb.get("earnings_upcoming"), "offering": nb.get("offering"),
                 "headlines": [f"{h['time'][11:16]} {h['headline']}" for h in nb.get("headlines", [])[:8]]},
        "skeptic": {"verdict": sk.get("verdict"), "score_after_penalties": sk.get("score"),
                    "objections": sk.get("reasons_against", [])[:6]},
        "monte_carlo_odds": {k: o.get(k) for k in ("p_target", "p_stop", "p_neither", "avg_r")} if o.get("ok") else "unavailable",
        "desk_today": {"open_trades": sk.get("state", {}).get("open_count"), "trades_today": sk.get("state", {}).get("trades_today"),
                       "loss_streak": sk.get("state", {}).get("loss_streak"),
                       "day_pnl": (account or {}).get("day_pnl")},
        "this_setup_track_record": {k: hist[k] for k in ("trades", "win_rate", "expectancy_r")} if hist else "no history yet",
    }


def final_call(pid: int, p: dict, a: dict, nb: dict, sk: dict, sz: dict, account: dict | None, cfg: dict) -> dict:
    """Ask the AI for the final decision on proposal #pid. Never raises: an error is a SKIP."""
    s = settings()
    t0 = time.time()
    try:
        pk = packet(p, a, nb, sk, sz, account, cfg)
        txt = chat([{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": "Final call on this trade. Data from the six desk bots:\n"
                                                + json.dumps(pk, default=str)}],
                   timeout=cfg.get("ai", {}).get("timeout_seconds", 90))
        res = _parse(txt)
        res["ok"] = True
    except Exception as e:
        res = {"ok": False, "decision": "SKIP", "confidence": 0, "reason": f"{s['name']} unavailable: {e}", "main_risk": "no AI answer"}
    res.update(by=s["name"], model=s["model"], seconds=round(time.time() - t0, 1), at=clock.now().isoformat())
    sym = p.get("symbol") or a["symbol"]
    verb = {"long": "BUY", "short": "SELL SHORT"}[p["side"]]
    head = {"TAKE": f"TAKE → {verb} {sym}", "WAIT": f"WAIT on {sym}", "SKIP": f"SKIP {sym}"}[res["decision"]]
    store.post("AI", f"{head} ({res['confidence']}% confident). {res['reason']}"
               + (f" Main risk: {res['main_risk']}." if res.get("main_risk") and res["ok"] else ""),
               sym, kind="ai" if res["ok"] else "error", data=res)
    store.update_proposal(pid, research={"verdict": {"TAKE": "BUY", "WAIT": "WAIT", "SKIP": "SKIP"}[res["decision"]],
                                         "notes": res["reason"], "by": res["by"], "confidence": res["confidence"],
                                         "main_risk": res.get("main_risk"), "ok": res["ok"]})
    return res


def ping() -> dict:
    """Quick connection test: python -m desk ai-test"""
    s = settings()
    t0 = time.time()
    txt = chat([{"role": "user", "content": 'Reply with exactly this JSON: {"decision": "SKIP", "confidence": 1, "reason": "test", "main_risk": "none"}'}],
               max_tokens=200, timeout=60)
    return {"provider": s["name"], "model": s["model"], "base_url": s["base"], "seconds": round(time.time() - t0, 1),
            "parsed": _parse(txt)}
