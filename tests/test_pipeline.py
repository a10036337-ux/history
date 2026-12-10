from datetime import date
import pandas as pd
from pipeline import chunks, normalize, audit_raw_adjusted, load_symbols

def test_chunks_under_one_year():
    xs = list(chunks(date(2010,1,1), date(2012,1,1)))
    assert all((b-a).days < 365 for a,b in xs)
    assert xs[0][0] == date(2010,1,1) and xs[-1][1] == date(2012,1,1)

def test_normalize():
    x = normalize([{"date":"2024-01-02","open":10,"high":11,"low":9,"close":10.5,"volume":100}], "2330", True)
    assert x.iloc[0].symbol == "2330" and x.iloc[0].price_type == "adjusted"

def test_factor_audit():
    raw = normalize([{"date":"2024-01-02","open":10,"high":11,"low":9,"close":10,"volume":100}], "2330", False)
    adj = normalize([{"date":"2024-01-02","open":9,"high":9.9,"low":8.1,"close":9,"volume":100}], "2330", True)
    a = audit_raw_adjusted(raw, adj)
    assert a.iloc[0].audit_status == "PASS"


def test_load_symbols_deduplicates_and_keeps_leading_zeroes(tmp_path):
    f = tmp_path / "symbols.txt"
    f.write_text("# watchlist\n2330\n0050, 00878\n2330 # duplicate\n", encoding="utf-8")
    assert load_symbols(f) == ["2330", "0050", "00878"]


def test_load_symbols_rejects_empty_list(tmp_path):
    f = tmp_path / "symbols.txt"
    f.write_text("# empty\n", encoding="utf-8")
    try:
        load_symbols(f)
    except RuntimeError:
        pass
    else:
        raise AssertionError("empty watchlist must fail closed")
