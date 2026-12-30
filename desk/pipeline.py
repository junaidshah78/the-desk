"""The desk's order of work for one ticker:
SCOUT flag -> NEWS reason -> CHART setup -> SKEPTIC verdict -> SIZER size -> EXECUTOR (approval or auto)."""

from __future__ import annotations

import time

from . import ai, analysis, wallet, clock, config, executor, news, research, sizer, skeptic, store


def _account():
    if not wallet.connected():
        return None
    try:
        return wallet.account()
    except Exception:
        return None


def run(symbol: str, cfg: dict | None = None, regime: dict | None = None, flag: dict | None = None,
        quiet_if_no_setup: bool = True, account: dict | None = None) -> dict:
    cfg = cfg or config.load()
    symbol = symbol.upper()
    a = analysis.analyze(symbol, cfg, regime)
    if not a.get("ok"):
        return {"symbol": symbol, "stage": "chart", "result": a.get("error")}
    best = a.get("best")
    if not best:
        key = f"nosetup:{symbol}"
        recently = time.time() - (store.kv_get(key, 0) or 0) < 30 * 60
        if not quiet_if_no_setup or (flag and not recently):
            store.kv_set(key, time.time())
            top = next((s for s in a["setups"]), None)
            why = f"best idea {top['setup']} {top['side']} scored {top['score']}" + (f", {top['rejected']}" if top and top["rejected"] else "") if top else "no pattern triggered on closed bars"
            store.post("CHART", f"{symbol}: No setup ({why}). MTF bias {a['mtf_bias']['bias']}.", symbol, data={"summary": a["summary"]})
        return {"symbol": symbol, "stage": "chart", "result": "no setup", "analysis": a}

    # the same idea (symbol, side, setup) already went through the desk in the last 30 minutes: stay quiet
    dup = store.one("SELECT id, verdict, status FROM proposals WHERE symbol=? AND side=? AND setup=? AND ts > ? ORDER BY id DESC",
                    (symbol, best["side"], best["setup"], time.time() - 30 * 60))
    if dup:
        return {"symbol": symbol, "stage": "dedupe", "result": f"same idea as #{dup['id']} ({dup['verdict']}, {dup['status']})",
                "analysis": a}

    # NEWS
    nb = news.brief(symbol)
    store.post("NEWS", f"{symbol}: {nb['reason']}" + (f" Tags: {', '.join(nb['tags'])}." if nb["tags"] else "")
               + (" EARNINGS AHEAD." if nb["earnings_upcoming"] else ""), symbol, data={"url": nb["top_url"]})

    # CHART
    verb = "LONG" if best["side"] == "long" else "SHORT"
    store.post("CHART", f"{symbol} {verb} {best['setup'].replace('_', ' ')} ({best['timeframe']}, hold {best['horizon']}): "
               f"entry {best['entry']}, stop {best['stop']}, target {best['target']} ({best['rr']}R, {best['target_note']}). "
               f"Score {best['score']}/100. " + "; ".join(best["reasons"]), symbol, kind="setup", data=best)

    # SKEPTIC
    acct = account if account is not None else _account()
    sk = skeptic.review(best, a, nb, cfg, acct)
    # final check for a BUY: Monte-Carlo odds from the stock's own bars (vendor Time Machine)
    if sk["verdict"] == "BUY" and cfg["skeptic"].get("use_timemachine", True):
        from . import odds
        try:
            o = odds.run(symbol, best["side"], best["setup"], best["timeframe"], best["entry"], best["stop"],
                         best["target"], a["as_of"], cfg=cfg)
        except Exception as e:
            o = {"ok": False, "error": str(e)}
        sk["odds"] = o
        pen, why = odds.judge(o)
        if pen:
            sk["score"] = max(0, sk["score"] - pen)
            sk["reasons_against"].insert(0, why)
            sk["top3"] = (sk["hard_blocks"] + sk["reasons_against"])[:3]
            sk["penalty"] += pen
            if sk["score"] < cfg["skeptic"]["buy_threshold"]:
                sk["verdict"] = "WAIT" if sk["score"] >= cfg["skeptic"]["wait_threshold"] else "SKIP"
        elif o.get("ok"):
            sk["reasons_against"].append(f"Time Machine OK: target first {o['p_target']}%, stop first {o['p_stop']}%, "
                                         f"avg {o['avg_r']:+.2f}R")
    word = {"BUY": "BUY — it passed every check", "WAIT": "WAIT — not good enough yet", "SKIP": "SKIP"}[sk["verdict"]]
    main = (sk["hard_blocks"] or sk["reasons_against"] or [""])[0].rstrip(". ")
    extra = len(sk["hard_blocks"]) + len(sk["reasons_against"]) - 1
    store.post("SKEPTIC", f"{symbol}: {word}. Main reason: {main}." + (f" (+{extra} more concerns)" if extra > 0 else "")
               + f" Score {sk['chart_score']} → {sk['score']}.", symbol, kind="verdict", data=sk)

    # SIZER
    sz = {"qty": 0, "reason": "not a BUY"}
    if sk["verdict"] == "BUY":
        sz = sizer.size(best, acct, sk, cfg, clock.phase(cfg))
        store.post("SIZER", f"{symbol}: {sz['reason']}", symbol, data=sz)

    status = "pending" if sk["verdict"] == "BUY" and sz["qty"] > 0 else "skipped" if sk["verdict"] == "SKIP" else "watch"
    pid = store.add_proposal({
        "symbol": symbol, "side": best["side"], "setup": best["setup"], "timeframe": best["timeframe"],
        "entry": best["entry"], "stop": best["stop"], "target": best["target"], "qty": sz.get("qty", 0),
        "score": sk["score"], "verdict": sk["verdict"], "status": status,
        "reason": sz.get("reason") if status == "pending" else "; ".join(sk["top3"]),
        "analysis": _slim(a), "skeptic": sk,
        "expires_ts": time.time() + cfg["management"]["entry_timeout_minutes"] * 60,
    })
    out = {"symbol": symbol, "proposal_id": pid, "verdict": sk["verdict"], "status": status, "setup": best,
           "skeptic": sk, "size": sz, "news": nb}
    if status != "pending":
        return out

    # FINAL CALL: SenseNova (or any OpenAI-compatible model) says TAKE / WAIT / SKIP on what the six bots built
    ai_cfg = cfg.get("ai", {})
    verb = "BUY" if best["side"] == "long" else "SELL SHORT"
    ai_res = None
    if ai_cfg.get("enabled", True) and ai.configured():
        ai_res = ai.final_call(pid, best, a, nb, sk, sz, acct, cfg)
        out["ai"] = ai_res
        if ai_res["decision"] != "TAKE" and ai_cfg.get("veto", True):
            store.update_proposal(pid, status="skipped" if ai_res["decision"] == "SKIP" else "watch",
                                  reason=f"{ai_res['by']} said {ai_res['decision']}: {ai_res['reason'][:200]}")
            out["status"] = "skipped"
            return out
    elif ai_cfg.get("enabled", True) and cfg["mode"] == "auto" and ai_cfg.get("required_for_auto", True):
        key = f"ai_missing_warned:{clock.today_str()}"
        if not store.kv_get(key):
            store.kv_set(key, True)
            store.post("DESK", "Auto mode is waiting for the AI final decision, but SENSENOVA_API_KEY / SENSENOVA_MODEL "
                       "are not set in .env. No auto trades until they are (or set ai.required_for_auto to false).",
                       kind="error")
        store.update_proposal(pid, status="watch", reason="AI final decision not configured")
        out["status"] = "watch"
        return out

    # optional extra review by the Claude Code CLI (research.mode = claude_cli); off by default
    rs = research.maybe_review(pid, cfg)
    if rs and rs.get("verdict") != "BUY":
        store.update_proposal(pid, status="skipped", reason=f"Claude research: {rs.get('verdict')} — {rs.get('notes', '')[:200]}")
        out["status"] = "skipped"
        return out

    if cfg["mode"] == "auto":
        try:
            res = executor.submit(pid, approved_by=f"auto ({ai_res['by']} said TAKE)" if ai_res else "auto")
            out["status"] = "submitted"
            out["trade_id"] = res["trade_id"]
        except Exception as e:
            store.post("EXECUTOR", f"{symbol}: not placed — {e}", symbol, kind="error")
    else:
        store.post("EXECUTOR", f"Approval needed #{pid}: {verb} {sz['qty']:g} {symbol} at {best['entry']}, stop {best['stop']}, "
                   f"target {best['target']}." + (f" {ai_res['by']} says TAKE ({ai_res['confidence']}%)." if ai_res else "")
                   + f" Approve on the dashboard. Expires in {cfg['management']['entry_timeout_minutes']} min.",
                   symbol, kind="approval", data={"proposal_id": pid})
    return out


def _slim(a: dict) -> dict:
    """What we keep in the journal: everything except the long level list."""
    keep = {k: v for k, v in a.items() if k not in ("levels",)}
    keep["levels"] = [l for l in a.get("levels", []) if l["strength"] >= 2][:20]
    return keep
