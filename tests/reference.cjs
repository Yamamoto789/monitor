// Optional migration tests only. Recreate the former project layout away from any local data.
const fs = require('node:fs');
const {execFileSync} = require('node:child_process');
const {tmpdir} = require('node:os');
const {resolve,join,basename} = require('node:path');
const project = resolve(__dirname,'..');
const temp = fs.mkdtempSync(join(tmpdir(),'monitor-reference-'));
const target = join(project,'rust/monitor/target/reference');
const rust = join(temp,'rust');
const mode = process.argv[2];
const python = process.env.MONITOR_PYTHON || 'python3';
const env = {...process.env, CARGO_TARGET_DIR:target, CARGO_PROFILE_DEV_DEBUG:'0', CARGO_PROFILE_TEST_DEBUG:'0'};
for (const key of Object.keys(env)) {
  if (/^(MONITOR_|DXFEED_|THETADATA_|MARKETDATA_|IBKR_|FUTU_)/i.test(key)) delete env[key];
}
const run = (name,args) => execFileSync('cargo',args,{cwd:join(rust,name),stdio:'inherit',env});
const copy = (from,to) => fs.cpSync(from, to, {recursive:true,filter:file=>{
  const name=basename(file);
  return !name.startsWith('.') && !['reference','target','node_modules','__pycache__','runtime','snapshots','series.json','market.json'].includes(name)
    && !/\.(zip|log|pem|key|pyc)$/.test(name) && !fs.lstatSync(file).isSymbolicLink();
}});
try {
  for(const dir of ['config','examples','docs','viz','extension','assets','rust','scripts','tests'])
    copy(join(project,dir),join(temp,dir));
  for(const entry of fs.readdirSync(join(__dirname,'reference')))
    copy(join(__dirname,'reference',entry),join(temp,entry));
  if (mode === 'legacy') {
    execFileSync(python,['-B','-m','unittest','discover','-s','tests'],{cwd:temp,stdio:'inherit',env});
  } else if (mode === 'server') {
    execFileSync(python,['-B','tests/native_server.py',join(project,'rust/monitor/target/release/macro-monitor')],{cwd:temp,stdio:'inherit',env});
  } else if (mode === 'parity') {
    const compare = (name, script, ...args) => execFileSync(python, ['-B', script, ...args], {
      cwd: join(rust, name), stdio: 'inherit',
      env: { ...env, MONITOR_MODELS_BIN: join(target, 'release/monitor-models') },
    });
    execFileSync(python, ['-B', 'tests/greeks_reference.py'], {cwd:temp,stdio:'inherit',env});
    for (const name of ['analytics', 'exposure', 'collector', 'providers', 'sources', 'structure', 'records', 'monitor']) run(name, ['test', '--locked', '--', '--ignored', '--nocapture']);
    env.MONITOR_COMPARE_REFERENCE='1';
    run('records', ['test','--locked','review::tests']);
    run('leverage', ['build' , '--locked', '--example', 'offline']);
    compare('leverage', 'tests/differential.py');
    for (const name of ['macro', 'models']) run(name, ['build', '--release', '--locked']);
    compare('models', 'tests/parity.py');
    compare('macro', 'tests/parity.py', join(target, 'release/monitor-macro'));
  } else throw Error('Use parity, legacy or server');
} finally {
  fs.rmSync(temp,{recursive:true,force:true});
}
