"""Stable JSON, CSV and self-contained HTML report exports."""

from __future__ import annotations

import csv
import html
import io
import json
from pathlib import Path


def export_json(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)


def export_levels_csv(report: dict) -> str:
    buffer = io.StringIO(newline="")
    fields = [
        "instrument_id", "timestamp", "type", "label", "price", "strength", "expiration",
        "open_interest", "oi_scope", "gex_usd_per_pct", "dte_scope", "dte_scope_label",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for level in report.get("levels", []):
        scope = report.get("dte_scope") or {}
        writer.writerow({"instrument_id": report.get("instrument_id"), "timestamp": report.get("timestamp"),
                         "dte_scope": scope.get("mode", "all"),
                         "dte_scope_label": scope.get("label", "All active expiries"), **level})
    return buffer.getvalue()


def export_html(report: dict) -> str:
    symbol = html.escape(str(report.get("symbol", "Options")))
    summary = html.escape(str(report.get("summary", {}).get("description", "")))
    intraday = report.get("intraday_outlook", {})
    quality = report.get("data_quality", {})
    volatility = intraday.get("volatility", {})
    validation = intraday.get("model_validation", {})
    dte_scope = report.get("dte_scope") or {}
    scope_label = html.escape(str(dte_scope.get("label", "All active expiries")))
    blob = html.escape(export_json(report))
    def range_text(key: str) -> str:
        values = intraday.get(key)
        return "—" if not values else f"{values[0]:,.2f} – {values[1]:,.2f}"
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{symbol} options report</title><style>
body{{font:15px/1.55 system-ui;margin:0;background:#f5f6f8;color:#18202a}}main{{max-width:900px;margin:auto;padding:24px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}}.card{{background:white;border:1px solid #dfe3e8;border-radius:12px;padding:16px;margin:12px 0}}
.v{{font-size:22px;font-weight:700}}small{{color:#657080}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px}}@media(max-width:520px){{main{{padding:12px}}h1{{font-size:24px}}}}
</style></head><body><main><h1>{symbol} 期權日內展望</h1><p>{summary}</p><p><small>結構分析 DTE scope：{scope_label}；日內概率使用完整 active chain。</small></p><div class="grid">
<div class="card"><small>90% 區間</small><div class="v">{range_text('range_90')}</div></div>
<div class="card"><small>50% 區間</small><div class="v">{range_text('range_50')}</div></div>
<div class="card"><small>最可能收盤</small><div class="v">{intraday.get('most_likely_close', '—')}</div></div>
<div class="card"><small>IV / RV</small><div class="v">{volatility.get('implied_annualized', '—')} / {volatility.get('realized_annualized', '—')}</div></div>
<div class="card"><small>模型驗證</small><div class="v">{html.escape(str(validation.get('status', 'not_run')))}</div></div>
<div class="card"><small>資料品質</small><div class="v">{html.escape(str(quality.get('status', 'unknown')))}</div></div>
</div><details class="card"><summary>完整 JSON</summary><pre>{blob}</pre></details></main></body></html>"""


def write_export_bundle(report: dict, directory: Path) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{report.get('symbol', 'options')}-{str(report.get('timestamp', 'snapshot'))[:10]}"
    files = {
        "json": directory / f"{stem}.json",
        "csv": directory / f"{stem}-levels.csv",
        "html": directory / f"{stem}.html",
    }
    files["json"].write_text(export_json(report), encoding="utf-8")
    files["csv"].write_text(export_levels_csv(report), encoding="utf-8")
    files["html"].write_text(export_html(report), encoding="utf-8")
    return {key: str(value) for key, value in files.items()}
