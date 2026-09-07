"""
src/market_hours.py
--------------------
判斷美股現在是否在正常交易時段（週一至週五 9:30-16:00 America/New_York），
純函數、不打網路、不依賴任何專案內其他模組。用來決定 US_EQUITY 期權分析
（main.py / server.py）在使用者沒有明確指定 --source 時，預設使用 Cboe。

刻意不處理的情況（見 docs/superpowers/specs/2026-07-17-market-hours-source-default-design.md
的「範圍」一節）：美股國定假日、感恩節等提前收盤日。這些情況下，本模組的
判斷可能跟「市場實際上有沒有開盤」不完全一致，但不會造成資料錯誤——只是
預設值選得不夠聰明而已，IBKR 資料源本身「失敗自動退回 Cboe」的既有機制
會兜底。
"""

from datetime import datetime
from zoneinfo import ZoneInfo

_MARKET_TZ = ZoneInfo("America/New_York")
_MARKET_OPEN_HOUR = 9
_MARKET_OPEN_MINUTE = 30
_MARKET_CLOSE_HOUR = 16


def is_us_equity_market_open(now: datetime | None = None) -> bool:
    """
    美股現在是不是在正常交易時段（週一至週五 9:30-16:00 America/New_York）。

    `now` 可傳入一個帶時區的（aware）datetime 方便寫測試，本函數會轉換成
    America/New_York 再判斷；不傳的話用目前真實時間（`datetime.now(_MARKET_TZ)`，
    一定是 aware）。刻意不接受 naive datetime——真正的呼叫端只會用預設的
    「現在」，naive 輸入只可能來自測試，與其猜測該視為哪個時區，不如要求
    呼叫端（包含測試）明確帶上時區。
    """
    if now is None:
        now = datetime.now(_MARKET_TZ)
    else:
        now = now.astimezone(_MARKET_TZ)

    if now.weekday() >= 5:  # 5=Saturday, 6=Sunday
        return False

    open_time = now.replace(
        hour=_MARKET_OPEN_HOUR, minute=_MARKET_OPEN_MINUTE, second=0, microsecond=0)
    close_time = now.replace(
        hour=_MARKET_CLOSE_HOUR, minute=0, second=0, microsecond=0)
    return open_time <= now < close_time


def default_options_source(now: datetime | None = None) -> str:
    """US_EQUITY 期權分析在使用者沒指定 source 時該用的預設值。"""
    return "cboe"
