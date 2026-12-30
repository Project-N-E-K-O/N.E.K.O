'use strict';
// Use only the previously cached official release verified against the official
// registry.npmjs.org/electron/-/electron-41.10.7.tgz package checksums.json.
const fs = require('node:fs'), path = require('node:path');
const {createHash}=require('node:crypto'), {execFileSync,spawnSync}=require('node:child_process');
const assert=require('node:assert/strict');
const sha256=x=>createHash('sha256').update(x).digest('hex');
const github='https://github.com/electron/electron/releases/download/v41.10.7';
const cache=path.join(process.env.LOCALAPPDATA,'electron','Cache',sha256(github),'electron-v41.10.7-win32-x64.zip');
assert.equal(sha256(fs.readFileSync(cache)),'43f2f823a263ee7d3ac71282e26c417c9e4417bbefdfa97ede3fde15daf5a46d');
const temp=fs.realpathSync(path.join(process.env.LOCALAPPDATA,'Temp'));
assert.equal(path.parse(temp).root.toLowerCase(),'c:\\');
const scratch=fs.mkdtempSync(path.join(temp,'yui-split-smoke-'));
const dist=path.join(scratch,'dist'), profile=path.join(scratch,'profile');
const env={};
for(const name of ['SystemRoot','WINDIR','ComSpec','OS','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS'])env[name]=process.env[name];
const system=path.join(env.SystemRoot,'System32');
Object.assign(env,{PATH:system, TEMP:scratch,TMP:scratch,APPDATA:scratch,LOCALAPPDATA:scratch,
  USERPROFILE:scratch, HOME:scratch,YUI_SANDBOX:scratch});
let canClean=true;
try{
  fs.mkdirSync(profile);fs.mkdirSync(dist);
  execFileSync(path.join(system,'tar.exe'),['-xf',cache,'-C',dist],{env,windowsHide:true,cwd:scratch});
  assert.equal(fs.readFileSync(path.join(dist,'version'),'utf8').trim(),'41.10.7');
  assert.deepEqual(fs.readdirSync(path.join(dist,'resources')),['default_app.asar']);
  const r=spawnSync(path.join(dist,'electron.exe'),['--user-data-dir='+profile,'--disable-background-networking',
    '--disable-component-update','--disable-sync','--no-first-run','--no-default-browser-check',
    '--host-resolver-rules=MAP * ~NOTFOUND','--no-proxy-server',path.join(__dirname,'main.cjs')],
    {env,cwd:scratch,windowsHide:true,timeout:45000,encoding:'utf8'});
  if(r.error){canClean=false;throw r.error}
  const proof=path.join(scratch,'proof.json');
  if(!fs.existsSync(proof))throw Error('no report, exit '+r.status+' '+(r.stderr||'').slice(-450));
  const result=JSON.parse(fs.readFileSync(proof,'utf8'));
  console.log(result);
  assert.equal(r.status,0); assert.equal(result.ok,true);
} finally {
  if(canClean && path.dirname(fs.realpathSync(scratch))===temp && /^yui-split-smoke-[a-z0-9]{6}$/i.test(path.basename(scratch))){
    fs.rmSync(scratch,{recursive:true,force:false,maxRetries:12,retryDelay:120});
    console.log('Isolated temporary profile and distribution removed');
  }
}
