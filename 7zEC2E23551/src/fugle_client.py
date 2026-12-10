from __future__ import annotations
import os, time, requests
from datetime import date
from typing import Any

BASE = "https://api.fugle.tw/marketdata/v1.0/stock"

class FugleClient:
    def __init__(self, api_key: str | None = None, rpm: int = 50):
        self.api_key = api_key or os.getenv("FUGLE_API_KEY")
        if not self.api_key:
            raise RuntimeError("請設定環境變數 FUGLE_API_KEY")
        self.session = requests.Session()
        self.session.headers.update({"X-API-KEY": self.api_key})
        self.delay = 60 / max(1, rpm)
        self.last_call = 0.0

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        wait = self.delay - (time.monotonic() - self.last_call)
        if wait > 0: time.sleep(wait)
        url = f"{BASE}/{path.lstrip('/')}"
        for attempt in range(6):
            r = self.session.get(url, params=params, timeout=45)
            self.last_call = time.monotonic()
            if r.status_code == 404:
                return {"data": []}
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(60, 2 ** attempt * 2))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Fugle API retries exceeded: {url} {params}")

    def tickers(self) -> list[dict]:
        # Fetch both currently listed markets; do not filter attention/disposition/halted stocks.
        rows = []
        for exchange in ("TWSE", "TPEx"):
            payload = self.get("intraday/tickers", {"type": "EQUITY", "exchange": exchange})
            rows.extend(payload.get("data", []))
        unique = {str(x["symbol"]): {**x, "exchange": x.get("exchange")} for x in rows if x.get("symbol")}
        return sorted(unique.values(), key=lambda x: str(x["symbol"]))

    def candles(self, symbol: str, start: date, end: date, adjusted: bool) -> list[dict]:
        if (end - start).days >= 365:
            raise ValueError("Fugle 單次查詢區間必須小於一年")
        params = {
            "from": start.isoformat(), "to": end.isoformat(), "timeframe": "D",
            "adjusted": "true" if adjusted else "false",
            "sort": "asc", "fields": "open,high,low,close,volume,turnover,change"
        }
        return self.get(f"historical/candles/{symbol}", params).get("data", [])

    def corporate_actions(self, start: date, end: date, endpoint: str) -> list[dict]:
        params = {"start_date": start.isoformat(), "end_date": end.isoformat(), "sort": "asc"}
        return self.get(f"corporate-actions/{endpoint}", params).get("data", [])
