"""Minimal adjusted-price research example. For executable trading PnL use raw prices + explicit corporate-action cashflows."""
from pathlib import Path
import pandas as pd

def load_symbol(symbol, data_dir="data"):
    p = Path(data_dir) / "prices" / f"{symbol}.parquet"
    if not p.exists(): raise FileNotFoundError(p)
    df = pd.read_parquet(p).sort_values("date")
    df["date"] = pd.to_datetime(df["date"])
    return df

def moving_average_signal(df, fast=20, slow=60):
    x = df.copy()
    x["ma_fast"] = x["close"].rolling(fast, min_periods=fast).mean()
    x["ma_slow"] = x["close"].rolling(slow, min_periods=slow).mean()
    x["signal"] = (x["ma_fast"] > x["ma_slow"]).astype(int)
    # Avoid look-ahead: today's close signal is tradable no earlier than next session.
    x["position"] = x["signal"].shift(1).fillna(0)
    x["return"] = pd.to_numeric(x["close"], errors="coerce").pct_change().fillna(0)
    x["strategy_return"] = x["position"] * x["return"]
    x["equity"] = (1 + x["strategy_return"]).cumprod()
    return x

if __name__ == "__main__":
    df = moving_average_signal(load_symbol("2330"))
    print(df.tail())
    print("Total return:", round((df.equity.iloc[-1] - 1) * 100, 2), "%")
