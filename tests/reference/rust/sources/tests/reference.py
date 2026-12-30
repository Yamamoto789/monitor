"""Build public-source fixtures and expected API payloads without network access."""
import csv
import io
import json
from datetime import datetime, timezone, date, timedelta
from pathlib import Path
import sys
from unittest.mock import patch
import zipfile

project = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(project / "src"))
from data_sources import us_leverage as us, kimpremium as kr, finra_margin, cftc_tff

base = Path.cwd()
if base.parent != Path(__file__).resolve().parents[1] or any(base.iterdir()):
    raise RuntimeError("Run with cargo test from a temporary directory")
(base / "config").mkdir()
(base / "config/cftc_release_calendar.json").write_bytes(
    (project / "config/cftc_release_calendar.json").read_bytes())
def save(path, value):
    (base / path).write_text(json.dumps(value, allow_nan=False))

save("config/positioning_params.json", {"market_profiles": {
    "US_EQUITY": ["cftc_tff", "finra_margin"], "KR_EQUITY": ["kimpremium_public_api"],
    "FX": ["cftc_tff"], "JP_EQUITY": []}})
save("config/positioning_sources.json", {"schema_version": "test", "reviewed_at": "2020-01-01",
    "sources": {k: {"implementation_status": "implemented"} for k in [
        "cftc_tff", "finra_margin", "kimpremium_public_api"]}})
save("config/market_structure_inputs.json", {"enabled": False})

def archive(path, name, content, compression=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(path, "w", compression) as f:
        f.writestr("about", "synthetic")
        f.writestr(name, content)
        f.comment = b"fixture"
    return Path(path).read_bytes()

# More than ten years, repeated maxima, and an incomplete month.
rows = []
for i in reversed(range(144)):
    year, month = 2015 + i // 12, i % 12 + 1
    debt = 1600 if i in [128, 130] else 470 + (17*i % 700)
    rows.append(f'<row><c r="A{i}" t="inlineStr"><is><t>{year}-{month:02}</t></is></c>'
                f'<c r="B{i}"><v>{debt}</v></c><c r="C{i}"><v>{113 + i % 7}</v></c>'
                f'<c r="D{i}"><v>{31 + i % 3}</v></c></row>')
xml = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + ''.join(rows) + '</sheetData></worksheet>'
finra = us.parse_finra_history_xlsx(archive("finra.xlsx", "xl/worksheets/sheet1.xml", xml, zipfile.ZIP_STORED))
html = '<script>if (a < b) { document.write("<tr><td>Oct-20</td><td>1</td><td>1</td><td>1</td></tr>") }</script><table><tr><th>Month</th></tr><tr><td>May-20</td><td>&#36;1&#x2C;234</td><td>35</td><td>13.1</td></tr><tr><td><b>Jun-20</b></td><td>2,400</td><td>&nbsp;15</td><td>45</td></tr></table>'
Path("finra.html").write_text(html)
save("html.json", finra_margin.parse_margin_html(html))

buf = io.StringIO()
writer = csv.writer(buf)
writer.writerow(["Market_and_Exchange_Names","Report_Date_as_YYYY-MM-DD","Open_Interest_All",
    "Asset_Mgr_Positions_Long_All","Asset_Mgr_Positions_Short_All","Asset_Mgr_Positions_Spread_All",
    "Lev_Money_Positions_Long_All","Lev_Money_Positions_Short_All","Lev_Money_Positions_Spread_All"])
markets = ["S&P 500 CONSOLIDATED", "NASDAQ-100 CONSOLIDATED", "DJIA CONSOLIDATED"]
days = [(date(2020, 1, 7) + timedelta(days=7*i)).isoformat() for i in range(280)]
days.extend(["2025-10-01", "2025-11-10", "2026-12-14", "2026-12-16", "2026-12-23", "2026-12-30"])
for i,day in enumerate(days):
    for j,name in enumerate(markets):
        writer.writerow([name+" (other)", day, 50, 1, 1, 1, 1, 1, 1])
        writer.writerow([name,day,2000+j+i,200+i,110+j,5,455-i+j,138+i%11,35])
cftc = us.parse_cftc_multi_contract_history_zip(archive("annual.zip", "reports/TFF.TXT", '\ufeff'+buf.getvalue()))
save("hist.json", us.cftc_history_to_observations(cftc))
current=io.StringIO()
for i,name in enumerate(markets):
    row = [""] * 87
    row[0],row[2],row[3],row[7] = name, "2026-12-16", "123", str(1500+i)
    row[11:17] = [500, 450, 13, 100+i, 300, 50]
    csv.writer(current).writerow(row)
Path("current.txt").write_text(current.getvalue())
with patch.object(cftc_tff, "fetch_raw", return_value=current.getvalue()):
    save("current.json", cftc_tff.fetch_us_equity_aggregate_observations())

class Clock(datetime):
    @classmethod
    def now(cls,tz):
        return datetime(2026,12,16,14,3,22,123456,tzinfo=timezone.utc)

with patch.object(us, "datetime", Clock):
    for kind,margin,cot in [("both",finra,cftc),("finra",finra,[]),("cftc",[],cftc),("short",finra[:2],cftc[:1]),
                            ("invalid",[],[r for r in cftc if r["as_of"]=="2026-12-23"])]:
        save(kind+".json",us.to_dashboard_payload(margin,cot,"spy",finra_received=Clock.now(None)))

inputs = {"summary":{"freshness":{"updates":["3x"]},"leverage_thermometer":{"value":43.2}},
    "series":{"data":{"d":[20261211,20261214],"fin":[101,105],"r2":[22,28],"dep":[480,460]}},
    "etf.json":{"d":[20261211,20261214],"r2":[1],"flow":[3,4],"universe":[{"name":"old"}],
                "osHist":None,"progress_estimate":25,"nested":{"x":1}},
    "thermo":{"asof":"20261215","universe":[{"name":"new"}],"kpi":{"aum":220}},
    "health":{"asof":"20261212","stale_days":11,"generated":"2026-12-13"}}
save("kr.json",inputs)
save("observations.json",kr.to_observations(inputs["summary"],inputs["series"]))
for case,missing in [("good",[]),("degraded",["summary","thermo"]),("bad",["health"]),("offline",list(inputs))]:
    def fetch(url,timeout):
        name = url.split("?")[0].rsplit("/",1)[1]
        if name in missing:
            raise ValueError("offline")
        if case=="bad" and name=="series":
            return {"data":{"d":[1,2],"r2":[3]}}
        return inputs[name]
    with patch.object(kr,"datetime",Clock):
        save("kr-"+case+".json",kr.fetch_dashboard_payload(fetch_json=fetch))
