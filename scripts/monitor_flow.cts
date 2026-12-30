// Deribit option prints are denominated in contracts and IV is quoted in percent.
type Row = Record<string, unknown>;
type TradesResponse = { result: { trades: Row[] } };
type FlowConfig = { deep_otm_moneyness: number; top_contracts: number };
const months = ['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
const round = (value:number, places=2) => Number(value.toFixed(places));
const format = (value:number) => value.toLocaleString('en-US',{minimumFractionDigits:1, maximumFractionDigits:1});
function zone(call:boolean, strike:number, spot:number, deep:number) {
  if (!(spot>0)) return 'UNKNOWN';
  const ratio=strike/spot;
  if (ratio>=0.98 && ratio<=1.02) return 'ATM';
  const distance=call ? ratio-1 : 1-ratio;
  if (distance<0) return 'ITM';
  return distance>=deep ? 'DEEP_OTM' : 'OTM';
}
function aggregate(payload:TradesResponse, config:FlowConfig) {
  if (!Array.isArray(payload?.result?.trades)) throw Error('Deribit trade response unavailable');
  const totals={buy_volume:0,sell_volume:0,block_volume:0,block_count:0,liquidation_count:0,sweep_volume:0,sweep_count:0};
  const side=()=>({net:0,buy:0,block:0});
  const left=side(), right=side();
  type Contract = { expiration:string; strike:number; type:string; net_taker_volume:number; buy_volume:number;
    sell_volume:number;block_volume:number;sweep_volume:number;trade_count:number;zone:string;ivWeight:number;ivVolume:number };
  const contracts=new Map<string,Contract>();
  let earliest=Infinity, latest=-Infinity, count=0;
  for(const trade of payload.result.trades) {
    const match=/^[A-Z0-9_]+-(\d{1,2})([A-Z]{3})(\d{2})-(\d+(?:d\d+)?)-([CP])$/.exec(String(trade.instrument_name));
    if(!match) continue;
    const month=months.indexOf(match[2])+1;
    if(!month) continue;
    const expiration='20'+match[3]+'-'+String(month).padStart(2,'0')+'-'+match[1].padStart(2,'0');
    const strike=Number(match[4].replace('d','.')), call=match[5]==='C', type=call?'call':'put';
    const buy=trade.direction==='buy', amount=Number(trade.amount||0), signed=buy?amount:-amount;
    if(!Number.isFinite(amount) || !(buy || trade.direction==='sell')) throw Error('Invalid Deribit trade');
    const moneyness=zone(call,strike,Number(trade.index_price),config.deep_otm_moneyness);
    const block=Object.hasOwn(trade,'block_trade_id');
    const key=[expiration,strike,type].join('/');
    const c=contracts.get(key)??{expiration,strike,type,net_taker_volume:0,buy_volume:0,sell_volume:0,
      block_volume:0,sweep_volume:0,trade_count:0,zone:moneyness,ivWeight:0,ivVolume:0};
    const column=buy?'buy_volume':'sell_volume';
    totals[column]+=amount;
    c[column]+=amount;
    c.trade_count++; count++;
    c.net_taker_volume+=signed;
    if(block){ totals.block_count++;totals.block_volume+=amount;c.block_volume+=amount; }
    if(trade.liquidation) totals.liquidation_count++;
    const iv=Number(trade.iv)/100;
    if(Number.isFinite(iv)&&iv){c.ivWeight+=iv*amount;c.ivVolume+=amount;}
    if(moneyness==='DEEP_OTM'){
      const tail=call?right:left;
      tail.net+=signed;
      if(buy) tail.buy+=amount;
      if(block) tail.block+=amount;
    }
    if(typeof trade.timestamp==='number' && trade.timestamp){
      earliest=Math.min(earliest,trade.timestamp); latest=Math.max(latest,trade.timestamp);
    }
    contracts.set(key,c);
  }
  if(!count) return {trade_count:0,description:'無成交記錄。'};
  const timestamp=(ms:number)=>new Date(ms).toISOString().replace(/\.\d{3}Z$/,'Z');
  const window=Number.isFinite(earliest)?{from:timestamp(earliest),to:timestamp(latest)}:null;
  const span=window?window.from+' ~ '+window.to:'時間不可用';
  const net=totals.buy_volume-totals.sell_volume;
  const notes=[`視窗內 ${count} 筆成交（${span}），taker 淨方向 ${net>=0?'買':'賣'}方主動 ${format(Math.abs(net))} 張（大宗 ${totals.block_count} 筆 / ${format(totals.block_volume)} 張）`];
  if(left.net>0) notes.push(`遠虛值 Put 淨主動買入 ${format(left.net)} 張${left.block?'，其中大宗 '+format(left.block)+' 張':''}——下跌保護的主動需求`);
  if(left.net<0) notes.push(`遠虛值 Put 淨主動賣出 ${format(-left.net)} 張——有人在賣出下跌保護收權利金`);
  if(right.net>0) notes.push(`遠虛值 Call 淨主動買入 ${format(right.net)} 張——上漲投機的主動需求`);
  if(totals.liquidation_count) notes.push(`含 ${totals.liquidation_count} 筆強平單`);
  const rows=Array.from(contracts.values(),({ivWeight,ivVolume,...row})=>({
    ...row,net_taker_volume:round(row.net_taker_volume),buy_volume:round(row.buy_volume),sell_volume:round(row.sell_volume),
    block_volume:round(row.block_volume),vwap_iv:ivVolume?round(ivWeight/ivVolume,4):null
  }));
  const rounded=(obj:Record<string,number>)=>Object.fromEntries(Object.entries(obj).map(([k,v])=>[k,round(v)]));
  return {trade_count:count,window,totals:rounded(totals),net_taker_volume:round(net),
    tail_flow:{left_tail_deep_otm_put:rounded(left),right_tail_deep_otm_call:rounded(right)},
    top_net_buys:rows.filter(c=>c.net_taker_volume>0).sort((a,b)=>b.net_taker_volume-a.net_taker_volume).slice(0,config.top_contracts),
    top_net_sells:rows.filter(c=>c.net_taker_volume<0).sort((a,b)=>a.net_taker_volume-b.net_taker_volume).slice(0,config.top_contracts),
    description:notes.join('；')+'。'};
}
async function flow(currency:string,count:number,config:FlowConfig,fetcher=fetch) {
  currency=currency.trim().toUpperCase();
  if(!['BTC','ETH'].includes(currency)) throw Error('Deribit flow supports BTC and ETH');
  if(!Number.isSafeInteger(count)||count<=0) throw Error('Invalid trade count');
  const url=new URL('https://www.deribit.com/api/v2/public/get_last_trades_by_currency');
  url.search=new URLSearchParams({currency,kind:'option',count:String(Math.min(1000,count)),sorting:'desc'}).toString();
  const res=await fetcher(url,{signal:AbortSignal.timeout(15000),redirect:'error',headers:{'User-Agent':'Mozilla/5.0'}});
  if(!res.ok) throw Error('Deribit trade request failed ('+res.status+')');
  return aggregate(await res.json() as TradesResponse,config);
}
module.exports={aggregate,flow};
export type FlowHelpers = {flow:typeof flow};
