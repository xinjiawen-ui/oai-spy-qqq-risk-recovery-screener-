"""Yahoo nearby futures and cash-market context on completed, shared sessions."""
import concurrent.futures
import datetime as dt
import json
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ASSETS = ["ES1", "NQ1"]
SYMBOLS = {"ES1": "ES=F", "NQ1": "NQ=F"}
BENCHMARK = {"ES1": "SPY", "NQ1": "QQQ"}
NY = ZoneInfo("America/New_York")


def chart(symbol, period, interval):
    path = urllib.parse.quote(symbol, safe="=")
    for host in ("query2", "query1"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{path}?range={period}&interval={interval}"
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(request, timeout=25) as response:
                result = json.load(response)["chart"]["result"][0]
            meta = result["meta"]
            if meta["symbol"] != symbol or (symbol in SYMBOLS.values() and meta["instrumentType"] != "FUTURE"):
                raise ValueError(f"Unexpected instrument identity for {symbol}")
            return result
        except Exception as exc:
            error = exc
    raise RuntimeError(f"Cannot verify {symbol}") from error


def completed_cutoff(now):
    local = now.astimezone(NY)
    return local.date() if local.hour >= 17 else local.date() - dt.timedelta(days=1)


def daily_frame(key, period, now):
    result = chart(SYMBOLS.get(key, key), period, "1d")
    stamp = pd.to_datetime(result["timestamp"], unit="s", utc=True).tz_convert(NY)
    dates = stamp.tz_localize(None).normalize()
    if key in SYMBOLS:
        # Yahoo may append an overnight quote carrying the previous civil date.
        dates += pd.to_timedelta((stamp.hour >= 18).astype(int), unit="D")
    q = pd.DataFrame(result["indicators"]["quote"][0], index=dates)
    if key not in SYMBOLS and result["indicators"].get("adjclose"):
        adj = np.asarray(result["indicators"]["adjclose"][0]["adjclose"], dtype=float)
        q["open"] *= adj / q.close
        q["close"] = adj
    q = q.loc[q.index.date <= completed_cutoff(now)].sort_index(kind="stable")
    return q.loc[~q.index.duplicated(keep="first")]


def download(keys, period):
    now = dt.datetime.now(dt.timezone.utc)
    frames = {}
    def fetch(key):
        try:
            return daily_frame(key, period, now)
        except RuntimeError:
            if key in ASSETS + ["SPY", "QQQ"]:
                raise
            return pd.DataFrame(columns=["open","close","volume"], dtype=float)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for key, frame in zip(keys, pool.map(fetch, keys)):
            frames[key] = frame
    # ETF factors close on cash trading days. Exclude futures-only holidays.
    sessions = frames["SPY"].close.dropna().index.intersection(frames["QQQ"].close.dropna().index)
    if not len(sessions) or (completed_cutoff(now) - sessions[-1].date()).days > 4:
        raise ValueError("Cash-session reference dates are stale or missing")
    for key in ASSETS:
        bars = frames[key].reindex(sessions)
        valid = (bars[["open","close","low","high","volume"]].gt(0).all(axis=1)
                 & bars.low.le(bars[["open","close"]].min(axis=1))
                 & bars.high.ge(bars[["open","close"]].max(axis=1)))
        if not valid.iloc[-1] or valid.sum() < (200 if period=="1y" else 2000):
            raise ValueError(f"{key} lacks verified futures OHLCV on {sessions[-1].date()} or sufficient history")
        if not valid.tail(200).all():
            raise ValueError(f"{key} has incomplete recent futures bars")
        frames[key] = bars.where(valid)
    raw = pd.concat(frames, axis=1).swaplevel(axis=1).reindex(sessions)
    raw.columns = pd.MultiIndex.from_tuples([(f.title(), k) for f,k in raw.columns])
    return raw
