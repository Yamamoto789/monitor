const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const {join,dirname}=require('node:path');
const {tmpdir}=require('node:os');
const {DatabaseSync}=require('node:sqlite');
const {prepare,configuration,checkPlist}=require('../scripts/research_agent.cts');
function setup(t) {
  const dir=fs.mkdtempSync(join(tmpdir(),'agent-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const root=join(dir,'test source'),app=join(dir,'test agent');
  for(const rel of ['scripts/price_chain.cjs','docs/options.js','docs/greeks.js','config/nested/settings.json',
      'rust/monitor/target/release/macro-monitor','rust/monitor/target/release/monitor-collector']) {
    const path=join(root,rel);
    fs.mkdirSync(dirname(path),{recursive:true});
    fs.writeFileSync(path,'{}');
  }
  fs.mkdirSync(join(root,'runtime'));
  return {root,app};
}
test('native schedule keeps the 12 slots, umask and owner boundary',t=>{
  const {app}=setup(t);
  const cfg=configuration(app,process.execPath,'/test');
  assert.deepEqual(cfg.ProgramArguments,[join(app,'bin/monitor-collector'),'--root',app,'research','--scheduled']);
  assert.deepEqual(cfg.StartCalendarInterval.map(x=>x.Minute),[2,7,12,17,22,27,32,37,42,47,52,57]);
  assert.equal(cfg.Umask,63);
  checkPlist(app,cfg);
  checkPlist(app,{...cfg,ProgramArguments:['/old','-B',join(app,'scripts/collect_research.py'),'--scheduled']});
  assert.throws(()=>checkPlist(app,{...cfg,ProgramArguments:['unrelated']}));
});
test('prepare copies a consistent SQLite snapshot and never reseeds on reinstall',async t=>{
  const {root,app}=setup(t);
  const db=new DatabaseSync(join(root,'runtime/research.sqlite3'));
  db.exec('PRAGMA journal_mode=WAL; CREATE TABLE observations (n); INSERT INTO observations VALUES (1)');
  await prepare(root,app);
  db.exec('INSERT INTO observations VALUES (2)');
  db.close();
  await prepare(root,app);
  const copy=new DatabaseSync(join(root,'runtime/research-agent/research.sqlite3'),{readOnly:true});
  assert.equal(copy.prepare('SELECT count(*) AS n FROM observations').get().n,1);
  copy.close();
  assert.equal(fs.statSync(join(app,'bin/monitor-collector')).mode&0o777,0o700);
  assert.equal(fs.readFileSync(join(app,'config/nested/settings.json'),'utf8'),'{}');
  await assert.rejects(prepare(root+'-other',app),/Another checkout/);
});
test('unrelated directories, conflicting databases and symlinked sources are refused',async t=>{
  const {root,app}=setup(t);
  fs.mkdirSync(app);
  fs.writeFileSync(join(app,'unrelated'),'keep');
  await assert.rejects(prepare(root,app),/Another checkout/);
  fs.writeFileSync(join(app,'source.txt'),root);
  fs.mkdirSync(join(app,'runtime'));
  for (const path of [root,app]) fs.writeFileSync(join(path,'runtime/research.sqlite3'),'keep');
  await assert.rejects(prepare(root,app),/independent/);
  fs.unlinkSync(join(root,'runtime/research.sqlite3'));
  fs.symlinkSync(join(app,'unrelated'),join(root,'config/link.json'));
  await assert.rejects(prepare(root,app),/ordinary file/);
  assert.equal(fs.readFileSync(join(app,'runtime/research.sqlite3'),'utf8'),'keep');
});
