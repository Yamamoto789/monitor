const fs:typeof import('node:fs')=require('node:fs');
const path:typeof import('node:path')=require('node:path');
type Report={symbol:string;timestamp:string;underlying_price:number;summary:Record<string,string>;signals:Array<{severity:string}>};
function jsonFile(file:string){return JSON.parse(fs.readFileSync(file,'utf8'));}
function csvRows(input:string):string[][] {
  const text=input.replace(/^\uFEFF/,'');
  const rows:string[][]=[];
  let row:string[]=[],value='',quoted=false,closed=false,touched=false;
  function column(){row.push(value);value='';closed=false;}
  function finish(){column();if(touched) rows.push(row);row=[];touched=false;}
  for(let i=0;i<text.length;i++){
    const ch=text[i];
    if(quoted){
      if(ch==='"' && text[i+1]==='"'){value+='"';i++;}
      else if(ch==='"'){quoted=false;closed=true;}
      else value+=ch;
      continue;
    }
    if(ch==='\r'||ch==='\n'){if(ch==='\r'&&text[i+1]==='\n')i++;finish();continue;}
    touched=true;
    if(ch===','){column();continue;}
    if(closed) throw Error('Invalid character after quoted CSV field');
    if(ch==='"'){if(value)throw Error('Invalid quote in CSV field');quoted=true;}
    else value+=ch;
  }
  if(quoted) throw Error('Unterminated quoted CSV field');
  if(touched) finish();
  return rows;
}
function csv(file:string){
  const [header=[],...records]=csvRows(fs.readFileSync(file,'utf8'));
  const required='symbol market underlying_price timestamp expiration strike type bid ask iv volume open_interest'.split(' ');
  const missing=required.filter(s=>!header.includes(s)).sort();
  if(missing.length) throw Error('CSV missing columns: '+missing.join(', '));
  if(!records.length) throw Error('CSV contains no option rows');
  const rows=records.map(cells=>Object.fromEntries(header.map((name,i)=>[name,cells[i]??''])));
  const first=rows[0];
  function number(text:string|undefined,integer=false){
    if(!text?.trim()) return null;
    const n=Number(text);
    if(!Number.isFinite(n)) throw Error('Invalid numeric CSV field');
    return integer?Math.trunc(n):n;
  }
  const options=rows.map(row=>{
    if(required.slice(0,4).some(key=>row[key]!==first[key])) throw Error('CSV rows must share symbol, market, underlying_price and timestamp');
    const type=row.type.trim().toLowerCase();
    if(type!=='call'&&type!=='put') throw Error('CSV type must be call or put');
    const dealer=number(row.dealer_sign,true);
    return {expiration:row.expiration.trim(),strike:number(row.strike),type,bid:number(row.bid),ask:number(row.ask),iv:number(row.iv),
      volume:number(row.volume,true),open_interest:number(row.open_interest,true),greeks:{delta:number(row.delta)},...(dealer===null?{}:{dealer_sign:dealer})};
  });
  return {symbol:first.symbol.trim().toUpperCase(),market:first.market.trim(),underlying_price:number(first.underlying_price),
    timestamp:first.timestamp.trim(),source:'local_csv',source_metadata:{provider:'local CSV',path:path.resolve(file)},options};
}
function safe(value:string) {
  if(!/^[a-z0-9._-]+$/i.test(value)||value==='.'||value==='..') throw Error('Invalid symbol or file name');
  return value;
}
function runDirectory(base:string,date=new Date()){
  fs.mkdirSync(base,{recursive:true});
  const pad=(n:number)=>String(n).padStart(2,'0');
  const stamp=date.getFullYear()+pad(date.getMonth()+1)+pad(date.getDate())+'_'+pad(date.getHours())+pad(date.getMinutes())+pad(date.getSeconds());
  for(let suffix=0;;suffix++){
    const dir=path.join(base,suffix?stamp+'_'+suffix:stamp);
    try{fs.mkdirSync(dir);return {stamp,dir};}
    catch(error){if((error as NodeJS.ErrnoException).code!=='EEXIST')throw error;}
  }
}
function atomic(file:string,text:string){
  const stage=fs.mkdtempSync(path.join(path.dirname(file),'.monitor-'));
  try{const tmp=path.join(stage,'new');fs.writeFileSync(tmp,text,{mode:0o600});fs.renameSync(tmp,file);}
  finally{fs.rmSync(stage,{recursive:true,force:true});}
}
function snapshot(root:string,report:Report){
  const name=safe(report.symbol)+'.json';
  const file=path.join(runDirectory(path.join(root,'snapshots')).dir,name);
  atomic(file,JSON.stringify(report,null,2));
  return file;
}
function tickers(root:string,arg:string):string[]{
  if(/^[a-z0-9_-]+$/i.test(arg)){
    const file=path.join(root,'config/watchlists',arg+'.json');
    if(fs.existsSync(file)){
      const list:unknown=jsonFile(file).tickers;
      if(!Array.isArray(list)||!list.every(v=>typeof v==='string'))throw Error('Invalid watchlist');
      return list;
    }
  }
  return arg.split(',').map(s=>s.trim().toUpperCase()).filter(Boolean);
}
function scan(root:string,list:string[],load:(symbol:string)=>Report){
  const {stamp,dir}=runDirectory(path.join(root,'snapshots'));
  const reports:Report[]=[],failed:Array<{symbol:string;error:string}>=[];
  for(const ticker of list){
    let report:Report;
    try{
      safe(ticker);
      if(ticker.toLowerCase()==='_scan_summary') throw Error('Reserved scan file name');
      report=load(ticker);
      if(!report || typeof report.symbol!=='string' || !Number.isFinite(report.underlying_price)||!Array.isArray(report.signals) ||
        ['market_expectation','tail_risk','skew_direction','volatility_regime'].some(k=>typeof report.summary?.[k]!=='string'))
        throw Error('Invalid scan report');
    }catch(err){failed.push({symbol:ticker,error:String(err)});continue;}
    atomic(path.join(dir,ticker+'.json'),JSON.stringify(report,null,2));reports.push(report);
  }
  const risk=(r:Report)=>['normal','elevated','high'].indexOf(r.summary.tail_risk);
  const severity=(r:Report)=>r.signals.reduce((n,s)=>Math.max(n,s.severity==='high'?2:s.severity==='medium'?1:0),0);
  reports.sort((a,b)=>risk(b)-risk(a)||severity(b)-severity(a)||b.signals.length-a.signals.length);
  const ranked=reports.map(r=>({symbol:r.symbol,underlying_price:r.underlying_price,market_expectation:r.summary.market_expectation,
    tail_risk:r.summary.tail_risk,skew_direction:r.summary.skew_direction,volatility_regime:r.summary.volatility_regime,num_signals:r.signals.length}));
  atomic(path.join(dir,'_scan_summary.json'),JSON.stringify({timestamp:stamp,ranked,failed},null,2));
  const line=(cols:string[])=>[cols[0].padEnd(8),cols[1].padStart(10),cols[2].padEnd(20),cols[3].padEnd(10),
    cols[4].padEnd(12),cols[5].padEnd(10),cols[6].padStart(7)].join(' ');
  const header=line(['Symbol','Price','Expectation','TailRisk','Skew','VolRegime','Signals']);
  const lines=[header,'-'.repeat(header.length),...ranked.map(r=>line([r.symbol,r.underlying_price.toFixed(2),
    r.market_expectation,r.tail_risk,r.skew_direction,r.volatility_regime,String(r.num_signals)]))];
  if(failed.length) lines.push('','無法取得資料：',...failed.map(f=>'  '+f.symbol+': '+f.error));
  return lines.join('\n')+'\n\n快照已存到: '+dir;
}
module.exports={atomic,csv,csvRows,jsonFile,safe,scan,snapshot,tickers};
export type FileHelpers = {atomic:typeof atomic;csv:typeof csv;jsonFile:typeof jsonFile;scan:typeof scan;snapshot:typeof snapshot;tickers:typeof tickers};
