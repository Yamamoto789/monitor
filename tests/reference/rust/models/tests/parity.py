"""Compare a local monitor-models executable to the reference, all sources synthetic."""
import json
import math
import os
import subprocess
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BINARY = os.environ.get('MONITOR_MODELS_BIN', str(ROOT / 'rust/models/target/release/monitor-models'))
sys.path.insert(0, str(ROOT / 'src'))
from mechanical import pages_factors as pf, pages_pressure as pp, price, scoring, weight_study, forward_study, gamma_study
from momentum_rotation import build_rotation_engine
import mechanical_flow_monitor as flow
from mechanical import leverage, liquidity
from mechanical_flow_backtest import backtest_mechanical_scores, backtest_leadership_snapshots, point_in_time_value
from cross_strategy import build_cross_strategy_evidence, momentum_event_from_contract


def invoke(op, **input_data):
    run = subprocess.run([BINARY], input=json.dumps(dict(op=op, **input_data), allow_nan=False),
        text=True, capture_output=True, timeout=60)
    if run.returncode:
        raise ValueError(run.stderr.strip())
    return json.loads(run.stdout)


def check(actual, expected, path=""):
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        if isinstance(actual, (int, float)) and math.isclose(actual, expected, abs_tol=2e-10, rel_tol=2e-10):
            return
    elif isinstance(expected, dict) and isinstance(actual, dict):
        if expected.keys() != actual.keys():
            raise AssertionError((path, 'keys differ', expected.keys() ^ actual.keys()))
        for k,v in expected.items():
            check(actual[k], v, f'{path}.{k}')
        return
    elif isinstance(expected, (list,tuple)) and isinstance(actual, list):
        if len(actual) != len(expected):
            raise AssertionError((path, 'length', len(actual), len(expected)))
        for i,v in enumerate(expected):
            check(actual[i],v,f'{path}[{i}]')
        return
    elif actual == expected:
        return
    raise AssertionError((path, actual, expected))


def sessions(end, n):
    return [str(end - timedelta(days=i)) for i in reversed(range(n))]


def inputs(end, n):
    days = sessions(end, n)
    result = {}
    for label, keys in [('market',['SP500','VIXCLS']), ('sectors',pf.SECTORS), ('SOFR',['SOFR']), ('IORB',['IORB'])]:
        def value(i,j):
            if label in ('SOFR','IORB'):
                return 4 + (i % (7 if label=='SOFR' else 3))/100
            return 100 + i/50 + math.cos(i/(j+1.2)) + math.sin(i*0.52)
        result[label] = 'observation_date,' + ','.join(keys) + '\n' + ''.join(
            d + ',' + ','.join(str(value(i,j)) for j in range(len(keys))) + '\n'
            for i,d in enumerate(days))
    for k in pf.FUNDS:
        result[k] = 'Date,Ticker,Assets Under Management\n' + ''.join(
            f'{date.fromisoformat(d):%m/%d/%Y},{k},{123456789+i%13}\n' for i,d in enumerate(days))
    return result


def history(n=900):
    return [dict(day=str(date(2024,1,1)+timedelta(days=i)),close=5000+math.sin(i/12)*50+i,
        score=40+i%10,factors={key:40+20*math.sin(i/(j+2)) for j,key in enumerate(pf.KEYS)}) for i in range(n)]


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026,12,24,19,tzinfo=timezone.utc).astimezone(tz)


def make_bars(tickers):
    dates=sessions(date(2026,12,24),330)
    def series(k):
        for i,d in enumerate(dates):
            p=100+i/(50+k)+math.cos(i/(k+1.2))+math.sin(i*0.52)
            yield dict(date=d,close=p,high=p+0.75,low=p-0.5,volume=15000+i,source='fixture')
    return {ticker:list(series(k)) for k,ticker in enumerate(tickers)}


def fixture():
    d=['2020-02-28','2021-12-18','2026-10-12','2026-12-18']
    return dict(
        finra=dict(d=d,publicationDate=['2021-01-01','2026-11-23','2026-11-25','2026-11-25'],p10=[1,2,70,58]),
        cftc=dict(d=d,availableAt=[x+'T23:01:00-05:00' for x in d],leveragedGross=[0.01,0.5,0.6,0.3],
                leveragedGrossP5y=[0,70,68,64],leveragedGrossChange=[-0.7,-0.03,None,-0.1],
                leveragedLongChange=[-0.5,None,-0.1,-0.2],leveragedShortChange=[None,0.2,-0.02,0.12]),
        summary=dict(retail_leverage=dict(direction='RISING',as_of='2026-11-30',published_at='2026-12-22',
                                        percentile_10y=58,three_month_change_pct=-2.5),
                     cftc_leveraged_funds=dict(as_of='2026-12-18',published_at='2026-12-19T20:00:00Z')))


