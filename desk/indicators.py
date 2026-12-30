"""Technical indicators in plain pandas/numpy (no TA-Lib, works on any Python)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def rma(s: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothing."""
    return s.ewm(alpha=1 / n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = rma(d.clip(lower=0), n)
    dn = rma((-d).clip(lower=0), n)
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return rma(true_range(df), n)


def macd(close: pd.Series, fast=12, slow=26, signal=9) -> pd.DataFrame:
    m = ema(close, fast) - ema(close, slow)
    s = ema(m, signal)
    return pd.DataFrame({"macd": m, "signal": s, "hist": m - s})


def bollinger(close: pd.Series, n=20, k=2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std()
    return pd.DataFrame({"bb_mid": mid, "bb_up": mid + k * sd, "bb_lo": mid - k * sd,
                         "bb_width": (2 * k * sd) / mid})


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    tr = rma(true_range(df), n)
    pdi = 100 * rma(plus_dm, n) / tr.replace(0, np.nan)
    mdi = 100 * rma(minus_dm, n) / tr.replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return pd.DataFrame({"adx": rma(dx.fillna(0), n), "pdi": pdi.fillna(0), "mdi": mdi.fillna(0)})


def vwap(df: pd.DataFrame) -> pd.Series:
    """Session VWAP, resets every day."""
    if df.empty:
        return pd.Series(dtype=float)
    tp = (df["high"] + df["low"] + df["close"]) / 3
    pv = tp * df["volume"]
    day = df.index.date
    cum_pv = pv.groupby(day).cumsum()
    cum_v = df["volume"].groupby(day).cumsum().replace(0, np.nan)
    return (cum_pv / cum_v).fillna(df["close"])


def vwap_bands(df: pd.DataFrame, k: float = 2.0) -> pd.DataFrame:
    v = vwap(df)
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df.index.date
    dev2 = ((tp - v) ** 2 * df["volume"]).groupby(day).cumsum() / df["volume"].groupby(day).cumsum().replace(0, np.nan)
    sd = np.sqrt(dev2.fillna(0))
    return pd.DataFrame({"vwap": v, "vwap_up": v + k * sd, "vwap_lo": v - k * sd})


def rvol(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """Volume versus the average of the same bar-of-day over the last n sessions.
    Falls back to a plain rolling average when there is not enough history."""
    if df.empty:
        return pd.Series(dtype=float)
    key = df.index.hour * 60 + df.index.minute          # bar-of-day slot
    vol = df["volume"]
    by_slot = (vol.groupby(key).shift().groupby(key).rolling(n, min_periods=3).mean()
               .reset_index(level=0, drop=True).reindex(df.index))
    plain = vol.shift().rolling(n, min_periods=5).mean()
    base = by_slot.fillna(plain).replace(0, np.nan)
    return (df["volume"] / base).fillna(1.0)


def supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0) -> pd.DataFrame:
    a = atr(df, n)
    hl2 = (df["high"] + df["low"]) / 2
    bu = (hl2 + mult * a).to_numpy()
    bl = (hl2 - mult * a).to_numpy()
    close = df["close"].to_numpy()
    upper = bu.copy()
    lower = bl.copy()
    st = np.zeros(len(df))
    direction = np.ones(len(df))
    for i in range(1, len(df)):
        upper[i] = bu[i] if (bu[i] < upper[i - 1] or close[i - 1] > upper[i - 1]) else upper[i - 1]
        lower[i] = bl[i] if (bl[i] > lower[i - 1] or close[i - 1] < lower[i - 1]) else lower[i - 1]
        if direction[i - 1] == 1:
            direction[i] = -1 if close[i] < lower[i] else 1
        else:
            direction[i] = 1 if close[i] > upper[i] else -1
        st[i] = lower[i] if direction[i] == 1 else upper[i]
    return pd.DataFrame({"st": st, "st_dir": direction}, index=df.index)


def enrich(df: pd.DataFrame, intraday: bool = True) -> pd.DataFrame:
    """Add the full indicator set the desk reads."""
    if df.empty or len(df) < 5:
        return df.copy()
    d = df.copy()
    c = d["close"]
    d["ema9"] = ema(c, 9)
    d["ema21"] = ema(c, 21)
    d["ema50"] = ema(c, 50)
    d["ema200"] = ema(c, 200)
    d["rsi"] = rsi(c, 14)
    d = d.join(macd(c))
    d = d.join(bollinger(c))
    d["atr"] = atr(d, 14)
    d = d.join(adx(d, 14))
    d["rvol"] = rvol(d) if intraday else d["volume"] / d["volume"].shift().rolling(20, min_periods=5).mean()
    if intraday:
        d = d.join(vwap_bands(d))
    d = d.join(supertrend(d))
    return d
