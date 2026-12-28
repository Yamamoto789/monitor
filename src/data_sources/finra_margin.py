"""FINRA monthly customer margin statistics webpage adapter.

FINRA states that no data feed is available.  Network retrieval and HTML parsing
are separated so fixtures can be tested without internet access.
"""

from __future__ import annotations

import re
import urllib.request
from data_sources.http_client import urlopen
from datetime import datetime
from html.parser import HTMLParser


FINRA_URL = "https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics"


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_cell = False
        self.current_cell: list[str] = []
        self.current_row: list[str] = []
        self.rows: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("td", "th"):
            self.in_cell = True
            self.current_cell = []

    def handle_data(self, data: str) -> None:
        if self.in_cell:
            self.current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self.in_cell:
            self.current_row.append(" ".join(self.current_cell).strip())
            self.in_cell = False
        elif tag == "tr" and self.current_row:
            self.rows.append(self.current_row)
            self.current_row = []


def _amount(value: str) -> float:
    cleaned = re.sub(r"[^0-9.-]", "", value)
    if not cleaned:
        raise ValueError(f"FINRA 金額無法解析: {value}")
    return float(cleaned) * 1_000_000


def parse_margin_html(html: str) -> list[dict]:
    parser = _TableParser()
    parser.feed(html)
    rows = []
    for cells in parser.rows:
        if len(cells) < 4 or not re.fullmatch(r"[A-Z][a-z]{2}-\d{2}", cells[0]):
            continue
        month = datetime.strptime(cells[0], "%b-%y").strftime("%Y-%m")
        rows.append({
            "as_of": month,
            "debit_balance_usd": _amount(cells[1]),
            "cash_free_credit_usd": _amount(cells[2]),
            "margin_free_credit_usd": _amount(cells[3]),
        })
    if not rows:
        raise ValueError("FINRA margin 頁面沒有找到可解析的月度資料列")
    return sorted(rows, key=lambda row: row["as_of"], reverse=True)


def to_observations(rows: list[dict], market_cap_usd: float | None = None) -> list[dict]:
    latest = rows[0]
    net_debit = (
        latest["debit_balance_usd"]
        - latest["cash_free_credit_usd"]
        - latest["margin_free_credit_usd"]
    )
    history = [
        row["debit_balance_usd"] - row["cash_free_credit_usd"]
        - row["margin_free_credit_usd"]
        for row in reversed(rows[1:])
    ]
    shared = {
        "participant": "retail_and_customer_margin",
        "channel": "margin_accounts",
        "as_of": latest["as_of"],
        "frequency": "monthly",
        "source_id": "finra_margin",
        "observed_or_proxy": "observed_aggregate",
        "risk_direction": "higher_is_more_leveraged",
        "limitations": [
            "月頻聚合資料，不代表即時 margin call。",
            "FINRA 提醒月份變動也可能受會員申報方法調整影響。",
        ],
    }
    observations = [{
        **shared,
        "metric_id": "finra.customer_net_debit_usd",
        "value": net_debit,
        "unit": "USD",
        "history": history,
        "components": {
            "debit_balance_usd": latest["debit_balance_usd"],
            "cash_free_credit_usd": latest["cash_free_credit_usd"],
            "margin_free_credit_usd": latest["margin_free_credit_usd"],
        },
    }]
    if market_cap_usd is not None:
        if market_cap_usd <= 0:
            raise ValueError("market_cap_usd 必須大於 0")
        observations.append({
            **shared,
            "metric_id": "finra.customer_net_debit_to_market_cap",
            "value": net_debit / market_cap_usd,
            "unit": "ratio",
            "numerator": net_debit,
            "denominator": market_cap_usd,
            "observed_or_proxy": "derived_from_observed_aggregate",
            "limitations": shared["limitations"] + [
                "市場市值是外部輸入，必須核對日期與股票宇宙。"
            ],
        })
    return observations


def fetch_raw(url: str = FINRA_URL, timeout: int = 15) -> str:
    request = urllib.request.Request(url, headers={
        "User-Agent": "options-intelligence-positioning/1.0 research"
    })
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_observations(
    market_cap_usd: float | None = None, url: str = FINRA_URL, timeout: int = 15,
) -> list[dict]:
    return to_observations(parse_margin_html(fetch_raw(url, timeout)), market_cap_usd)
