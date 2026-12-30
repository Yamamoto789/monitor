"""Independently regenerate and check the synthetic pricing and CTA baseline."""

import sys,json,math
sys.path.insert(0,'src')
from data_sources.iv_inversion import bsm_price
def example(t,iv,f,k,side):
    d=math.exp(-0.045*t)
    price=lambda x:bsm_price(d*x,k,t,iv,0.045,side)
    h=0.05
    gamma=(price(f+h)-2*price(f)+price(f-h))/h**2
    return [price(f),f,k,t,d,1 if side=='call' else -1,iv,gamma]
rows=([example(t,iv,7400,k,s) for s in ('call','put') for t,iv,k in [(0.5,.25,7090),(1/365,.15,7400),(3,.20,8200),(.03,.32,7540)]])


import sys,json,math
from datetime import date,timedelta
from unittest.mock import patch
sys.path.insert(0,'src')
from mechanical import pages_factors
from mechanical.pages_factors import intraday_inputs,CONFIG,calculate_cta,WEIGHTS,midrank_ratio

# The frozen fixture and the browser both add left to right. Python 3.12+
# uses compensated float summation. Preserve the original order here only.
def sequential_sum(values):
    total = 0
    for value in values:
        total += value
    return total

day=date(2026,12,24)
prices=[100+math.sin(i/11)+i/25 for i in range(252)]
vix=[10+i/25 for i in range(252)]
sales=[max(0,i-80)/1000 for i in range(252)]
funding=[(day+timedelta(days=i-252)).isoformat() for i in range(254)]
with patch.object(pages_factors, "sum", sequential_sum, create=True):
    p=intraday_inputs(day,prices,vix,sales,5,funding,list(range(254)),30)
out=[]
for shock in range(-3,4):
    ratio=.99*(1+shock/100)
    cta=calculate_cta(prices+[prices[-1]*ratio],CONFIG["cta"])["sell_pressure_score"]
    sale=5*(1-ratio)
    etf=100*midrank_ratio(sale,sales) if sale>0 else 0
    vol=100*midrank_ratio(vix[-1]*.9,vix)
    forced=(vol+30+etf)/3
    base=sequential_sum(w*v for w,v in zip(WEIGHTS,[cta,etf,100,40,40,40,forced]))
    out.append([cta,etf,vol,base,base+.025*(100/3-forced)])
from pathlib import Path
expected=json.loads(Path(__file__).with_name("fixtures").joinpath("greeks-reference.json").read_text())
assert {"rows":rows,"intraday":p,"reference":out} == expected
