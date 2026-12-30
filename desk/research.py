"""Optional deep research by Claude on a proposal before it is placed.

research.mode in config/desk.json:
  "chat"       Claude reviews in the chat when you ask ("review the desk"); attaches a verdict with
               `python -m desk research <id> --verdict BUY --notes "..."`. The engine does not wait.
  "claude_cli" The engine calls the Claude Code CLI headless (`claude -p`) for every BUY proposal
               and waits for its JSON verdict. Needs the `claude` command on PATH. Uses your plan's usage.
  "off"        No research layer.
"""

from __future__ import annotations

import json
import shutil
import subprocess

from . import clock, config, store

PROMPT = """You are the RESEARCH desk on an intraday paper-trading desk. Proposal #{pid}:
{side} {symbol} {setup} on the {tf} chart. Entry {entry}, stop {stop}, target {target}.
Skeptic verdict: {verdict} (score {score}). Skeptic's concerns: {concerns}

Do a fast but real check (5 minutes max):
1. Run: .venv/Scripts/python.exe -m desk analyze {symbol}   (multi-timeframe read)
2. Run: .venv/Scripts/python.exe -m desk news {symbol}      (headlines)
3. Web-search "{symbol} stock today" for anything the headlines miss (earnings date, halts, offerings, downgrades).
Then answer with ONLY one JSON object, no prose:
{{"verdict": "BUY" | "WAIT" | "SKIP", "confidence": 0-100, "catalyst": "...", "risks": ["..."], "notes": "one paragraph"}}
Default to SKIP when unsure. You are paid for the trades you correctly refuse."""


def attach(pid: int, verdict: str, notes: str = "", by: str = "claude", confidence: int | None = None) -> dict:
    verdict = verdict.upper()
    if verdict not in ("BUY", "WAIT", "SKIP"):
        raise ValueError("verdict must be BUY, WAIT or SKIP")
    p = store.get_proposal(pid)
    if not p:
        raise ValueError(f"no proposal #{pid}")
    rs = {"verdict": verdict, "notes": notes, "by": by, "confidence": confidence, "at": clock.now().isoformat()}
    store.update_proposal(pid, research=rs)
    if verdict != "BUY" and p["status"] == "pending":
        store.update_proposal(pid, status="skipped", reason=f"research {verdict}: {notes[:200]}")
    store.post("CLAUDE", f"Research on #{pid} {p['symbol']}: {verdict}" + (f" ({confidence}%)" if confidence else "")
               + (f" — {notes}" if notes else ""), p["symbol"], kind="research", data=rs)
    return rs


def maybe_review(pid: int, cfg: dict) -> dict | None:
    r = cfg.get("research", {})
    if r.get("mode") != "claude_cli":
        return None
    exe = shutil.which(r.get("claude_cli", "claude"))
    if not exe:
        store.post("DESK", "research.mode is claude_cli but the `claude` command is not on PATH; skipping research.")
        return None
    key = f"cli_reviews:{clock.today_str()}"
    n = store.kv_get(key, 0)
    if n >= r.get("max_cli_reviews_per_day", 15):
        return None
    store.kv_set(key, n + 1)
    p = store.get_proposal(pid)
    sk = p.get("skeptic") or {}
    prompt = PROMPT.format(pid=pid, side=p["side"].upper(), symbol=p["symbol"], setup=p["setup"], tf=p["timeframe"],
                           entry=p["entry"], stop=p["stop"], target=p["target"], verdict=p["verdict"], score=p["score"],
                           concerns="; ".join(sk.get("top3", [])))
    try:
        out = subprocess.run([exe, "-p", prompt, "--output-format", "json",
                              "--allowedTools", "Bash(.venv/Scripts/python.exe -m desk:*),WebSearch,WebFetch,Read"],
                             capture_output=True, text=True, timeout=300, cwd=str(config.ROOT))
        txt = json.loads(out.stdout).get("result", "") if out.stdout.strip().startswith("{") else out.stdout
        start, end = txt.find("{"), txt.rfind("}")
        res = json.loads(txt[start:end + 1])
        return attach(pid, res.get("verdict", "SKIP"), res.get("notes", ""), by="claude-cli",
                      confidence=res.get("confidence"))
    except Exception as e:
        store.post("DESK", f"Claude research on #{pid} failed ({e}); treating as SKIP.", p["symbol"], kind="error")
        return {"verdict": "SKIP", "notes": str(e)}
