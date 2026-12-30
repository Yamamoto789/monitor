"""Offline recursive parity oracle. Run after cargo build --offline."""
import copy
import datetime as dt
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from unittest.mock import patch

crate = Path(__file__).resolve().parents[1]
root = crate.parents[1]
exe = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else crate/"target/debug/monitor-macro"
sys.path.insert(0,str(root/"src"))
sys.dont_write_bytecode = True
def forbidden(*args,**kwargs):
    raise AssertionError("Network access is forbidden in parity tests")
socket.create_connection = forbidden
socket.socket.connect = forbidden
from macro.composite import build_macro_snapshot, cross_regime
from macro.history import input_snapshot_hash
from monitor_api.macro import handle_macro_liquidity
from macro.yen_carry import calculate_yen_carry

def evaluate(obj,base=root):
    env = dict(os.environ)
    env.pop("MACRO_SCORE_HISTORY_PATH",None)
    result=subprocess.run([exe,base],input=json.dumps(obj),capture_output=True,text=True,env=env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)

def compare(a,b,path=""):
    if isinstance(a,dict):
        assert isinstance(b,dict) and a.keys()==b.keys(), (path,a.keys()^b.keys())
        for k in a:
            compare(a[k],b[k],path+"/"+k)
    elif isinstance(a,list):
        assert isinstance(b,list) and len(a)==len(b),(path,len(a),len(b))
        for i,(x,y) in enumerate(zip(a,b)):
            compare(x,y,path+"/"+str(i))
    elif type(a) in (float,int):
        assert type(b) in (float,int) and math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-10),(path,a,b)
    else:
        assert type(a)==type(b) and a==b,(path,a,b)

def check(name,**params):
    inp=copy.deepcopy(params)
    portfolio=params.pop("portfolio",None)
    expected=build_macro_snapshot(fetch_public=False,**params)
    if portfolio is not None:
        expected["components"]["yen_carry"]=calculate_yen_carry(params["series"],params["as_of"],portfolio)
    actual=evaluate(inp)
    for x in (expected,actual):
        dt.datetime.fromisoformat(x.pop("generated_at"))
    compare(expected,actual,name)
    print(name,"OK",actual["status"],actual["score"])

today=dt.date(2026,12,30)
stamp="2026-12-30T16:00:00-05:00"
def row(name,day,value,**extra):
    t=day.isoformat()+"T13:00:00+00:00"
    return dict(series_id=name,observation_date=day.isoformat(),published_at=t,available_at=t,
                value=value,status="AVAILABLE",frequency="daily",units="test",quality="official_public",
                source="Synthetic",source_url=None,metadata={"fresh_days":3,"publication_quality":"USER_SUPPLIED","publication_policy":"test"},**extra)
def observations(name,length=95,seed=0):
    return [row(name,today-dt.timedelta(days=length-i-1),10+seed+(i*7%23)/8+i*i/14999) for i in range(length)]
ids="SOFR EFFR IORB TGCRRATE WRESBAL TLAACBW027SBOG WALCL WDTGAL RRPONTSYD DGS10 DFII10 T10YIE DGS2 DGS5 DGS30 DTWEXBGS DCOILWTICO DEXJPUS".split()
series={name:observations(name,seed=i) for i,name in enumerate(ids)}
japan={k.lower():observations(k,seed=i) for i,k in enumerate("BOJ_POLICY TONAR JP2Y JP5Y JP10Y JP30Y".split())}
contracts=[{**row("VX",today,x),"symbol":f"VX{i}","settlement":x,"expiration":f"2027-0{i}-17","age_days":0,"stale":False}
           for i,x in enumerate((21,19,18,15),1)]
vol={"vix":observations("VIX",seed=5),"vix3m":observations("VIX3M"),"vx_contracts":contracts}
history=[{"date":"2026-12-22","score":4},{"date":"2026-12-23","score":85}]
full=dict(as_of=stamp,series=series,volatility=vol,japan=japan,srf_rows=observations("SRF"),macro_history=history,yen_history=history,previous_score=42)
check("disabled",as_of="2026-12-30")
check("complete",**full)
check("partial",as_of=stamp,series=series,japan={},volatility={"vix":vol["vix"],"vix3m":vol["vix3m"]},srf_rows=[])
check("short",as_of=stamp,series={k:r[-4:] for k,r in series.items()},japan={"jp2y":japan["jp2y"][-1]})
check("no-overlap",as_of=stamp,series={k:series[k][:4] for k in ["WRESBAL","WALCL","RRPONTSYD"]})
check("portfolio",as_of=stamp,series=series,japan={},portfolio={"currency":"USD","dv01":200,"hedge_ratio":0.3,"market_value":1e6,"leverage":2,"nav":500000})
check("flat",as_of=stamp,japan={},series={k:[dict(x,value=5) for x in r] for k,r in series.items()})
check("stale",**dict(full,as_of="2027-01-20"))
modified=copy.deepcopy(full)
modified["series"]["RRPONTSYD"].pop()
modified["series"]["DGS10"][-1]["available_at"]="2026-12-30T21:00:00.000001Z"
modified["series"]["DFII10"][-1]["provider_status"]="LAST_KNOWN_GOOD"
modified["series"]["SOFR"][-1]["quality"]="licensed"
modified["series"]["DTWEXBGS"][-1]["metadata"]={}
modified["series"]["WRESBAL"].reverse()
modified["series"]["DEXJPUS"][-1]["available_at"]="2026-12-30T20:59:59Z"
modified["srf_rows"][-1]["value"]=0
modified["volatility"]["vx_contracts"][0]["symbol"]="VXW1"
modified["volatility"]["vx_contracts"].append(dict(contracts[1],settlement=1,published_at="2026-12-30T21:30:00Z"))
check("pit-fallback",**modified)
check("history-gap",**dict(full,macro_history=history[1:],yen_history=history[1:]))
for a,b in ((None,5),(50,50),(0,0),(50,12),(10,80),(100,None)):
    compare(cross_regime(a,b),evaluate(dict(operation="cross_regime",mechanical_score=a,macro_score=b)))