class Parity(unittest.TestCase):
    def test_momentum_api(self):
        from monitor_api import momentum as api
        mechanical=dict(momentum_rotation=dict(as_of='2026-12-24',rotation_summary=dict(regime='IMPROVING',breadth=0.65),
            securities=dict(XYZ=dict(lifecycle='Accelerating',sector='晶片',momentum_3m_z=0.2,acceleration=0.000002,
                agent_event=dict(event='PRICE_MOMENTUM_CONFIRMED'),market_relative_strength_3m=0.0),
                ABC=dict(lifecycle='Unwind')),semiconductor_rotation=[dict(name='memory')],sector_rotation=[]))
        options=dict(forward_options=dict(status='AVAILABLE',regime='POSITIONING_BUILDING',data_mode='DAILY',
                expansion={'20d':dict(oi=1.2,delta_equivalent_notional_usd=55,vega_oi_per_vol_point=6.7e-9)},
                diagnostics=dict(coverage=0.61,provider='mock',history_status='AVAILABLE'),
                price_options_matrix=dict(state='MIXED_WATCH',price_regime='Early')),
            momentum_cross_strategy=dict(agent_event=dict(underlying='XYZ',event='PRICE_MOMENTUM_CONFIRMED')),
            positioning=dict(oi_gex=dict(state='NEGATIVE')),premium_flow=dict(signed_delta_notional_usd=-100))
        with patch.object(api,'handle_mechanical_flow',return_value=mechanical), \
             patch.object(api,'options_section',return_value=options), \
             patch.object(api,'handle_options_v1',return_value=dict(options_intelligence=options)):
            for path,handler in [('momentum',api.handle_momentum_v1),('momentum/leadership',api.handle_momentum_leadership),
                    ('momentum/events',api.handle_momentum_events),('momentum/sectors',api.handle_momentum_sectors),
                    ('momentum/forward-options',None),('market-structure/evidence',api.handle_market_structure_evidence)]:
                for symbol in (['','XYZ','ABC'] if path=='momentum' else ['XYZ','ABC']):
                    result=invoke('momentum_view',path='/api/v1/'+path,symbol=symbol,mechanical=mechanical,options_intelligence=options)
                    query=dict(symbol=symbol) if symbol else {}
                    expected=handler(query,{}) if handler else api._momentum_forward_row(symbol,'mock',{})
                    check(result,expected)
                    if path=='momentum' and symbol:
                        check(invoke('momentum_event',contract=expected,previous=expected),momentum_event_from_contract(expected,expected))

    def test_snapshot(self):
        tickers=invoke('symbols')
        hist=make_bars(tickers)
        etf=dict(status='AVAILABLE',as_of='2026-12-22',published_at='2026-12-23T19:00:00+00:00',capital_flow_signal=15,
                 leverage_stock=dict(gross_exposure_percentile=63),capital_flow_coverage=0.7,
                 current_day_estimated_rebalance=dict(status='AVAILABLE',sell_pressure_percentile=60),
                 scenarios=[dict(scenario_pct=-2,historical_percentile=72)])
        for stale in [False,True]:
            if stale:
                hist={t:v[:-12] for t,v in hist.items() if t in ('SPY','SPX','SOXX','VIX','QQQ','SPHB','SPLV','IWM')}
                hist['SPY'].pop(120)
                hist['SPY'][-1]['volume']=0
                etf=dict(status='UNAVAILABLE')
            lev=fixture() if not stale else None
            prev=dict(cross_strategy_evidence=dict(state='WATCH'))
            with patch.object(flow,'_fetch_many',return_value=(hist,[])) as fetch, \
                 patch.object(flow,'_load_leveraged_etf',return_value=etf), \
                 patch.object(flow,'datetime',Clock), patch.object(leverage,'datetime',Clock):
                expected=flow.build_mechanical_flow_snapshot(lev,prev)
                self.assertEqual(fetch.call_args.args[0],tickers)
            req=dict(histories=hist,now=Clock.now(timezone.utc).isoformat(),leverage=lev,etf=etf,previous_snapshot=prev)
            result=invoke('snapshot',**req)
            check(result,expected)
            if stale:
                self.assertIsNone(result['current_mechanical_state']['score'])
                self.assertEqual(result['cross_strategy_evidence'],{})
                continue
            # Future bars cannot change the snapshot once an as-of price cutoff is supplied.
            for v in hist.values():
                v.append(dict(v[-1],date="2026-12-25",close=1))
            check(invoke('snapshot',as_of="2026-12-24",**req),expected)
            for v in hist.values():
                v.pop()
            prev['momentum_rotation']=dict(securities={k:dict(lifecycle='Early',as_of='2026-12-23')
                                                      for k in result['momentum_rotation']['securities']})
            changed=invoke('snapshot',**req)
            self.assertTrue(any('agent_event' in row for row in changed['momentum_rotation']['securities'].values()))

    def test_freshness(self):
        now=Clock.now(timezone.utc)
        for day in [None,'invalid','2026-12-24T19:30:00Z','2026-12-24','2026-12-21','2026-12-17','2026-11-22','2025-12-25']:
            policy=pf.CONFIG['freshness']['daily_prices']
            check(invoke('freshness',now=now.isoformat(),published_at=day,policy=policy),
                leverage.assess_freshness(day,policy,now=now))
        p=dict(momentum=dict(state='UNWIND'),breadth=dict(direction='NARROWING'),cta=dict(state='LONG'),
               previous=dict(state='WATCH'),dealer=dict(state='NEGATIVE'),incremental_flow=dict(signed_delta_notional_usd=5))
        check(invoke('cross_strategy',**p),build_cross_strategy_evidence(**p))

    def test_backtest(self):
        h=make_bars(['SPY','A'])
        b=h['SPY']
        model=[dict(date=v['date'],score=(i%5)*25) for i,v in enumerate(b)]
        model[1]['available_at']=model[1]['date']+'T23:59:59-04:00'
        check(invoke('backtest',model_rows=model,price_bars=b),backtest_mechanical_scores(model,b))
        rows=[dict(row,symbol='A',lifecycle='Early') for row in model]
        history={k:{r['date']:r for r in v} for k,v in h.items()}
        q=dict(snapshot_rows=rows,price_histories=history,benchmark_history=history['SPY'],horizon=10)
        check(invoke('leadership_backtest',**q),backtest_leadership_snapshots(**q))
        observed=[dict(available_at='2026-12-24',value=5),dict(publication_date='2026-12-23T20:00:00+02:00',value=10)]
        q=dict(observations=observed,model_date='2026-12-24T14:00:00+00:00',value_key='value')
        check(invoke('point_in_time',**q),point_in_time_value(**q))
        check(invoke('cta_series',bars=b),price.cta_series(b,pf.CONFIG['cta']))
        daily=liquidity.liquidity_series(b)
        check(invoke('liquidity',bars=b),dict(history=daily,current=liquidity.current_liquidity(daily,b[-1]['date'])))

    def test_public(self):
        cutoff=date(2026,12,24)
        data=inputs(cutoff, 503)
        history=[]
        intraday={}
        rows=pf.scores(data,cutoff,history=history,intraday=intraday)
        r=invoke("seven",inputs=data,cutoff=str(cutoff))
        self.assertEqual(r['rows'],rows)
        check(r['history'],history)
        check(r['intraday'],intraday)
        self.assertEqual(r['intraday']['session'],'2026-12-28')
        data['SPXU']=data['SPXU'].replace('12/23/2026','12/24/2026')
        with self.assertRaises(ValueError):
            invoke('seven',inputs=data,cutoff=str(cutoff))
        self.assertEqual(invoke('pressure',text=data['market'],cutoff=str(cutoff)),pp.pressure(data['market'],cutoff))

    def test_momentum(self):
        d=sessions(date(2026,12,28),420)
        series={name:{day:100+i/50+math.cos(i/(j+1.2)) for i,day in enumerate(d)}
                for j,name in enumerate(['SPY','SOXX','XLK','X','Y','Z'])}
        u=dict(name='test',effective_date=d[0],source='test',market_benchmark='SPY',
            semiconductor_classifications=[dict(ticker='X',category='A',effective_date=d[200],source='sample'),
                dict(ticker='Y',category='A',effective_date=d[250],source='sample'),
                dict(ticker='Z',category='B',effective_date=d[410],source='sample')],
            sectors=[dict(name='Technology',benchmark='XLK',tickers=['X','Z','MISSING'],end_date=d[400]),
                     dict(name='Technology',benchmark='XLK',tickers=['Y'],effective_date=d[400]),
                     dict(name='Semiconductors',benchmark='SOXX',tickers=[])])
        hist={k:{day:dict(close=p,volume=1000+i) for i,(day,p) in enumerate(col.items())} for k,col in series.items()}
        params=pf.CONFIG['momentum']
        check(invoke('momentum',series=series,universe=u),price.calculate_momentum(series,params,u))
        for as_of in [None,d[384],d[400],d[20]]:
            check(invoke('rotation',histories=hist,universe=u,as_of=as_of),build_rotation_engine(
                hist,u,params['lifecycle'],as_of=as_of))
        u['effective_date']=d[395]
        self.assertEqual(invoke('rotation',histories=hist,universe=u,as_of=d[384])['membership_scope'],'NO_EFFECTIVE_SAMPLE')

    def test_current(self):
        p=[row["close"] for row in history(320)]
        cta=price.calculate_cta(p,pf.CONFIG["cta"])
        check(invoke('cta',prices=p),cta)
        check(invoke('cta_scenarios',prices=p),price.cta_scenarios(p,pf.CONFIG['cta']))
        etf=dict(status='AVAILABLE',current_day_estimated_rebalance=dict(status='AVAILABLE',sell_pressure_percentile=60),
                 scenarios=[dict(scenario_pct=-2,historical_percentile=72)])
        layers=dict(leverage_stock=dict(score=33),forced_flow=dict(score=75))
        inputs=dict(cta=cta,etf=etf,liquidity=dict(score=23),leverage_layers=layers,momentum=None)
        for multiplier in [0,1]:
            layers['leverage_stock']['freshness']=dict(leveraged_etf=dict(effective_weight_multiplier=multiplier))
            state=scoring.build_current_mechanical_state(**inputs)
            check(invoke('current',**inputs),state)
            q=dict(prices=p,etf=etf,leverage_layers=layers,current_state=state)
            check(invoke('scenarios',**q),scoring.build_scenarios(params=pf.CONFIG['cta'],**q))
            snapshot=dict(weights=dict(composite=pf.CONFIG['composite_weights']),as_of='2026-12-23',current_mechanical_state=state)
            check(invoke('quote_baseline',snapshot=snapshot),scoring.quote_baseline(snapshot))
            snapshot["stale_fallback"]=True
            self.assertIsNone(invoke("quote_baseline",snapshot=snapshot))

    def test_research(self):
        h=history()
        check(invoke('study',history=h),forward_study.study(h))
        check(invoke('calibration',history=h),weight_study.calibration(h))
        records=[(row['day'],row['day']+'T15:01:00+00:00',row['score'],39+i%4) for i,row in enumerate(h[:180])]
        check(invoke('prospective',history=h,records=records),weight_study.prospective(h,records))
        records=[('2024-01-01','2024-01-19T15:00:00+00:00',30,40),('2024-01-01','2024-01-24T15:00:00+00:00',33,44)]
        check(invoke('prospective',history=h[:25],records=records),weight_study.prospective(h[:25],records))
        with self.assertRaises(ValueError):
            invoke('study',history=h[:10]+h[:10])
        altered=history()
        for r in altered:
            if r['day']>='2026-01-01':
                r['close']*=1.05
                r['factors']['cta']=99
        before=invoke('calibration',history=h)
        after=invoke('calibration',history=altered)
        self.assertEqual(before['folds'],after['folds'])
        self.assertEqual(before['rolling'],after['rolling'])

    def test_gamma(self):
        h=history(450)
        signals={r['day']:abs(50+20*math.sin(i/12)) for i,r in enumerate(h)}
        check(invoke('comparison',history=h,signals=signals),gamma_study.comparison(h,signals))
        net='date,price,gex\n'+''.join(f"{r['day']},{r['close']},{i%20-15}\n" for i,r in enumerate(h) if date.fromisoformat(r['day']).weekday()<5)
        check(invoke('net_study',history=h,text=net),gamma_study.net_study(net,h))
        split="date,available_at,call_gex,put_gex\n2026-12-23,2026-12-23T21:03:00Z,45,-55\n"
        check(invoke('split_csv',text=split),gamma_study.split_csv(split))
        metrics=dict(eligible=True,method='forward-v2',curves=[{},{},{},dict(shock=0,call=300,put=100)])
        rows=[('2026-12-24T'+t+':00+00:00','2026-12-24T20:00:00+00:00',json.dumps(metrics)) for t in ['16:59','17:30','18:01']]
        check(invoke('native_signals',records=rows),gamma_study.native_signals(rows))

if __name__=='__main__':
    unittest.main(verbosity=2)
