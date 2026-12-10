from pathlib import Path
import pandas as pd

class Store:
    def __init__(self, root="data"):
        self.root = Path(root)
        (self.root / "prices").mkdir(parents=True, exist_ok=True)
        (self.root / "reference").mkdir(parents=True, exist_ok=True)
        (self.root / "audit").mkdir(parents=True, exist_ok=True)

    def price_path(self, symbol, price_type="adjusted"):
        return self.root / "prices" / f"{symbol}_{price_type}.parquet"
    def read_prices(self, symbol, price_type="adjusted"):
        p = self.price_path(symbol, price_type)
        return pd.read_parquet(p) if p.exists() else pd.DataFrame()
    def write_prices(self, symbol, df, price_type=None):
        if df.empty: return
        price_type = price_type or str(df["price_type"].iloc[0])
        df = df.drop_duplicates(["date"], keep="last").sort_values("date")
        df.to_parquet(self.price_path(symbol, price_type), index=False, compression="zstd")

    def write_table(self, name, rows):
        p = self.root / "reference" / f"{name}.parquet"
        new = pd.DataFrame(rows)
        if p.exists():
            old = pd.read_parquet(p)
            new = pd.concat([old, new], ignore_index=True)
        if not new.empty:
            keys = [c for c in ("symbol", "date", "actionType", "haltDate") if c in new.columns]
            if keys: new = new.drop_duplicates(keys, keep="last")
            new.to_parquet(p, index=False, compression="zstd")

    def write_audit(self, df):
        if not df.empty:
            p = self.root / "audit" / "adjustment_audit.parquet"
            if p.exists(): df = pd.concat([pd.read_parquet(p), df], ignore_index=True)
            df.to_parquet(p, index=False, compression="zstd")
