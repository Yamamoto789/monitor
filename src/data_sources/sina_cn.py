"""
src/data_sources/sina_cn.py
---------------------------
中國場內 ETF 期權的資料源 adapter：透過新浪財經行情接口抓取上交所/深交所
ETF 期權（50ETF/300ETF/500ETF/科創50 等）的合約報價，轉成本專案標準
input schema，對應 market = "CN_EQUITY"。

背景：中國場內**沒有個股期權**（僅券商櫃檯場外、無公開行情），場內品種為
ETF 期權與中金所股指期權；ETF 期權即等效的指數期權訊號來源。交易所本身
不提供免費可程式化的行情 API，境內通行做法是走行情商轉發源（新浪/騰訊），
免費、近即時（快照級），但**非官方授權接口，格式可能隨時變動**——這正是
把它關在獨立 adapter 裡的原因，斷了只需要改這個檔案。

端點（免金鑰）：
- 合約代碼清單：https://hq.sinajs.cn/list=OP_UP_{ETF代碼}{YYMM} （認購）
                https://hq.sinajs.cn/list=OP_DOWN_{ETF代碼}{YYMM}（認沽）
  回傳該月份全部合約的 CON_OP_XXXXXXXX 代碼。月份用「未來 12 個月逐月試探、
  保留非空月份」的方式發現，不依賴另一個結構不穩定的月份清單接口。
- 合約報價：https://hq.sinajs.cn/list=CON_OP_x,CON_OP_y,...（可批量）
  逗號分隔欄位，本 adapter 用到的索引（實測 2026-07 格式）：
    [1] 買一價  [3] 賣一價  [5] 持倉量  [7] 行權價  [32] 行情時間
    [41] 成交量  [45] C/P  [46] 到期日
- 標的 ETF 現價：https://hq.sinajs.cn/list=s_sh{代碼} 或 s_sz{代碼}
- 以上都需要帶 Referer: https://finance.sina.com.cn 否則拒絕回應

IV：新浪不提供，由 adapter 用 BSM 從 (bid+ask)/2 反推
（共用 data_sources/iv_inversion.py；q=0 樸素假設，ETF 分紅季會有偏差）。
delta 填 null 走 normalize.py fallback。

已知限制：
- 非官方接口，穩定性低於交易所官方源；回應為 GBK 編碼（僅中文名稱欄位受影響，
  本 adapter 只取數值欄位，以 latin-1 解碼避免崩潰）
- 快照級行情（秒~分鐘級延遲），收盤後為收盤快照
- 標的代碼需自行指定（例：510050 上證50ETF、510300 滬深300ETF、
  510500 中證500ETF、588000 科創50ETF；5/6 開頭走 sh、1 開頭走 sz）
- 中金所股指期權（IO/MO/HO）不在新浪此接口內，接的話另開 adapter
"""

import json
import urllib.request
from data_sources.http_client import urlopen
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from data_sources.iv_inversion import implied_vol
from market_calendar import year_fraction_to_expiry


CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"

SINA_HQ_ENDPOINT = "https://hq.sinajs.cn/list={codes}"

# 報價欄位索引（實測 2026-07 的欄位佈局，格式變動時只需要改這裡）
_F_BID, _F_ASK, _F_OI, _F_STRIKE = 1, 3, 5, 7
_F_QUOTE_TIME, _F_VOLUME, _F_CP, _F_EXPIRY = 32, 41, 45, 46
_MIN_FIELDS = 47

_QUOTE_BATCH_SIZE = 80


def _shanghai_timestamp(value: str) -> str:
    local = datetime.fromisoformat(value).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    return local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def load_data_source_params() -> dict:
    with open(CONFIG_DIR / "data_source_params.json", "r", encoding="utf-8") as f:
        return json.load(f)


def load_market_params(market: str) -> dict:
    with open(CONFIG_DIR / "market_params.json", "r", encoding="utf-8") as f:
        return json.load(f)[market]


def _http_get(codes: str, timeout: float) -> str:
    req = urllib.request.Request(
        SINA_HQ_ENDPOINT.format(codes=codes),
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"},
    )
    with urlopen(req, timeout=timeout) as resp:
        # 回應是 GBK；只有合約中文簡稱欄位非 ASCII，本 adapter 不使用該欄位，
        # 用 latin-1 無損解碼避免編碼錯誤
        return resp.read().decode("latin-1")


def parse_hq_response(text: str) -> dict:
    """把 'var hq_str_XXX=\"...\";' 格式解析成 {變數名: 欄位list}（純函數）"""
    result = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("var hq_str_") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        value = value.strip().rstrip(";").strip('"')
        result[name.replace("var hq_str_", "")] = value.split(",") if value else []
    return result


def underlying_hq_code(etf_code: str) -> str:
    """ETF 代碼 -> 新浪現價查詢代碼（5/6 開頭上交所、1 開頭深交所）"""
    prefix = "sz" if etf_code.startswith("1") else "sh"
    return f"s_{prefix}{etf_code}"


