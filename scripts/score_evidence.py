"""Historical score bands on fully observed sessions. Inputs end at the signal close."""
import numpy as np
import pandas as pd


def score_history(close, volume, ticker, core):
    out = core[["fragility", "recovery"]].where(
        core[["fragility_coverage", "recovery_coverage"]].set_axis(
            ["fragility", "recovery"], axis=1
        ).eq(100)
    ).copy()
    x = close[ticker]
    returns = x.pct_change(fill_method=None)
    def ema(s):
        return s.ewm(span=20, adjust=False, min_periods=20).mean()
    def change(s, days):
        return s.pct_change(days, fill_method=None)
    def weighted(parts):
        # A missing component excludes the date from this score's comparison.
        return pd.concat([flag.where(value.notna()).astype(float) * weight
                          for weight, value, flag in parts], axis=1).sum(axis=1, skipna=False)
    def positive(weight, values):
        return weight, values, values > 0

    breadth = close.RSP / close.SPY
    semi = close.SOXX / close.QQQ
    credit = close.HYG / close.LQD
    vix = close["^VIX"]
    vvix = close["^VVIX"]
    term = vix / close["^VIX3M"]
    weak = pd.concat([s.lt(ema(s)).where(s.notna() & ema(s).notna())
                      for s in (close.IWM / close.SPY, close.XLY / close.XLP,
                                close.XLK / close.XLU)], axis=1).sum(axis=1, skipna=False)
    weak = pd.to_numeric(weak)
    accel = returns.rolling(5).std() / returns.rolling(20).std().replace(0, np.nan)
    vol = volume[ticker]
    down = vol.mul((returns < 0).where(returns.notna())).rolling(10).sum() / vol.rolling(10).sum()
    reds = returns.lt(0).where(returns.notna()).rolling(10).sum()
    drawdown = x / x.rolling(63, min_periods=20).max() - 1
    vvix_rel = vvix / ema(vvix)
    credit5 = change(credit, 5)
    out["warning"] = weighted([(20, weak, weak >= 2), (15, accel, accel >= 1.3),
        (10, vvix_rel, vvix_rel >= 1.1), (10, term, term >= .95),
        (15, down, down >= .6), (10, reds, reds >= 7),
        (15, credit5, credit5 < 0), (5, drawdown, drawdown <= -.04)])
    ret3 = change(x, 3)
    vix5 = change(vix, 5)
    out["confirmation"] = weighted([positive(25, change(breadth, 5)), positive(25, credit5),
        positive(20, semi / ema(semi) - 1), positive(20, ret3), (10, vix5, vix5 < 0)])
    delta = x.diff()
    gain = delta.clip(lower=0).rolling(2).mean()
    loss = (-delta.clip(upper=0)).rolling(2).mean()
    rsi = (100 - 100 / (1 + gain / loss.replace(0, np.nan))).mask(loss.eq(0), 100)
    low = x.shift().rolling(10, min_periods=5).min()
    exhaustion = weighted([(50, x / low, x <= low * 1.015), (50, rsi, rsi < 15)])
    def divergence(weight, series, falling=False):
        move = change(series, 3).where(ret3.notna())
        return weight, move, (ret3 <= 0) & ((move < 0) if falling else (move > 0))
    divergences = weighted([divergence(35, credit), divergence(35, breadth), divergence(30, semi)])
    easing = weighted([divergence(60, vix, True), divergence(40, vvix, True)])
    follow = weighted([positive(40, returns), positive(30, ret3), positive(30, x / ema(x) - 1)])
    out["early"] = ((35 * divergences + 25 * easing + 20 * exhaustion + 20 * follow) / 100).round()
    return out


def band_statistics(scores, opening):
    result = {}
    for name, series in scores.items():
        bands = {}
        for horizon in (5, 10, 20):
            forward = (opening.shift(-1-horizon) / opening.shift(-1) - 1).where(series.notna()).dropna()
            if forward.empty:
                continue
            baseline = (forward > 0).mean() * 100
            for start in range(0, 100, 20):
                selected = forward[series.reindex(forward.index).between(start, start + (20 if start == 80 else 19))]
                bands.setdefault(str(start), {})[str(horizon)] = {
                    "n": len(selected), "wins": int((selected > 0).sum()),
                    "baseline": round(baseline, 2), "baseline_n": len(forward),
                    "median": round(100 * selected.median(), 3) if len(selected) else None}
        result[name] = bands
    return result
