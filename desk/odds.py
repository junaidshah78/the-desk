"""Monte-Carlo odds via the vendor Time Machine (trader-timemachine skill).

It replays the rest of the session thousands of times from the stock's own 5-minute
bars at the same time of day, and reports how often the target comes before the stop
by the time this setup's time stop ends the trade. SKEPTIC uses it as a final check.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pandas as pd

from . import clock, config

SCRIPT = config.ROOT / ".claude" / "skills" / "trader-timemachine" / "timemachine.py"


def _until(close: pd.Timestamp, timeframe: str, cfg: dict) -> pd.Timestamp:
    hold = cfg["management"]["max_hold_minutes"].get(timeframe, 120)
    flat = pd.Timestamp.combine(close.date(), clock.hm(cfg["session"]["flat_by"])).tz_localize(clock.NY)
    return min(close + pd.Timedelta(minutes=hold), flat)


def args_for(symbol, side, setup, timeframe, entry, stop, target, as_of_iso, replays, cfg) -> list[str]:
    close = pd.Timestamp(as_of_iso) + pd.Timedelta(minutes=5)   # as_of is the last CLOSED 5m bar's start
    return [sys.executable, str(SCRIPT), "run", "--symbol", symbol, "--side", "buy" if side == "long" else "sell",
            "--date", close.date().isoformat(), "--entry", str(entry), "--stop", str(stop), "--target", str(target),
            "--entry-time", close.strftime("%I:%M %p").lstrip("0"),
            "--setup", "orb" if setup.startswith("orb") else setup, "--replays", str(replays),
            "--until", _until(close, timeframe, cfg).strftime("%H:%M")]


def run(symbol, side, setup, timeframe, entry, stop, target, as_of_iso, replays=3000, as_json=True, cfg=None):
    cfg = cfg or config.load()
    cmd = args_for(symbol, side, setup, timeframe, entry, stop, target, as_of_iso, replays, cfg)
    if as_json:
        cmd.append("--json")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=240, cwd=str(config.ROOT))
    if not as_json:
        return (r.stdout or "") + (r.stderr or "")
    try:
        d = json.loads(r.stdout)
    except Exception:
        return {"ok": False, "error": (r.stderr or r.stdout or "no output").strip()[:300]}
    mc = d.get("mc") or {}

    def pct(v):
        v = float(v or 0)
        return v * 100 if v <= 1 else v
    return {
        "ok": True, "p_target": round(pct(mc.get("p_target")), 1), "p_stop": round(pct(mc.get("p_stop")), 1),
        "p_neither": round(pct(mc.get("p_neither")), 1), "avg_r": round(float(mc.get("avg_R") or 0), 3),
        "until": mc.get("until"), "sessions": mc.get("pool_sessions"), "verdict": d.get("verdict"),
        "history": {k: v for k, v in (d.get("history") or {}).items() if not isinstance(v, (list, dict))},
    }


def judge(o: dict) -> tuple[int, str | None]:
    """Penalty for SKEPTIC and the reason, from the Monte-Carlo odds."""
    if not o or not o.get("ok"):
        return 0, None
    pt, ps, ar = o["p_target"], o["p_stop"], o["avg_r"]
    if ar < -0.05:
        return 20, f"Time Machine: average {ar:+.2f}R over 3,000 replays (target first {pt}%, stop first {ps}%)"
    if ps > 2 * max(pt, 0.1) and pt + ps > 15:
        return 12, f"Time Machine: the stop comes first far more often than the target ({ps}% vs {pt}%)"
    if pt < 5 and o["p_neither"] > 70:
        return 8, f"Time Machine: the target is out of reach before the time stop (target first only {pt}%)"
    return 0, None