def fetch_raw(etf_code: str = "510300", months_ahead: int = 12, timeout: float = 15.0) -> dict:
    """抓合約代碼（逐月試探）+ 批量報價 + 標的現價，回傳原始欄位資料"""
    today = date.today()
    contract_codes: list[str] = []
    for offset in range(months_ahead):
        month_total = today.year * 12 + (today.month - 1) + offset
        ym = f"{month_total // 12 % 100:02d}{month_total % 12 + 1:02d}"
        listing = parse_hq_response(_http_get(
            f"OP_UP_{etf_code}{ym},OP_DOWN_{etf_code}{ym}", timeout))
        for fields in listing.values():
            contract_codes.extend(c for c in fields if c.startswith("CON_OP_"))

    contract_codes = sorted(set(contract_codes))
    if not contract_codes:
        raise ValueError(f"新浪接口查不到 {etf_code} 的任何期權合約（代碼錯誤或接口變動）")

    quotes = {}
    for i in range(0, len(contract_codes), _QUOTE_BATCH_SIZE):
        batch = contract_codes[i:i + _QUOTE_BATCH_SIZE]
        quotes.update(parse_hq_response(_http_get(",".join(batch), timeout)))

    spot_fields = parse_hq_response(_http_get(underlying_hq_code(etf_code), timeout))

    return {
        "etf_code": etf_code,
        "quotes": quotes,
        "underlying_fields": next(iter(spot_fields.values()), []),
    }


def convert_to_standard_schema(
    raw: dict,
    market: str = "CN_EQUITY",
    max_reasonable_iv: float | None = None,
    skip_zero_bid: bool = True,
) -> dict:
    """
    把新浪原始欄位轉成標準 input schema（純函數，不打網路）。
    - 欄位數不足（接口格式變動/髒資料）的合約防禦性跳過
    - bid=0、已過期、IV 反推無解或超過門檻的合約濾掉（理由同 taifex/cboe）
    """
    if max_reasonable_iv is None:
        max_reasonable_iv = load_data_source_params()["sina_cn"]["max_reasonable_iv"]

    risk_free_rate = load_market_params(market)["risk_free_rate"]

    underlying_fields = raw["underlying_fields"]
    # s_sh 簡版報價：[名稱, 現價, 漲跌, 漲跌幅, 成交量, 成交額]
    if len(underlying_fields) < 2 or float(underlying_fields[1] or 0) <= 0:
        raise ValueError("新浪接口取不到標的 ETF 現價")
    underlying_price = float(underlying_fields[1])

    as_of_date, timestamp = None, None
    options = []
    for fields in raw["quotes"].values():
        if len(fields) < _MIN_FIELDS:
            continue  # 接口格式變動或髒資料，防禦性跳過

        try:
            bid = float(fields[_F_BID])
            ask = float(fields[_F_ASK])
            strike = float(fields[_F_STRIKE])
            volume = int(float(fields[_F_VOLUME]))
            open_interest = int(float(fields[_F_OI]))
            expiration = fields[_F_EXPIRY]
            option_type = {"C": "call", "P": "put"}[fields[_F_CP]]
        except (ValueError, KeyError):
            continue

        if timestamp is None and len(fields[_F_QUOTE_TIME]) >= 10:
            as_of_date = fields[_F_QUOTE_TIME][:10]
            timestamp = _shanghai_timestamp(fields[_F_QUOTE_TIME])

        if len(expiration) != 10 or (as_of_date and expiration < as_of_date):
            continue
        if skip_zero_bid and (bid <= 0 or ask <= 0 or ask < bid):
            continue

        mid = (bid + ask) / 2 if (bid and ask) else (bid or ask)
        effective_timestamp = timestamp or _shanghai_timestamp(f"{expiration} 15:00:00")
        time_to_expiry = year_fraction_to_expiry(effective_timestamp, expiration, market)
        iv = implied_vol(mid, underlying_price, strike, time_to_expiry,
                         risk_free_rate, option_type)
        if iv is None or iv <= 0 or iv > max_reasonable_iv:
            continue

        options.append({
            "expiration": expiration,
            "strike": strike,
            "type": option_type,
            "bid": bid,
            "ask": ask,
            "mid": round(mid, 6),
            "iv": iv,
            "iv_source": "adapter_bsm_inverted",
            "volume": volume,
            "open_interest": open_interest,
            "greeks": {"delta": None},
        })

    if not options:
        raise ValueError("轉換後沒有任何可用合約（接口格式可能已變動，請檢查欄位索引）")

    snapshot_timestamp = timestamp or _shanghai_timestamp(f"{date.today().isoformat()} 15:00:00")
    return {
        "symbol": raw["etf_code"],
        "market": market,
        "underlying_price": underlying_price,
        "timestamp": snapshot_timestamp,
        "options": options,
        "source_metadata": {
            "provider": "Sina simplified quote",
            "analysis_price": {
                "value": underlying_price,
                "source_field": "underlying_fields[1]",
                "kind": "near_real_time_quote",
                "timestamp": snapshot_timestamp,
                "is_fallback": False,
                "intraday_eligible": True,
                "label": "新浪 ETF 近即時價",
            },
        },
    }


def fetch_and_convert(etf_code: str = "510300", market: str = "CN_EQUITY") -> dict:
    """一步到位：抓新浪行情 + 轉換成本專案標準 schema"""
    raw = fetch_raw(etf_code)
    return convert_to_standard_schema(raw, market)


if __name__ == "__main__":
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    etf_code = sys.argv[1] if len(sys.argv) > 1 else "510300"
    standardized = fetch_and_convert(etf_code)
    print(json.dumps(standardized, indent=2, ensure_ascii=False))
