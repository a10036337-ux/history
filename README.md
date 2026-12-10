# Taiwan Stock Adjusted Price Pipeline (Fugle)

以 Fugle REST API 建立「使用者指定股票清單」的日 K 資料庫：原始 OHLCV、Fugle 前還原 OHLCV、股務事件、還原係數稽核、每日更新及簡易回測。

## Important data limitations

- Fugle 上市櫃個股日 K 最早自 2010 年；這個專案不會假造 2006–2009 的資料。
- 單次歷史 K 線查詢必須小於 1 年，因此程式以 364 天分段。
- `adjusted=true` 調整 OHLC，不調整 volume/turnover；現金增資不還原；價格到小數點後兩位，從 adj/raw 推導係數會有捨入誤差。
- Fugle 還原序列以最新公司行動為基準重算，不提供歷史時點版本。公司行動新增時，程式對受影響股票全歷史重抓，避免舊價格未同步調整。
- 公司行動端點需要 Fugle Developer 以上方案。若沒有權限，pipeline 會失敗並停止，不會假裝已驗證。
- Tickers endpoint 是目前標的清單；因此本專案只處理 `config/symbols.txt` 明確列出的股票，不會自動抓取全部上市櫃股票；股票範圍依清單內容決定。若要避免 survivorship bias，需另建歷史上市櫃名單與下市資料來源。

## Setup

1. 建立 GitHub repository，將本專案推上去。
2. Fugle API 方案需有歷史行情權限；若要抓公司行動，需 Developer 以上。
3. GitHub repo → Settings → Secrets and variables → Actions → New repository secret：`FUGLE_API_KEY`。
4. 修改 `.github/workflows/daily.yml` 的排程時間（預設 UTC 10:30，即台灣 18:30）。
5. 先編輯 `config/symbols.txt`，每行填一個股票代號（例如 2330、0050），只放你要追蹤的股票。Actions → Taiwan selected-stock adjusted prices → Run workflow → 選 `backfill`。系統只會補齊清單內股票，不會抓取全市場；後續 schedule 也只更新同一份清單。若要增刪股票，直接修改 `config/symbols.txt` 並 commit。

本機執行：

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # Windows 可手動複製
# 將 FUGLE_API_KEY 填入 .env，並載入環境變數
python src/pipeline.py --mode backfill --symbols-file config/symbols.txt
python src/pipeline.py --mode incremental --symbols-file config/symbols.txt
```

Windows PowerShell 載入 `.env` 範例：

```powershell
$env:FUGLE_API_KEY="你的API_KEY"
$env:START_DATE="2010-01-01"
python src/pipeline.py --mode backfill
```

## Data layout

- `data/prices/{symbol}_adjusted.parquet`、`{symbol}_raw.parquet`: date, symbol, price_type, OHLC, volume, turnover, change。原始與還原價格分開保存。
- `data/reference/universe.parquet`: 每次更新的使用者指定股票清單快照。
- `data/reference/dividends.parquet`: Fugle 除權息事件。
- `data/reference/capital_changes.parquet`: 減資、分割、面額變更等事件。
- `data/audit/adjustment_audit.parquet`: raw/adjusted 同日比率、OHLC 比率差異、稽核狀態。
- `data/run_manifest.json`: 每次執行清單。

## Validation and backtest

```bash
pytest -q
python src/backtest.py
```

還原係數以同一日期 `adjusted_close / raw_close` 推導，僅供稽核趨勢；因 Fugle 還原價格四捨五入到小數點後兩位，不可視為精確係數。若要實際交易損益，請用原始價格，並把現金股利、股票股利、減資等事件逐筆轉成持倉與現金流；不可直接拿還原價格當成交價。

## Storage note

全市場逐日 Parquet 長期成長可能讓 Git repository 過大。正式長期運作建議把 `data/` 改存 S3 / Cloudflare R2 / Google Cloud Storage 或資料庫，GitHub Actions 僅負責排程與程式版本；若堅持 GitHub 儲存，需監控 repository 大小與 Actions 執行時間。

## 指定股票清單

編輯 `config/symbols.txt`，每行一個代號，保留前導零（例如 `0050`）。支援 `#` 註解及逗號分隔。清單為空時程式會停止，絕不退回抓取全市場。歷史補齊及每日增量都只處理清單內股票。
