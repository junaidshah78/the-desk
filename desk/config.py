"""Config loading. config/desk.json holds the rules; .env holds the (optional) AI key."""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "desk.json"
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "desk.db"

load_dotenv(ROOT / ".env")

_lock = threading.Lock()
_cache: dict | None = None
_mtime: float = 0.0


def load() -> dict:
    """Return the config, re-reading the file when it changed on disk."""
    global _cache, _mtime
    with _lock:
        m = CONFIG_PATH.stat().st_mtime
        if _cache is None or m != _mtime:
            _cache = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            _mtime = m
        return copy.deepcopy(_cache)


def save(cfg: dict) -> None:
    global _cache, _mtime
    if not cfg.get("paper", True):
        # Hard rule: this project never turns itself live.
        raise ValueError("paper must stay true. Going live is a manual code change, not a setting.")
    with _lock:
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
        _cache = copy.deepcopy(cfg)
        _mtime = CONFIG_PATH.stat().st_mtime


def update(path: str, value) -> dict:
    """update("risk.max_open_positions", 4)"""
    cfg = load()
    node = cfg
    keys = path.split(".")
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    node[keys[-1]] = value
    save(cfg)
    return cfg