fixture={"components":{"j":{"score":42.0,"metrics":{"test":[1e-5,1e-7,1e20,0.5,None,"日圓"]}}}}
assert input_snapshot_hash(fixture)==evaluate(dict(fixture,operation="hash"))
with tempfile.TemporaryDirectory() as tmp:
    path=Path(tmp)/"runtime"/"macro_score_history.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"macro_score_history":history+history,"yen_carry_score_history":[]}))
    api=evaluate({"operation":"api","query":{"fetch":"NO","mechanical_score":"8.5"}},tmp)
    assert api["score_history"]["macro_observations"]==2
    assert not api["score_history"]["captured"]
    assert api["cross_regime"]==cross_regime(8.5,None)
    class FixedClock(dt.datetime):
        @classmethod
        def now(cls,tz=None):
            return dt.datetime.fromisoformat(api["as_of"])
    with patch.dict(os.environ,{"MACRO_SCORE_HISTORY_PATH":str(path)}), patch("macro.composite.datetime",FixedClock):
        expected=handle_macro_liquidity({"fetch":"NO","mechanical_score":"8.5"},{})
    compare(expected,api,"api")
    assert evaluate({"operation":"api","query":{}},tmp) is None
print("Cross-regime, SHA-256 and API OK")

# Compare orchestrated results through the real Python circuit/merge code.
# No fetch implementation is ever invoked.
import macro.providers as providers

def check_bundle(name,attempts):
    def replacement(payload):
        def fetch(*args,**kwargs):
            if isinstance(payload,str):
                raise ValueError(payload)
            return copy.deepcopy(payload)
        return fetch
    with ExitStack() as ctx:
        ctx.enter_context(patch.object(providers,"_PROVIDER_STATE",{}))
        for k,fn in {"fred":"_load_public_series","cboe_indices":"fetch_cboe_indices","cboe_vx":"fetch_cboe_vx",
                     "nyfed_srf":"fetch_srf_operations","japan_mof":"fetch_mof_jgb","japan_boj":"fetch_boj_rates"}.items():
            ctx.enter_context(patch.object(providers,fn,replacement(attempts[k])))
        expected=build_macro_snapshot(as_of=stamp,fetch_public=True)
    actual=evaluate(dict(operation="provider_snapshot",providers=attempts,as_of=stamp))
    def strip_clocks(obj):
        if isinstance(obj,dict):
            for k,v in obj.items():
                if k in {"last_success","last_failure","fetched_at","generated_at"} and v:
                    dt.datetime.fromisoformat(v)
                    obj[k]="timestamp"
                else:
                    strip_clocks(v)
        elif isinstance(obj,list):
            for x in obj:
                strip_clocks(x)
    expected=json.loads(json.dumps(expected))
    strip_clocks(expected)
    strip_clocks(actual)
    compare(expected,actual,name)
    print(name,"OK",actual["status"],actual["score"])

sources=dict(fred=[series,[]],cboe_indices=dict(status="AVAILABLE",vix=vol["vix"],vix3m=vol["vix3m"]),
             cboe_vx=dict(status="AVAILABLE",vx_contracts=contracts),nyfed_srf=full["srf_rows"],
             japan_mof=dict(status="AVAILABLE",**{k:v for k,v in japan.items() if k.startswith("jp")}),
             japan_boj=dict(status="AVAILABLE",tonar=japan["tonar"],boj_policy=japan["boj_policy"]))
check_bundle("providers-available",sources)
check_bundle("providers-degraded",dict(sources,japan_boj="deadline",cboe_vx="no curve",nyfed_srf=[]))
check_bundle("providers-down",{k:"offline" for k in sources})

# Windows longer than both the 10Y daily and weekly cutoffs.
long_series={k:observations(k,2530 if k in ("DTWEXBGS","SOFR","IORB","DGS10","DEXJPUS") else 531,i)
    for i,k in enumerate(("WRESBAL","TLAACBW027SBOG","WALCL","WDTGAL","RRPONTSYD","DTWEXBGS","SOFR","IORB","DGS10","DEXJPUS"))}
check("long-window",as_of=stamp,series=long_series,japan={})
for length in (1,6,20,21,25,39,40):
    limited={k:v[-length:] for k,v in series.items()}
    check("boundary-"+str(length),as_of=stamp,series=limited,japan={k:v[-length:] for k,v in japan.items()})
