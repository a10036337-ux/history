from __future__ import annotations
import os, json, argparse
from datetime import date, timedelta
from pathlib import Path
import pandas as pd
from fugle_client import FugleClient
from storage import Store

PRICE_COLS = ["open", "high", "low", "close"]


def load_symbols(path: str | Path) -> list[str]:
    """Read a user-maintained one-symbol-per-line watchlist; never defaults to all stocks."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"找不到指定股票清單：{path}")
    symbols = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        value = line.split("#", 1)[0].strip()
        if not value:
            continue
        # Keep leading zeroes (e.g. 0050); accept comma-separated entries too.
        symbols.extend(x.strip() for x in value.split(",") if x.strip())
    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        raise RuntimeError(f"股票清單 {path} 是空的。請至少填入一個股票代號。")
    invalid = [x for x in symbols if not x.isalnum()]
    if invalid:
        raise ValueError(f"股票代號格式不正確：{invalid}")
    return symbols

def chunks(start: date, end: date):
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=364), end)
        yield cur, stop
        cur = stop + timedelta(days=1)

def normalize(rows, symbol, adjusted):
    if not rows: return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"]).dt.date.astype(str)
    df["symbol"] = str(symbol)
    df["price_type"] = "adjusted" if adjusted else "raw"
    keep = ["date", "symbol", "price_type", "open", "high", "low", "close", "volume", "turnover", "change"]
    for c in keep:
        if c not in df: df[c] = pd.NA
    return df[keep].drop_duplicates(["date"], keep="last").sort_values("date")

def fetch_period(client, symbol, start, end, adjusted):
    parts = []
    for a, b in chunks(start, end):
        try:
            parts.append(normalize(client.candles(symbol, a, b, adjusted), symbol, adjusted))
        except Exception as e:
            print(f"WARN {symbol} {a}..{b} adjusted={adjusted}: {e}")
            raise
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

def audit_raw_adjusted(raw, adj):
    if raw.empty or adj.empty: return pd.DataFrame()
    m = raw.merge(adj, on=["date", "symbol"], suffixes=("_raw", "_adj"))
    out = []
    for c in PRICE_COLS:
        m[f"factor_{c}"] = pd.to_numeric(m[f"{c}_adj"], errors="coerce") / pd.to_numeric(m[f"{c}_raw"], errors="coerce")
    factors = m[[f"factor_{c}" for c in PRICE_COLS]].replace([float("inf"), -float("inf")], pd.NA)
    m["factor_spread"] = factors.max(axis=1) - factors.min(axis=1)
    m["factor_close"] = m["factor_close"]
    m["ohlc_valid"] = (
        (pd.to_numeric(m["high_adj"]) >= pd.to_numeric(m["low_adj"])) &
        (pd.to_numeric(m["high_raw"]) >= pd.to_numeric(m["low_raw"])) &
        (m["factor_spread"].fillna(0) <= 0.015)
    )
    m["audit_status"] = m["ohlc_valid"].map({True: "PASS", False: "REVIEW"})
    cols = ["date", "symbol", "factor_open", "factor_high", "factor_low", "factor_close", "factor_spread", "ohlc_valid", "audit_status"]
    return m[cols]

def run(mode="incremental", symbols_arg=None, symbols_file=None):
    root = os.getenv("DATA_DIR", "data")
    start_all = date.fromisoformat(os.getenv("START_DATE", "2010-01-01"))
    today = date.today()
    client = FugleClient(rpm=int(os.getenv("REQUESTS_PER_MINUTE", "50")))
    store = Store(root)

    # Explicit allow-list only. There is intentionally no all-market fallback.
    if symbols_arg:
        symbols = list(dict.fromkeys(x.strip() for x in symbols_arg.split(",") if x.strip()))
    else:
        symbols = load_symbols(symbols_file or os.getenv("SYMBOLS_FILE", "config/symbols.txt"))
    if not symbols:
        raise RuntimeError("指定股票清單是空的；為避免誤抓全市場，程式已停止。")

    selected = set(symbols)
    store.write_table("universe", [{"symbol": x, "snapshot_date": today.isoformat(), "source": "user_watchlist"} for x in symbols])

    # Corporate-actions endpoint may return market-wide events; retain only watchlist symbols.
    action_start = date(2010, 1, 1) if mode == "backfill" else today - timedelta(days=14)
    dividends_all = client.corporate_actions(action_start, today, "dividends")
    capital_all = client.corporate_actions(action_start, today, "capital-changes")
    dividends = [x for x in dividends_all if str(x.get("symbol", "")) in selected]
    capital = [x for x in capital_all if str(x.get("symbol", "")) in selected]
    store.write_table("dividends", dividends)
    store.write_table("capital_changes", capital)
    affected = {str(x.get("symbol")) for x in dividends + capital if x.get("symbol")}

    manifest = []
    for i, symbol in enumerate(symbols, 1):
        old_adj = store.read_prices(symbol, "adjusted")
        if mode == "backfill" or old_adj.empty or symbol in affected:
            # Full history refresh for affected symbols because a new action changes ALL prior adjusted prices.
            start = start_all
        else:
            # Re-fetch overlap window for late corrections.
            old_dates = pd.to_datetime(old_adj["date"], errors="coerce")
            last = old_dates.max().date() if old_dates.notna().any() else start_all
            start = max(start_all, last - timedelta(days=10))
        if start > today:
            continue
        adj = fetch_period(client, symbol, start, today, True)
        raw = fetch_period(client, symbol, start, today, False)
        if not old_adj.empty and start > start_all:
            adj = pd.concat([old_adj[old_adj["date"] < start.isoformat()], adj], ignore_index=True)
        store.write_prices(symbol, adj, "adjusted")
        if start > start_all:
            raw_old = store.read_prices(symbol, "raw")
            if not raw_old.empty:
                raw = pd.concat([raw_old[raw_old["date"] < start.isoformat()], raw], ignore_index=True)
        store.write_prices(symbol, raw, "raw")
        audit = audit_raw_adjusted(raw, normalize(adj.to_dict("records"), symbol, True))
        store.write_audit(audit)
        manifest.append({"symbol": symbol, "rows_fetched": len(adj), "from": start.isoformat(), "to": today.isoformat(), "full_refresh": start == start_all})
        print(f"Progress {i}/{len(symbols)}: {symbol}")

    Path(root, "run_manifest.json").write_text(json.dumps({"run_date": today.isoformat(), "mode": mode, "symbols": len(symbols), "selected_symbols": symbols, "results": manifest}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Completed: {len(manifest)} selected symbols; mode={mode}")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["backfill", "incremental"], default="incremental")
    p.add_argument("--symbols", default=os.getenv("SYMBOLS", ""))
    p.add_argument("--symbols-file", default=os.getenv("SYMBOLS_FILE", "config/symbols.txt"))
    a = p.parse_args()
    run(a.mode, a.symbols or None, a.symbols_file)
