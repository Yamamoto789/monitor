"""Static documents that describe the leverage API to agents."""

from __future__ import annotations

from copy import deepcopy

from letf.methodology import methodology


def _get(summary: str, *parameters: dict) -> dict:
    operation: dict = {"summary": summary}
    if parameters:
        operation["parameters"] = list(parameters)
    return {"get": operation}


def _query(name: str, *, required: bool = False, **schema: str) -> dict:
    return {"name": name, "in": "query", **({"required": True} if required else {}),
            "schema": {"type": "string", **schema}}


# The only list of endpoints: the manifest and the OpenAPI document both use it.
API_PATHS = {
    "/api/v1/leverage/summary": _get("Compact leverage summary"),
    "/api/v1/leverage/single-stock-etf": _get(
        "Single-stock LETF table or underlying detail", _query("underlying")),
    "/api/v1/leverage/single-stock-etf/series": _get(
        "Point-in-time underlying series",
        _query("underlying", required=True), _query("since", format="date")),
    "/api/v1/leverage/health": _get("Coverage and freshness health"),
    "/api/v1/leverage/events": _get("Deduplicated state-transition events"),
    "/api/v1/leverage/state": _get("Explainable normalization state transition"),
    "/api/v1/leverage/normalization": _get("Four-dimension normalization evidence matrix"),
    "/api/v1/leverage/agent.json": _get("Agent manifest"),
    "/api/v1/leverage/agent.md": _get("Human-readable agent documentation"),
    "/api/v1/leverage/openapi.json": _get("This OpenAPI document"),
}

EVENT_DESCRIPTIONS = {
    "LEVERAGE_CROWDING_BUILDING": "Leverage stock became historically crowded.",
    "MECHANICAL_DELEVERAGING_STARTED": "Capital flow and mechanical pressure entered deleveraging together.",
    "DELEVERAGING_ACCELERATING": "PIT progress velocity and redemption evidence accelerated.",
    "CROSS_STRATEGY_UNWIND_CONFIRMED": "Multiple independent strategy proxies confirmed transmission.",
    "FLOW_CESSATION_DETECTED": "Previously elevated redemptions returned to a persistent historical-normal range.",
    "DELEVERAGING_NORMALIZATION_CONFIRMED": "Stock, flow and mechanical evidence jointly normalized.",
    "RELEVERAGING_DETECTED": "Net inflow returned while leverage stock rose.",
    "DATA_COVERAGE_DEGRADED": "Observed product coverage declined; economic stress is not reduced.",
    "DATA_RECOVERED": "Previously missing product coverage recovered.",
}


def agent_manifest() -> dict:
    return {
        "schema_version": "leverage-agent/1.0",
        "name": "US Leveraged ETF Stock, Deleveraging and Mechanical Flow Monitor",
        "language_default": "zh-Hant",
        "endpoints": list(API_PATHS),
        "methodology": methodology(),
        "polling": {"recommended_cadence": "15 minutes after scheduled collection windows",
                    "no_notification": "No event is emitted when state_hash is unchanged.",
                    "deduplication": "Deduplicate by event_id/state_hash."},
        "events": dict(EVENT_DESCRIPTIONS),
        "confidence_semantics": "Coverage x freshness x source quality; it is not an economic stress score.",
        "coverage_semantics": "Known active products observed at the PIT timestamp; partial coverage lowers confidence only.",
        "missing_data": "Missing is UNAVAILABLE, never neutral or zero.",
    }


def agent_markdown() -> str:
    return """# 美國槓桿監控 Agent API

本 API 將槓桿存量、投資者申贖、去槓桿週期、機械性再平衡、剩餘超額槓桿與流動性承接分開輸出。

- `GET /api/v1/leverage/summary`：適合輪詢的精簡摘要
- `GET /api/v1/leverage/single-stock-etf?underlying=NVDA`：單一標的詳情
- `GET /api/v1/leverage/single-stock-etf/series?underlying=NVDA&since=YYYY-MM-DD`：PIT 序列
- `GET /api/v1/leverage/health`：覆蓋率、時效與 survivorship-bias 狀態
- `GET /api/v1/leverage/events?underlying=NVDA`：只在狀態改變或覆蓋跨越時產生、以 state_hash 去重的事件
- `GET /api/v1/leverage/state?underlying=NVDA`：目前狀態、前一狀態、驅動與反證
- `GET /api/v1/leverage/normalization?underlying=NVDA`：四維正常化證據矩陣

建議在排程收集完成後每 15 分鐘輪詢；相同 `state_hash` 不通知。覆蓋率只降低信心，不降低經濟壓力。缺失資料一律為 `UNAVAILABLE`，不當成中性或零。

重要：ETF 贖回不等於券商強制平倉；每日再平衡不等於投資者贖回；AUM 下跌不證明資金撤出。
"""


def openapi_document() -> dict:
    return {"openapi": "3.1.0", "info": {"title": "Leverage Monitor API", "version": "1.0.0"},
            "paths": deepcopy(API_PATHS)}
