// macOS per-user installation. All stateful operations require an explicit action.
const fs: typeof import('node:fs') = require('node:fs');
const { join, dirname, resolve }: typeof import('node:path') = require('node:path');
const { homedir }: typeof import('node:os') = require('node:os');
const { execFileSync, spawnSync }: typeof import('node:child_process') = require('node:child_process');
const { DatabaseSync, backup }: typeof import('node:sqlite') = require('node:sqlite');
const label = 'io.github.Yamamoto789.monitor.research';
const stat = (path: string) => fs.lstatSync(path, {throwIfNoEntry:false});

function directory(path: string) {
  if (!stat(path)) fs.mkdirSync(path, {recursive:true, mode:0o700});
  if (!stat(path)?.isDirectory()) throw Error('Expected an ordinary directory');
}
function file(path: string): Buffer {
  if (!stat(path)?.isFile()) throw Error('Expected an ordinary file');
  const fd = fs.openSync(path, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try { return fs.readFileSync(fd); } finally { fs.closeSync(fd); }
}
function replace(path: string, data: Buffer, mode = 0o600) {
  if (stat(path) && file(path).equals(data) && (stat(path)!.mode & 0o777) === mode) return false;
  const stage = fs.mkdtempSync(join(dirname(path), '.install-'));
  try {
    const temp = join(stage, 'new');
    fs.writeFileSync(temp, data, {flag:'wx', mode});
    fs.renameSync(temp, path);
  } finally { fs.rmSync(stage, {recursive:true, force:true}); }
  return true;
}

function configuration(app: string, node: string, home: string) {
  return {
    Label:label, ProgramArguments:[join(app,'bin/monitor-collector'),'--root',app,'research','--scheduled'],
    EnvironmentVariables:{ PATH:dirname(node)+':/usr/bin:/bin:/usr/sbin:/sbin' },
    StartCalendarInterval:Array.from({length:12}, (_,i)=>({Minute:2+5*i})),
    RunAtLoad:true, ProcessType:'Background', Umask:0o077,
    StandardErrorPath:join(home,'Library/Logs',label+'.log'),
  };
}
function verifyOwner(root:string, app:string) {
  const marker = join(app,'source.txt');
  if (stat(marker) && file(marker).toString() === root) return;
  throw Error('Another checkout owns this collector');
}
function checkPlist(app:string, previous: {Label?:string,ProgramArguments?:unknown}) {
  const args = previous.ProgramArguments;
  const native = [join(app,'bin/monitor-collector'),'--root',app,'research','--scheduled'];
  const old = ['-B',join(app,'scripts/collect_research.py'),'--scheduled'];
  if (previous.Label !== label || !Array.isArray(args) ||
      (JSON.stringify(args) !== JSON.stringify(native) && JSON.stringify(args.slice(1)) !== JSON.stringify(old)))
    throw Error('A different installation owns this LaunchAgent');
}

async function seed(source:string, target:string) {
  if (!stat(source)?.isFile() || stat(target)) throw Error('Refusing to merge or replace existing archives');
  const stage=fs.mkdtempSync(join(dirname(target),'.seed-'));
  try {
    const temp=join(stage,'copy.sqlite3');
    const db=new DatabaseSync(source,{readOnly:true});
    try { await backup(db,temp); } finally { db.close(); }
    fs.chmodSync(temp,0o600);
    const copy=new DatabaseSync(temp,{readOnly:true});
    try {
      const rows=copy.prepare('PRAGMA quick_check').all();
      if(rows.length!==1 || rows[0].quick_check!=='ok') throw Error('Archive verification failed');
    } finally { copy.close(); }
    fs.linkSync(temp,target); // A concurrent installer cannot overwrite the first snapshot.
  } finally { fs.rmSync(stage,{recursive:true,force:true}); }
}

async function prepare(root:string,app:string) {
  directory(app);
  const marker=join(app,'source.txt');
  if (fs.readdirSync(app).length) verifyOwner(root,app);
  else fs.writeFileSync(marker,root,{flag:'wx',mode:0o600});
  const data=join(app,'runtime'), local=join(root,'runtime'), link=join(local,'research-agent');
  directory(data);
  directory(local);
  const linked=stat(link);
  if (linked && (!linked.isSymbolicLink() || fs.realpathSync(link)!==fs.realpathSync(data)))
    throw Error('Unexpected research archive location');
  const source=join(local,'research.sqlite3'), target=join(data,'research.sqlite3');
  if (!linked && stat(source) && stat(target)) throw Error('Two independent archives, refusing to merge');
  for (const part of ['config','scripts','docs','bin']) directory(join(app,part));
  const inputs=['scripts/price_chain.cjs','docs/options.js','docs/greeks.js'];
  const config=join(root,'config');
  if (!stat(config)?.isDirectory()) throw Error('Missing configuration');
  for(const name of fs.readdirSync(config,{recursive:true,encoding:'utf8'})) {
    if(name.endsWith('.json')) inputs.push(join('config',name));
  }
  const binaries = ['monitor-collector','macro-monitor'].map(name=>({
    name, content:file(join(root,'rust/monitor/target/release', name))
  }));
  for(const rel of inputs) {
    let dest=app;
    for(const part of dirname(rel).split('/')) { dest=join(dest,part); directory(dest); }
    replace(join(app,rel),file(join(root,rel)));
  }
  for(const {name,content} of binaries) replace(join(app,'bin',name),content,0o700);
  if(!linked) {
    if(stat(source)) await seed(source,target);
    fs.symlinkSync(data,link,'dir');
  }
}

async function manage(action:string) {
  if(!['install','status','uninstall'].includes(action)) throw Error('Use install, status or uninstall');
  if(process.platform!=='darwin' || !process.getuid) throw Error('LaunchAgent requires macOS');
  const home=homedir(), app=join(home,'Library/Application Support/Macro Monitor');
  const plist=join(home,'Library/LaunchAgents',label+'.plist'), root=resolve(__dirname,'..');
  const domain='gui/'+process.getuid(), service=domain+'/'+label;
  const launch='/bin/launchctl', plutil='/usr/bin/plutil';
  const state=spawnSync(launch,['print',service],{stdio:action==='status'?'inherit':'ignore'});
  if(state.error) throw state.error;
  if(action==='status') { process.exitCode=state.status??1; return; }
  let loaded=state.status===0;
  if(stat(plist)) {
    verifyOwner(root,app);
    checkPlist(app,JSON.parse(execFileSync(plutil,['-convert','json','-o','-','-'],{input:file(plist),encoding:'utf8'})));
  } else if (loaded) throw Error('Another service already uses this label');
  const stop=()=>execFileSync(launch,['bootout',service]);
  if(action==='uninstall') {
    if(loaded) stop();
    if(stat(plist)) fs.unlinkSync(plist);
    console.log('已停用自動收集，所有歷史資料均保留。');
    return;
  }
  const xml=execFileSync(plutil,['-convert','xml1','-o','-','-'],{
    input:JSON.stringify(configuration(app,process.execPath,home))
  });
  await prepare(root,app);
  directory(dirname(plist));
  if(replace(plist,xml) && loaded) { stop(); loaded=false; }
  if(!loaded) execFileSync(launch,['bootstrap',domain,plist]);
  console.log('已啟用',service);
}
module.exports={prepare,configuration,checkPlist};
if(require.main===module) manage(process.argv[2]).catch(e=>{console.error(e.message);process.exitCode=1;});
