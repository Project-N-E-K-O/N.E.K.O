'use strict';
const {app,BrowserWindow,ipcMain,session,protocol}=require('electron');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=process.env.YUI_SANDBOX;
assert.equal(path.dirname(process.execPath).toLowerCase(),path.join(root,'dist').toLowerCase());
assert.equal(process.versions.electron,'41.10.7');
const profile=path.join(root,'profile');
app.setPath('userData',profile);
app.setPath('sessionData',profile);
app.setPath('crashDumps',profile);
app.setAppLogsPath(profile);
app.enableSandbox();
app.disableHardwareAcceleration();
protocol.registerSchemesAsPrivileged([{scheme:'nekotest',privileges:{standard:true,secure:true}}]);
const staticRoot=path.resolve(__dirname,'../../../static');
const source=name=>fs.readFileSync(path.join(staticRoot,name),'utf8');
const report={version:process.versions.electron,network:0,visible:0,ok:false};
let pet,pane;
const js=(win,code)=>win.webContents.executeJavaScript(code);
const load=async(win,file)=>{await js(win,source(file)+'\n;void 0')};
const key='live2dPresenceEnabled';
const snapshot=()=>js(pet,`({petPrefs:{available:true,loaded:true,ready:true,storeKeys:['${key}'],unavailableKeys:NekoSettingsStore.isAvailable('${key}')?[]:['${key}'],${key}:NekoSettingsStore.get('${key}')}})`);
let done=false;
function finish(err){
 if(done)return; done=true;
 if(err)report.failure=String(err.stack||err).slice(0,850);
 for(const w of [pet,pane])if(w&&!w.isDestroyed())w.destroy();
 report.windowsRemaining=BrowserWindow.getAllWindows().length;
 report.ok=!err&&!report.network&&!report.visible&&!report.windowsRemaining;
 fs.writeFileSync(path.join(root,'proof.json'),JSON.stringify(report));
 app.exit(report.ok?0:1);
}
setTimeout(()=>finish(Error('timeout')),22500);
process.once('uncaughtException',finish);
async function main(){
 const ses=session.fromPartition('yui-only',{cache:false});
 ses.setPermissionRequestHandler((wc,perm,cb)=>cb(false));
 ses.setPermissionCheckHandler(()=>false);
 ses.webRequest.onBeforeRequest((d,cb)=>{
   const local=d.url.startsWith('nekotest://smoke/');
   if(!local)report.network++;
   cb({cancel:!local});
 });
 ses.protocol.handle('nekotest',()=>new Response('<!doctype html><html lang="zh-CN"><body></body></html>',{
   headers:{'Content-Type':'text/html; charset=utf-8','Content-Security-Policy':"default-src 'none'; connect-src 'none'; style-src 'unsafe-inline'"}}));
 const create=()=>{
   const w=new BrowserWindow({show:false,skipTaskbar:true,focusable:false,webPreferences:{
     preload:path.join(__dirname,'preload.cjs'),session:ses,contextIsolation:true,sandbox:true,nodeIntegration:false,webSecurity:true}});
   w.webContents.setWindowOpenHandler(()=>({action:'deny'}));
   w.on('show',()=>{report.visible++;w.hide()});
   return w;
 };
 pet=create(); pane=create();
 await Promise.all([pet.loadURL('nekotest://smoke/'),pane.loadURL('nekotest://smoke/settings')]);
 const inspect=w=>js(w,`[smokeIsolation.sandbox,smokeIsolation.isolated,typeof require,typeof process,localStorage.length]`);
 report.renderers=await Promise.all([inspect(pet),inspect(pane)]);
 for(const r of report.renderers)assert.deepEqual(r,[true,true,'undefined','undefined',0]);
 assert.notEqual(pet.webContents.getOSProcessId(),pane.webContents.getOSProcessId());
 report.separateProcesses=true;
 await js(pet,`window.appState={};window.lanlan_config={model_type:'live2d',lanlan_name:'Smoke'};
   window.NekoFaceBridge={presenceReady:false};void 0`);
 for(const file of ['live2d/face/neko-presence.js','live2d/live2d-presence-motion.js','live2d/face/neko-everyday.js',
   'dist/app-shell/neko-pet-shell.iife.js'])await load(pet,file);
 await js(pet,`__NEKO_APP_SHELL__.initDomain('app-settings-store')`);
 assert.deepEqual((await snapshot()).petPrefs.unavailableKeys,[key]);
 await js(pet,'NekoFaceBridge.presenceReady=true');
 assert.deepEqual((await snapshot()).petPrefs.unavailableKeys,[]);
 report.readyGate=true;
 ipcMain.handle('prefs-read',e=>{assert.equal(e.sender,pane.webContents);return snapshot()});
 ipcMain.handle('prefs-write',async(e,k,v)=>{
   assert.equal(e.sender,pane.webContents);assert.equal(k,'petPreference');
   assert.equal(v.key,key);assert.equal(typeof v.value,'boolean');
   const r=await js(pet,`NekoSettingsStore.set('${key}',${v.value})`);
   pane.webContents.send('prefs-changed',await snapshot());return r.ok;
 });
 await load(pane,'dist/app-shell/neko-settings-window.iife.js');
 await js(pane,`(async()=>{window.appState={};
 __NEKO_APP_SHELL__.initDomain('app-settings-store');
 __NEKO_APP_SHELL__.initDomain('app-settings-shell-provider');
 window.provider=NekoSettingsShellProvider.create(nekoDesktopSettings);await provider.start();
 NekoSettingsStore.use(provider);})()`);
 report.toggles=[];
 for(const value of [false,true]){
   const a=await js(pane,`NekoSettingsStore.set('${key}',${value})`);
   const b=await js(pet,`[NekoSettingsStore.get('${key}'),localStorage.getItem('neko.live2d.presence.enabled')]`);
   const c=await js(pane,`NekoSettingsStore.get('${key}')`);
   report.toggles.push([a.ok,...b,c]);
   assert.deepEqual([a.ok,...b,c],[true,value,value?'1':'0',value]);
 }
 report.settings=true;
}
app.whenReady().then(main).then(()=>finish(),finish);
