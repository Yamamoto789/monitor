"""Offline synthetic input/output pairs from the original Python converters."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from normalize import normalize_options_chain
from data_sources import cboe, deribit, hkex, okx, sina_cn, taifex


def emit(raw, provider=None):
    source = provider.__name__.split(".")[-1] if provider else None
    if provider is cboe:
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 27, 17, 45, tzinfo=timezone.utc).astimezone(tz)
        with patch.object(cboe, "datetime", Clock):
            standard = cboe._validated(dict(raw), "SPX", "US_EQUITY")
    elif provider:
        standard = provider.convert_to_standard_schema(raw)
    else:
        standard = raw
    if source:
        standard["source"] = "sina" if source == "sina_cn" else source
    normalized = normalize_options_chain(standard)
    assert normalized["options"]
    print(json.dumps([source, raw, normalized], ensure_ascii=False, allow_nan=False))


for market in ("US_EQUITY", "CRYPTO", "PRECIOUS_METAL_COMEX", "TW_EQUITY",
               "HK_EQUITY", "JP_EQUITY", "KR_EQUITY", "CN_EQUITY"):
    emit(dict(
        symbol="TEST", market=market, underlying_price=100, timestamp="2026-03-06T15:17:01.103943",
        source_metadata={"timezone": "America/New_York"}, dividend_yield=0.011,
        market_liquidity={"test": 12}, source="test", realized_closes=[99, 102],
        session={"high": 103}, prior_session={"low": 95}, previous_close=102,
        options=[dict(type=kind, strike=strike, expiration=expiry, iv=iv, open_interest=10)
                 for kind in ("put", "call")
                 for strike in (60, 80, 95, 98, 100, 102, 105, 120, 151)
                 for expiry in ("2026-03-13", "2026-03-06", "2026-05-16T10:45:00",
                                "2026-08-14T10:45:00-04:00")
                 for iv in (0, 0.43)]))

emit(dict(
    symbol="SPX", underlying_price=100, timestamp="2026-11-27T12:25:00",
    source_timezone="America/New_York", risk_free_rate=-0.007,
    source_metadata={"analysis_price": {"kind": "delayed_quote", "is_fallback": True,
                     "fallback_reason": "test", "source_field": "quote.last"}},
    options=[
        dict(fetched_at="2026-11-27T17:25:00.000001Z"),
        dict(type="put", strike=100, expiration="2026-11-27", root="SPXW", iv=0.45,
             oi_available_at="2026-11-27T12:35:00", open_interest=5),
        dict(type="call", strike=100, expiration="2026-11-27", root="SPX", iv=0.45,
             fetched_at="2026-11-27T12:25:00", risk_free_rate=-0.01),
        dict(type="put", strike=94, greeks={"delta": -0.03, "theta": 5}, open_interest=2,
             open_interest_available_at="2026-11-27T17:25:00Z", dividend_yield=0.04),
        dict(type="call", strike=114, greeks={"delta": 0.1}, risk_free_rate=0),
    ]))

emit(dict(timestamp="2026-11-27 17:30:00", data=dict(
    symbol="SPX", current_price=100, high=101, low=95, close=97, prev_day_close=98,
    options=[dict(option=f"{root}261127{side}00100000", bid=1, ask=2, iv=0.25,
                  open_interest=8, volume=11, delta=None if side == "C" else -0.4)
             for side in ("C", "P") for root in ("SPX", "SPXW")])) , cboe)

emit(dict(currency="BTC", index_price=100.5, summaries=[
    dict(instrument_name=name, creation_timestamp=1780000000000 + i*1123,
         bid_price=bid, ask_price=0.0031234596, mark_iv=iv, volume=1.25,
         open_interest=2.5, underlying_price=forward)
    for i, (name,bid,iv,forward) in enumerate([
        ("BTC-3JUL26-100d25-C", 0.003, 42, 101),
        ("BTC-31JUL26-90-P", 0.002, 56.74, None),
        ("BTC-31JUL26-80-C", 0.002, 508, 103),
        ("BTC-31JUL26-80-P", None, 50, 108),
        ("invalid", 0.003, 40, 102)])]), deribit)

ids = ["ETH-USD-260731-100.25-C", "ETH-USD-260731-92-P",
       "ETH-USD-260731-70-C", "ETH-USD-260731-80-P", "oops"]
emit(dict(currency="ETH", index_price=101,
          opt_summary=[dict(instId=name, ts=str(1780000000234+i*1100), markVol="0.44",
                            deltaBS="0" if i == 0 else "") for i,name in enumerate(ids)],
          tickers=[dict(instId=name, bidPx="0.1", askPx="0.09" if i == 2 else "0.11",
                        vol24h="1.2") for i,name in enumerate(ids[:3])],
          open_interest=[dict(instId=ids[1], oi="18.25")]), okx)

emit(dict(RtData={"QuoteList": [
    dict(SymbolID="TXO-Q", DispEName="TXO", CDate="20260701", CTime="101010",
         CLastPrice="20000", CRefPrice="19900"),
    dict(SymbolID="TXO20000G6-O", DispEName="TXO076", CBidPrice1=255, CAskPrice1=260,
         CTotalVolume="40", OpenInterest="2"),
    dict(SymbolID="TX120000S6-O", DispEName="TX1 (2026/07/08)", CBidPrice1="0",
         CBestBidPrice="155", CBestAskPrice="156"),
    dict(SymbolID="TXO15000G6-O", DispEName="TXO076", CBidPrice1=1, CAskPrice1=2),
    dict(SymbolID="TXOinvalid-O"),
]}), taifex)

emit(dict(symbol="HSI", report_date="2026-07-02",
          futures_report="JUL-26  21,000 | 2 3 4 5 20,100 +13 | 2 3 4",
          options_report="""DAILY MARKET REPORT
JUL-26  20,000 C 0 | 0 0 0 450 +20 21 1,043 | 0 0 0 4,032 2
DEC-26  19000 P 0 | 0 0 0 320 -10 24 0 | 0 0 0 14 1
JUN-26  20000 P 0 | 0 0 0 150 -40 21 5 | 0 0 0 17 0
JUL-26  18000 P 0 | 0 0 0 5 -10 25 0 | 0 0 0 0 0"""), hkex)

def fields(cp, bid):
    row = [""] * 47
    row[1], row[3], row[5], row[7] = bid, "0.14", "200", "3.25"
    row[32], row[41], row[45], row[46] = "2026-07-01 10:14:00", "31", cp, "2026-07-29"
    return row

emit(dict(etf_code="510300", underlying_fields=["test", "3.26"],
          quotes={"a": fields("C","0.13"), "b": fields("P","0.1"),
                  "c": fields("C","0"), "d": []}), sina_cn)
