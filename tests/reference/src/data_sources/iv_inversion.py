"""
src/data_sources/iv_inversion.py
--------------------------------
BSM 理論價與隱含波動率反推的共用純函數。

多個資料源（TAIFEX MIS、新浪中國 ETF 期權等）不提供 IV，各自的 adapter 需要從
報價中值反推。這是通用數學，不含任何交易所特定邏輯，所以抽成共用模組；
「交易所特定的解析邏輯只能留在對應 adapter」的規則不適用於這裡。

q=0 的樸素假設由呼叫端自行承擔並在各 adapter 的 docstring 聲明。
"""

import math


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bsm_price(underlying: float, strike: float, time_to_expiry: float,
              iv: float, risk_free_rate: float, option_type: str) -> float:
    """標準 BSM 理論價（q=0），單位與輸入一致"""
    if time_to_expiry <= 0 or iv <= 0:
        intrinsic = underlying - strike if option_type == "call" else strike - underlying
        return max(intrinsic, 0.0)

    sqrt_t = math.sqrt(time_to_expiry)
    d1 = (math.log(underlying / strike) + (risk_free_rate + 0.5 * iv ** 2) * time_to_expiry) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    discount = math.exp(-risk_free_rate * time_to_expiry)

    if option_type == "call":
        return underlying * _norm_cdf(d1) - strike * discount * _norm_cdf(d2)
    return strike * discount * _norm_cdf(-d2) - underlying * _norm_cdf(-d1)


def implied_vol(price: float, underlying: float, strike: float, time_to_expiry: float,
                risk_free_rate: float, option_type: str,
                low: float = 1e-4, high: float = 5.0, iterations: int = 80) -> float | None:
    """二分法反推隱含波動率。價格低於無套利下界（無解）或超出上界時回傳 None。"""
    if price <= 0 or time_to_expiry <= 0:
        return None
    if price <= bsm_price(underlying, strike, time_to_expiry, low, risk_free_rate, option_type):
        return None  # 貼著內在價值，反推不出有意義的 IV
    if price >= bsm_price(underlying, strike, time_to_expiry, high, risk_free_rate, option_type):
        return None  # 超出上界，視為異常報價

    for _ in range(iterations):
        mid = (low + high) / 2
        if bsm_price(underlying, strike, time_to_expiry, mid, risk_free_rate, option_type) < price:
            low = mid
        else:
            high = mid
    return round((low + high) / 2, 6)
