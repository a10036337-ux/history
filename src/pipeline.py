from __future__ import annotations
import os, json, argparse
from datetime import date, timedelta
from pathlib import Path
import pandas as pd
import requests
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
        if value:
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
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"]).dt.date.astype(str)
    df["symbol"] = str(symbol)
    df["price_type"] = "adjusted" if adjusted else "raw"
    keep = ["date", "symbol", "price_type", "open", "high", "low", "close", "volume", "turnover", "change"]
    for c in keep:
        if c not in df:
            df[c] = pd.NA
    return df[keep].drop_duplicates(["date"], keep="last").sort_values("date")


def fetch_period(client, symbol, start, end, adjusted):
    parts = []
    for a, b in chunks(start, end):
        rows = client.candles(symbol, a, b, adjusted)
        part = normalize(rows, symbol, adjusted)
        if not part.empty:
            parts.append(part)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def audit_raw_adjusted(raw, adj, corporate_actions_verified=False):
    if raw.empty or adj.empty:
        return pd.DataFrame()
    m = raw.merge(adj, on=["date", "symbol"], suffixes=("_raw", "_adj"))
    for c in PRICE_COLS:
        m[f"factor_{c}"] = (
            pd.to_numeric(m[f"{c}_adj"], errors="coerce") /
            pd.to_numeric(m[f"{c}_raw"], errors="coerce")
        )
    factors = m[[f"factor_{c}" for c in PRICE_COLS]].replace([float("inf"), -float("inf")], pd.NA)
    m["factor_spread"] = factors.max(axis=1) - factors.min(axis=1)
    m["ohlc_valid"] = (
        (pd.to_numeric(m["high_adj"], errors="coerce") >= pd.to_numeric(m["low_adj"], errors="coerce")) &
        (pd.to_numeric(m["high_raw"], errors="coerce") >= pd.to_numeric(m["low_raw"], errors="coerce")) &
        (m["factor_spread"].fillna(0) <= 0.015)
    )
    m["audit_status"] = m["ohlc_valid"].map({True: "PASS", False: "REVIEW"})
    # Ratio consistency is not independent verification of official corporate actions.
    m["corporate_actions_verified"] = bool(corporate_actions_verified)
    m["corporate_actions_audit_status"] = "VERIFIED" if corporate_actions_verified else "UNVERIFIED"
    return m[
        ["date", "symbol", "factor_open", "factor_high", "factor_low", "factor_close",
         "factor_spread", "ohlc_valid", "audit_status", "corporate_actions_verified",
         "corporate_actions_audit_status"]
    ]


def fetch_action_endpoint(client, start, end, endpoint):
    """A failed corporate-actions endpoint must not be mistaken for an empty result."""
    try:
        rows = client.corporate_actions(start, end, endpoint)
        return rows, {"status": "SUCCESS", "verified": True, "http_status": 200,
                      "records_returned": len(rows)}
    except requests.exceptions.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        state = "UNAVAILABLE_PERMISSION" if status in (401, 403) else "HTTP_ERROR"
        return None, {"status": state, "verified": False, "http_status": status,
                      "error": str(exc)[:500]}
    except Exception as exc:
        return None, {"status": "TEMPORARY_ERROR", "verified": False,
                      "http_status": None, "error": str(exc)[:500]}


