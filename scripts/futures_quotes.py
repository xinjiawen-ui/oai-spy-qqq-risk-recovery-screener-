"""Refresh public delayed Globex prices independently of daily scores."""
import datetime as dt
import json
import math
from pathlib import Path
from futures_data import SYMBOLS, chart

def main():
    quotes = {}
    for key, symbol in SYMBOLS.items():
        meta = chart(symbol, "5d", "60m")["meta"]
        price = meta["regularMarketPrice"]
        when = dt.datetime.fromtimestamp(meta["regularMarketTime"], dt.timezone.utc)
        if not math.isfinite(price) or price <= 0 or when > dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=2):
            raise ValueError(f"Invalid quote for {key}")
        quotes[key] = {"price": price, "as_of": when.isoformat(), "source": symbol}
    path = Path(__file__).resolve().parents[1] / "data/futures_quotes.json"
    path.write_text(json.dumps(quotes, indent=2, allow_nan=False))

if __name__ == "__main__":
    main()