def run(mode="incremental", symbols_arg=None, symbols_file=None):
    root = os.getenv("DATA_DIR", "data")
    start_all = date.fromisoformat(os.getenv("START_DATE", "2010-01-01"))
    today = date.today()
    client = FugleClient(rpm=int(os.getenv("REQUESTS_PER_MINUTE", "50")))
    store = Store(root)

    if symbols_arg:
        symbols = list(dict.fromkeys(x.strip() for x in symbols_arg.split(",") if x.strip()))
    else:
        symbols = load_symbols(symbols_file or os.getenv("SYMBOLS_FILE", "config/symbols.txt"))
    if not symbols:
        raise RuntimeError("指定股票清單是空的；為避免誤抓全市場，程式已停止。")

    selected = set(symbols)
    store.write_table("universe", [
        {"symbol": x, "snapshot_date": today.isoformat(), "source": "user_watchlist"}
        for x in symbols
    ])

    # Try both endpoints independently; preserve existing parquet tables on failure.
    action_start = date(2010, 1, 1) if mode == "backfill" else today - timedelta(days=14)
    dividends_all, dividends_status = fetch_action_endpoint(
        client, action_start, today, "dividends"
    )
    capital_all, capital_status = fetch_action_endpoint(
        client, action_start, today, "capital-changes"
    )
    if dividends_all is not None:
        dividends = [x for x in dividends_all if str(x.get("symbol", "")) in selected]
        store.write_table("dividends", dividends)
    else:
        dividends = []
        print(f"WARN dividends endpoint: {dividends_status}")
    if capital_all is not None:
        capital = [x for x in capital_all if str(x.get("symbol", "")) in selected]
        store.write_table("capital_changes", capital)
    else:
        capital = []
        print(f"WARN capital-changes endpoint: {capital_status}")

    actions_verified = bool(dividends_status["verified"] and capital_status["verified"])
    affected = {str(x.get("symbol")) for x in dividends + capital if x.get("symbol")}
    action_state = {
        "dividends": dividends_status,
        "capital_changes": capital_status,
        "verified": actions_verified,
    }

    full_refresh_on_unavailable = os.getenv(
        "FULL_REFRESH_WHEN_ACTIONS_UNAVAILABLE", "true"
    ).strip().lower() in ("1", "true", "yes", "on")
    force_full_refresh = (
        mode == "backfill" or
        (not actions_verified and full_refresh_on_unavailable)
    )

    results = []
    for i, symbol in enumerate(symbols, 1):
        old_adj = store.read_prices(symbol, "adjusted")
        if force_full_refresh or old_adj.empty or symbol in affected:
            start = start_all
        else:
            old_dates = pd.to_datetime(old_adj["date"], errors="coerce")
            last = old_dates.max().date() if old_dates.notna().any() else start_all
            start = max(start_all, last - timedelta(days=10))
        if start > today:
            continue

        adj = fetch_period(client, symbol, start, today, True)
        raw = fetch_period(client, symbol, start, today, False)

        if not old_adj.empty and start > start_all:
            adj = pd.concat(
                [old_adj[old_adj["date"] < start.isoformat()], adj],
                ignore_index=True
            )
        store.write_prices(symbol, adj, "adjusted")

        if start > start_all:
            old_raw = store.read_prices(symbol, "raw")
            if not old_raw.empty:
                raw = pd.concat(
                    [old_raw[old_raw["date"] < start.isoformat()], raw],
                    ignore_index=True
                )
        store.write_prices(symbol, raw, "raw")

        audit = audit_raw_adjusted(raw, adj, actions_verified)
        store.write_audit(audit)
        results.append({
            "symbol": symbol, "rows_fetched": len(adj),
            "from": start.isoformat(), "to": today.isoformat(),
            "full_refresh": start == start_all,
            "corporate_actions_verified": actions_verified,
        })
        print(f"Progress {i}/{len(symbols)}: {symbol}")

    manifest = {
        "run_date": today.isoformat(),
        "mode": mode,
        "symbols": len(symbols),
        "selected_symbols": symbols,
        "price_source": "Fugle historical candles",
        "adjustment_mode": "Fugle adjusted=true backward-adjusted",
        "corporate_actions": action_state,
        "corporate_actions_verified": actions_verified,
        "full_refresh_due_to_actions_unavailable": bool(
            not actions_verified and full_refresh_on_unavailable and mode != "backfill"
        ),
        "full_refresh_when_actions_unavailable_enabled": full_refresh_on_unavailable,
        "adjustment_audit_note": (
            "OHLC adjusted/raw ratios verify internal consistency only; they do not "
            "independently verify official corporate-action records or adjustment factors."
        ),
        "results": results,
    }
    Path(root, "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"Completed: {len(results)} selected symbols; mode={mode}; "
        f"corporate_actions_verified={actions_verified}"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["backfill", "incremental"], default="incremental")
    p.add_argument("--symbols", default=os.getenv("SYMBOLS", ""))
    p.add_argument("--symbols-file", default=os.getenv("SYMBOLS_FILE", "config/symbols.txt"))
    a = p.parse_args()
    run(a.mode, a.symbols or None, a.symbols_file)
