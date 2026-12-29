const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),assert=require('node:assert/strict'),test=require('node:test');
const source=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/pngtuber-downloads.js'),'utf8');
function runInstallBlock(code, box) {
 box.CustomEvent ||= class { constructor(type, options={}) { this.type=type;this.detail=options.detail; } };
 box.window.dispatchEvent ||= () => {};
 return vm.runInNewContext(code, box);
}
function fixture({initialFailure=false,beforeReply=null,onInstalled=null,onUpdate=()=>{},initialData={}}={}){
 class Element{
  constructor(){this.style={};this.children=[];this.events={};this.textContent='';this.parentNode=null;}
  appendChild(e){e.parentNode=this;this.children.push(e);}
  replaceChildren(){for(const e of this.children)e.parentNode=null;this.children=[];}
  remove(){if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(e=>e!==this);this.parentNode=null;}
  addEventListener(type,fn){this.events[type]=fn;}
 }
 const panel=new Element(),document={getElementById:()=>panel,createElement:()=>new Element()};const root={};vm.runInNewContext(source,root);
 let data={id:'yui-chibi',name:'YUI',published:true,download_size:280745880,state:'idle',received:0,installed:false,...initialData};
 const calls=[],timers=[],delays=[],pendingTimers=new Map();let installed=0,fail=initialFailure,nextTimer=0;
 const controller=root.createPNGTuberDownloadPanel({document,request:async(url,options)=>{calls.push({url,options});if(beforeReply)await beforeReply();if(fail)throw Error('offline');return {success:true,models:[data]};},onInstalled:id=>{installed++;return onInstalled?.(id);},
 setTimer:(fn,delay)=>{const id=++nextTimer;pendingTimers.set(id,fn);timers.push(fn);delays.push(delay);return id;},clearTimer:id=>pendingTimers.delete(id),onUpdate});
 return {panel,controller,calls,timers,delays,pendingTimers,root,Element,document,setData:next=>data={...data,...next},setFail:value=>fail=value,getInstalled:()=>installed,
 async fireTimer(){const [id,fn]=pendingTimers.entries().next().value;pendingTimers.delete(id);fn();await flush();}};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));

test('optional review: installed idle resources reconcile after restart and expose list retry',async()=>{
 let succeeds=false;const f=fixture({onInstalled:()=>succeeds});await flush();
 f.setData({state:'idle',installed:true});await f.controller.refresh();
 const row=f.panel.children[0];assert.equal(f.getInstalled(),1);assert.match(row.children[1].textContent,/重试加载/);assert.equal(row.children[1].disabled,false);
 succeeds=true;await f.controller.performAction('yui-chibi');assert.equal(row.children[2].textContent,'');assert.equal(f.getInstalled(),2);
 await f.controller.refresh();assert.equal(f.getInstalled(),2);assert.ok(f.calls.every(call=>!call.options));
 f.controller.destroy();
});
test('optional review: an idle installed notification is deferred across model type switches',async()=>{
 let active=false;const f=fixture({onInstalled:()=>active?true:'deferred'});await flush();f.setData({state:'idle',installed:true});
 await f.controller.refresh();assert.equal(f.getInstalled(),1);assert.equal(f.panel.children[0].children[2].textContent,'');
 active=true;await f.controller.refresh();assert.equal(f.getInstalled(),2);await f.controller.refresh();assert.equal(f.getInstalled(),2);f.controller.destroy();
});

test('deferred install notification retries after switching back without a false load error',async()=>{
 let active=false;const f=fixture({onInstalled:()=>active?true:'deferred'});await flush();
 f.setData({state:'complete',installed:true});await f.controller.refresh();
 assert.equal(f.panel.children[0].children[2].textContent,'');assert.equal(f.getInstalled(),1);
 active=true;await f.controller.refresh();assert.equal(f.getInstalled(),2);
 await f.controller.refresh();assert.equal(f.getInstalled(),2);
});
test('install receiver acknowledges other model types as deferred rather than failed',async()=>{
 let listener,result;const box={window:{addEventListener:(name,fn)=>listener=fn},currentModelType:'live2d'};
 runInstallBlock(pageBlock("    window.addEventListener('pngtuber-optional-installed', async event => {",'    async function loadPNGTuberModels('),box);
 await listener({detail:{complete:value=>result=value}});assert.equal(result,'deferred');
});
test('a later confirmed model list clears a real previous load failure without redownloading',async()=>{
 const f=fixture({onInstalled:()=>false});await flush();f.setData({state:'complete',installed:true});await f.controller.refresh();
 const row=f.panel.children[0];assert.match(row.children[2].textContent,/列表加载失败/);
 f.controller.acknowledgeLoaded(['unrelated']);assert.match(row.children[2].textContent,/列表加载失败/);
 f.controller.acknowledgeLoaded(['yui-chibi']);assert.equal(row.children[2].textContent,'');assert.equal(row.children[1].disabled,true);
 await f.controller.refresh();assert.equal(f.getInstalled(),1);assert.ok(f.calls.every(call=>!call.options));
});

test('a fresh successful list acknowledges an installed idle resource without another reload',async()=>{
 const f=fixture({onInstalled:()=> 'deferred'});await flush();
 f.setData({state:'idle',installed:true});await f.controller.refresh();assert.equal(f.getInstalled(),1);
 f.controller.acknowledgeLoaded(['yui-chibi']);
 await f.controller.refresh();assert.equal(f.getInstalled(),1);
 f.setData({installed:false});await f.controller.refresh();
 f.setData({installed:true});await f.controller.refresh();assert.equal(f.getInstalled(),2,'a reinstall still needs reconciliation');
 f.controller.destroy();
});
test('dynamic resource action owns its aria translation during delayed page translation',()=>{
 const f=selectorFixture();const button=f.nodes['pngtuber-resource-action'];button.setAttribute('data-i18n-aria','live2d.pngtuberDownload.download');
 f.controller.setModels([{id:'yui',name:'YUI',installed:false,state:'downloading',download_size:100,total:100,received:40}]);
 f.select.value='optional:yui';f.controller.paintSelection();
 assert.equal(button.getAttribute('data-i18n-aria'),null);assert.equal(button.getAttribute('aria-label'),'下载中，点击取消下载');
});
test('cached ready options do not acknowledge a failed list until a fresh list succeeds',()=>{
 const ready=[];const f=selectorFixture(['ready'],ids=>ready.push(Array.from(ids)));
 f.controller.setModels([{id:'yui',name:'YUI',installed:true,installed_folder:'ready',download_size:100,state:'complete'}],{refreshFailed:new Set(['yui'])});
 f.controller.syncOptions();f.controller.paintSelection();assert.deepEqual(ready,[]);
 f.controller.syncOptions({acknowledgeLoaded:true});assert.deepEqual(ready,[['yui']]);
 f.controller.setModels([{id:'missing',name:'Missing',installed:true,installed_folder:'absent',download_size:100,state:'complete'}]);
 f.controller.syncOptions({acknowledgeLoaded:true});assert.deepEqual(ready.at(-1),[]);
});

test('ready real options acknowledge normal installs without waiting for a list failure',()=>{
 const ready=[];const f=selectorFixture(['ready'],ids=>ready.push(Array.from(ids)));
 f.controller.syncOptions({acknowledgeLoaded:true});ready.length=0;
 f.controller.setModels([{id:'yui',name:'YUI',installed:true,installed_folder:'ready',download_size:100,state:'idle'}]);
 assert.deepEqual(ready.at(-1),['yui']);
});

test('built-in source label survives optional association and changes with the locale',()=>{
 const f=selectorFixture(['yui-chibi']),option=f.select.options[0];option.dataset.builtinVariantName='YUI Chibi';
 for(const language of ['en','zh-CN']){
  f.root.t=localeTranslator(language);
  f.controller.setModels([{id:'yui-chibi',name:'YUI Chibi',installed:true,installed_folder:'yui-chibi',installed_location:'builtin',state:'idle'}]);
  const expected=f.root.t('live2d.pngtuberDownload.builtinVariant',{name:'YUI Chibi'});
  assert.equal(option.textContent,expected);assert.equal(option.dataset.optionalName,expected);
  assert.equal(f.nodes['live2d-model-select-text'].textContent,expected);
 }
});

test('opening with an already confirmed installed option does not reload its model list',async()=>{
 let panel;const selector=selectorFixture(['installed-yui'],ids=>panel?.controller.acknowledgeLoaded(ids));
 selector.controller.syncOptions({acknowledgeLoaded:true});
 panel=fixture({initialData:{installed:true,installed_folder:'installed-yui'},
  onUpdate:(rows,extra)=>selector.controller.setModels(rows,extra)});
 await flush();assert.equal(panel.getInstalled(),0);
 await panel.controller.refresh();assert.equal(panel.getInstalled(),0);panel.controller.destroy();
});

for(const language of ['zh-CN','zh-TW','en','ja','ko','ru','es','pt'])test(`same-name built-in PNGTuber has a localized source label (${language})`,async()=>{
 const f=concurrentSwitchFixture(),translate=localeTranslator(language);f.box.t=(key,fallback,params)=>translate(key,params);
 const models=[{name:'YUI Chibi',folder:'yui-chibi',location:'builtin',url:'/static/pngtuber/yui-chibi/model.json'},
  {name:'YUI Chibi',folder:'yui-chibi-v1',location:'user',url:'/user_pngtuber/yui-chibi-v1/model.json'},
  {name:'Other',folder:'other',location:'builtin',url:'/static/pngtuber/other/model.json'}];
 const loading=f.box.loadPNGTuberModels();f.requests[0].resolve({success:true,models});await loading;
 const [builtin,user,other]=f.select.options;
 assert.equal(builtin.textContent,translate('live2d.pngtuberDownload.builtinVariant',{name:'YUI Chibi'}));
 assert.notEqual(builtin.textContent,'YUI Chibi');assert.equal(user.textContent,'YUI Chibi');assert.equal(other.textContent,'Other');
 assert.equal(builtin['data-url'],models[0].url);assert.equal(user['data-url'],models[1].url);
 assert.equal(builtin.value,'yui-chibi');assert.equal(user.value,'yui-chibi-v1');
 const onlyBuiltin=f.box.loadPNGTuberModels();f.requests[1].resolve({success:true,models:[models[0]]});await onlyBuiltin;
 assert.equal(f.select.options[0].textContent,'YUI Chibi','an unambiguous built-in name stays unchanged');
});
test('save blocked notification uses the translation wrapper and exists in all supported locales',()=>{
 const block=pageBlock("        if (!restoreOnly && currentModelType === 'pngtuber' && !optionalPNGTuberSelectionReadyToSave())",'        savingInProgress = true;');
 let message;vm.runInNewContext('function save(){'+block+'};save()', {restoreOnly:false,currentModelType:'pngtuber',optionalPNGTuberSelectionReadyToSave:()=>false,t:key=>key==='live2d.pngtuberDownload.saveBlocked'?'localized save message':key,showStatus:value=>message=value});
 assert.equal(message,'localized save message');
 for(const language of ['zh-CN','zh-TW','en','ja','ko','ru','es','pt'])assert.ok(localeTranslator(language)('live2d.pngtuberDownload.saveBlocked'));
});
test('optional model is downloaded only on click and never selected automatically',async()=>{
 const f=fixture();await flush();assert.equal(f.calls.length,1);assert.equal(f.calls[0].url,'/api/model/pngtuber/optional');assert.equal(f.calls[0].options?.method || 'GET','GET');const row=f.panel.children[0],button=row.children[1];assert.equal(button.textContent,'下载模型');assert.match(row.children[0].textContent,/267.7 MiB/);
 await button.events.click();assert.equal(f.calls.at(-1).options.method,'POST');assert.match(f.calls.at(-1).url,/\/yui-chibi\/download$/);assert.equal(f.getInstalled(),0);
 f.setData({state:'complete',installed:true});await f.controller.refresh();assert.equal(f.getInstalled(),1);await f.controller.refresh();assert.equal(f.getInstalled(),1);
});
test('progress cancellation and atomic-install stage expose appropriate controls',async()=>{
 const f=fixture();await flush();f.setData({state:'downloading',received:40,total:100});await f.controller.refresh();let row=f.panel.children[0];assert.match(row.children[0].textContent,/40%/);assert.equal(row.children[1].disabled,false);
 await row.children[1].events.click();assert.match(f.calls.at(-1).url,/\/cancel$/);
 f.setData({state:'installing'});await f.controller.refresh();assert.equal(f.panel.children[0].children[1].disabled,true);
 f.setData({state:'failed',error:'checksum mismatch'});await f.controller.refresh();row=f.panel.children[0];assert.equal(row.children[1].textContent,'重试下载');assert.equal(row.children[2].textContent,'checksum mismatch');
});
test('unpublished entries cannot download and destroyed panels stop polling',async()=>{
 const f=fixture();await flush();f.setData({published:false});await f.controller.refresh();assert.equal(f.panel.children[0].children[1].disabled,true);
 f.controller.destroy();const count=f.calls.length;await f.controller.refresh();assert.equal(f.calls.length,count);
});

for(const changed of [false,true]) test(`completion list refresh preserves current selection and cannot override a newer choice (${changed})`,async()=>{
 const controllerSource=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/page-controller.js'),'utf8');
 const start=controllerSource.indexOf("    window.addEventListener('pngtuber-optional-installed', async event => {");
 const end=controllerSource.indexOf('    async function loadPNGTuberModels(',start);assert.ok(start>=0&&end>start);
 let listener,resolve;const pending=new Promise(r=>resolve=r);
 const box={window:{addEventListener:(name,fn)=>listener=fn},currentModelType:'pngtuber',userModelSelectionGeneration:0,modelDisplaySwitchGeneration:0,
 modelSelect:{value:'old',options:[{value:'old'},{value:'new'}]},updateLive2DModelDropdown(){},updateLive2DModelSelectButtonText(){}};
 box.loadPNGTuberModels=async({isStale,preserveSelection})=>{await pending;if(!isStale()&&!preserveSelection)box.modelSelect.value='default';return true;};
 runInstallBlock(controllerSource.slice(start,end),box);const result=listener();
 if(changed){box.userModelSelectionGeneration++;box.modelSelect.value='new';}
 resolve();await result;assert.equal(box.modelSelect.value,changed?'new':'old');
});

test('transient polling failure retains controls, retries with capped backoff, and recovers without reload',async()=>{
 const f=fixture();await flush();f.setData({state:'downloading',received:20,total:100});await f.controller.refresh();
 const row=f.panel.children[0],button=row.children[1];f.setFail(true);
 for(let i=0;i<6;i++)await f.fireTimer();
 assert.deepEqual(f.delays.slice(1),[500,1000,2000,4000,8000,8000]);
 assert.equal(f.panel.children[0],row);assert.equal(row.children[1],button);assert.equal(button.disabled,false);
 assert.match(f.panel.children.at(-1).textContent,/offline/);
 f.setFail(false);f.setData({received:60});await f.fireTimer();assert.match(row.children[0].textContent,/60%/);assert.equal(f.panel.children.at(-1).hidden,true);
 assert.equal(f.delays.at(-1),500);const stale=f.timers.at(-1);f.controller.destroy();const count=f.calls.length;stale();await flush();assert.equal(f.calls.length,count);assert.equal(f.pendingTimers.size,0);
});

test('initial status error retries and closed panels ignore manual refreshes',async()=>{
 const f=fixture({initialFailure:true});await flush();assert.equal(f.pendingTimers.size,1);
 f.setFail(false);await f.fireTimer();assert.equal(f.panel.children.find(row=>row.children.length===3).children[1].textContent,'下载模型');
 f.controller.destroy();const count=f.calls.length;await f.controller.refresh();assert.equal(f.calls.length,count);
});

test('status updates reuse the same button and deletion allows installation notifications again',async()=>{
 const f=fixture();await flush();const row=f.panel.children[0],button=row.children[1];
 f.setData({state:'downloading'});await f.controller.refresh();assert.equal(f.panel.children[0],row);assert.equal(row.children[1],button);
 await button.events.click();assert.match(f.calls.at(-1).url,/cancel$/,'stable button must use the latest action');
 f.setData({state:'complete',installed:true});await f.controller.refresh();assert.equal(f.getInstalled(),1);assert.equal(button.disabled,true);
 f.setData({state:'idle',installed:false});await f.controller.refresh();assert.equal(button.disabled,false);assert.equal(button.textContent,'下载模型');
 f.setData({state:'complete',installed:true});await f.controller.refresh();assert.equal(f.getInstalled(),2);
});

test('visible-panel and successful-deletion events refresh installed status',async()=>{
 const f=fixture();f.controller.destroy();const listeners={},select={value:'pngtuber',addEventListener:(name,fn)=>listeners['select:'+name]=fn};let installed=true,calls=0;
 f.document.getElementById=id=>id==='model-type-select'?select:f.panel;
 const root={pngtuberOptionalInstallReady:true,document:f.document,addEventListener:(name,fn)=>listeners[name]=fn,setTimeout:()=>1,clearTimeout:()=>{},
 requestOptionalPNGTuber:async()=>{calls++;return {models:[{id:'x',name:'X',download_size:100,published:true,state:'idle',installed}]};},dispatchEvent:event=>event.detail?.complete?.(true),CustomEvent:class{constructor(type,options){this.type=type;this.detail=options?.detail;}}};
 vm.runInNewContext(source,root);listeners.DOMContentLoaded();await flush();let button=f.panel.children[0].children[1];assert.equal(button.disabled,true);
 installed=false;listeners['pngtuber-optional-refresh']();await flush();assert.equal(button.disabled,false);
 installed=true;select.value='live2d';listeners['select:change']();select.value='pngtuber';listeners['select:change']();await flush();assert.equal(button.disabled,true);assert.equal(calls,3);
 const controllerSource=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/page-controller.js'),'utf8');
 assert.ok(controllerSource.includes("if (deletedPNGTuber) window.dispatchEvent(new CustomEvent('pngtuber-optional-refresh'))"));
 listeners.pagehide();
});

test('a status request failing after pagehide cannot revive polling or replace its panel',async()=>{
 let reject;const pending=new Promise((_,fail)=>reject=fail);const f=fixture({beforeReply:()=>pending});
 f.controller.destroy();const children=f.panel.children.slice();reject(Error('offline after close'));await flush();
 assert.deepEqual(f.panel.children,children);assert.equal(f.pendingTimers.size,0);assert.equal(f.calls.length,1);
});

for(const result of [
 {state:'complete',installed:true,expected:''},
 {state:'idle',installed:false,expected:'offline'},
 {state:'failed',installed:false,error:'real install failure',expected:'real install failure'},
 {state:'complete',installed:true,error:'real server error',expected:'real server error'}
])test(`a lost action response clears only when the requested installation is confirmed (${JSON.stringify(result)})`,async()=>{
 const f=fixture();await flush();const row=f.panel.children[0];f.setFail(true);await row.children[1].events.click();assert.equal(row.children[2].textContent,'offline');
 f.setFail(false);f.setData(result);await f.controller.refresh();assert.equal(row.children[2].textContent,result.expected);assert.equal(row.children[2].hidden,!result.expected);
});

for(const scenario of ['optional','suppressed','invalid','other-type','valid'])test(`optional selection records intent without previewing missing assets while ordinary guards remain (${scenario})`,async()=>{
 const src=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/page-controller.js'),'utf8');
 const start=src.indexOf("    modelSelect.addEventListener('change', async (e) => {");const end=src.indexOf('        // 检查语音模式状态',start);assert.ok(start>=0&&end>start);
 let handler,previews=0;const option={dataset:{modelType:scenario==='other-type'?'live2d':'pngtuber',optionalUnavailable:['optional','suppressed','other-type'].includes(scenario)?'true':'false'},getAttribute:()=>scenario==='valid'?'{"idle_image":"idle.png"}':'{}'};
 const target={0:option,selectedIndex:0,value:'choice'};
 const box={modelSelect:{addEventListener:(name,fn)=>handler=fn},currentModelType:'pngtuber',userModelSelectionGeneration:0,window:{},
 updateLive2DModelSelectButtonText:()=>{},isSuppressedModelManagerChangeEvent:()=>scenario==='suppressed',loadSelectedPNGTuberOption:async()=>{previews++;}};
 vm.runInNewContext(src.slice(start,end)+'    });',box);await handler({target});
 assert.equal(box.userModelSelectionGeneration,['optional','valid'].includes(scenario)?1:0);assert.equal(previews,scenario==='valid'?1:0);
});


const pageSource=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/page-controller.js'),'utf8');
function pageBlock(start,end){const a=pageSource.indexOf(start),b=pageSource.indexOf(end,a);assert.ok(a>=0&&b>a);return pageSource.slice(a,b);}
for(const scenario of ['old-loaded','old-runtime','loading','failed','ready','ordinary','missing','invalid'])test(`optional Save requires the selected model to be loaded (${scenario})`,()=>{
 const option={dataset:scenario==='ordinary'?{}:{optionalId:'yui',optionalUnavailable:scenario==='missing'?'true':'false'},getAttribute:()=>scenario==='invalid'?'bad':'{"idle_image":"yui.png"}'};
 const box={modelSelect:{options:[option],selectedIndex:0},pendingPNGTuberPreview:scenario==='loading'?{}:null,currentModelInfo:{pngtuber:{idle_image:scenario==='old-loaded'?'old.png':'yui.png'}},window:{pngtuberManager:{config:{idle_image:scenario==='old-runtime'?'old.png':'yui.png'}}}};
 if(scenario==='failed')box.currentModelInfo=null;
 vm.runInNewContext(pageBlock('    function optionalPNGTuberSelectionReadyToSave()', '    function mergePNGTuberConfigForSave('),box);
 assert.equal(box.optionalPNGTuberSelectionReadyToSave(),['ready','ordinary'].includes(scenario));
 const handler=pageBlock("    savePositionBtn.addEventListener('click', async () => {",'        savingInProgress = true;');assert.ok(handler.includes('!optionalPNGTuberSelectionReadyToSave()'));
});

for(const failure of [false,true])test(`late model list ${failure?'failure':'success'} cannot overwrite newer installed list`,async()=>{
 const requests=[],select={innerHTML:'',options:[],appendChild(o){this.options.push(o);}};let writes=0,status=0;
 const box={window:{},pngtuberModelListSequence:0,pngtuberModelListJob:null,currentModelType:'pngtuber',RequestHelper:{fetchJson:()=>new Promise((resolve,reject)=>requests.push({resolve,reject}))},modelSelect:select,live2dModelSelectBtn:{},document:{createElement:()=>({setAttribute(){}})},updateLive2DModelDropdown:()=>writes++,updateLive2DModelSelectButtonText:()=>writes++,showStatus:()=>status++,t:()=>'',console};
 vm.runInNewContext(pageBlock('    async function loadPNGTuberModels(', '    function clearPNGTuberPreviewControls('),box);
 const old=box.loadPNGTuberModels(),fresh=box.loadPNGTuberModels();
 requests[1].resolve({success:true,models:[{folder:'installed-yui',name:'YUI',pngtuber:{idle_image:'new.png'}}]});assert.equal(await fresh,true);const before=writes;
 if(failure)requests[0].reject(Error('old offline'));else requests[0].resolve({success:true,models:[{folder:'old'}]});
 assert.equal(await old,false);assert.equal(writes,before);assert.equal(status,0);assert.equal(select.options.length,1);assert.equal(select.options[0].value,'installed-yui');
});

test('superseded install list refresh cannot restore selection',async()=>{
 let listener;const box={window:{addEventListener:(name,fn)=>listener=fn},currentModelType:'pngtuber',userModelSelectionGeneration:0,modelDisplaySwitchGeneration:0,modelSelect:{value:'new-choice',selectedIndex:0,options:[{value:'stale',dataset:{optionalId:'yui'}}]},loadPNGTuberModels:async()=>false,waitForLatestPNGTuberModelList:async()=>false,updateLive2DModelDropdown:()=>assert.fail('stale completion updated dropdown'),updateLive2DModelSelectButtonText:()=>assert.fail('stale completion updated button')};
 runInstallBlock(pageBlock("    window.addEventListener('pngtuber-optional-installed', async event => {",'    async function loadPNGTuberModels('),box);await listener();assert.equal(box.modelSelect.value,'new-choice');
});

function selectorFixture(localFolders=[],onReady=()=>{}){
 class Element{
  constructor(){this.children=[];this.dataset={};this.attrs={};this.events={};this.classList={add(){},remove(){},toggle(){}};this.textContent='';this.value='';}
  setAttribute(k,v){this.attrs[k]=v;if(k.startsWith('data-'))this.dataset[k.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]=v;}
  getAttribute(k){return this.attrs[k]??null;} removeAttribute(k){delete this.attrs[k];}
  appendChild(e){this.children.push(e);e.parent=this;}remove(){this.parent.children=this.parent.children.filter(x=>x!==this);}addEventListener(k,f){this.events[k]=f;}querySelector(){return this.icon;}
 }
 const select=new Element();Object.defineProperty(select,'options',{get:()=>select.children});Object.defineProperty(select,'selectedIndex',{get:()=>select.children.findIndex(o=>o.value===select.value)});
 const nodes={};for(const id of ['model-select','model-type-select','pngtuber-resource-action','pngtuber-resource-status','pngtuber-model-picker','live2d-model-select-text','live2d-model-select-btn'])nodes[id]=id==='model-select'?select:new Element();
 nodes['model-type-select'].value='pngtuber';nodes['pngtuber-resource-action'].icon=new Element();
 function add(folder){const o=new Element();o.value=folder;o.textContent=folder;o.setAttribute('data-folder',folder);o.setAttribute('data-model-type','pngtuber');o.setAttribute('data-pngtuber',JSON.stringify({idle_image:folder+'.png'}));select.appendChild(o);return o;}
 for(const f of localFolders)add(f);select.value=localFolders[0]||'';
 const actions=[],deletions=[],root={};vm.runInNewContext(source,root);const controller=root.createPNGTuberResourceSelector({document:{getElementById:id=>nodes[id],createElement:()=>new Element()},performAction:id=>actions.push(id),onDelete:folder=>deletions.push(folder),notify:()=>{},onReady});
 return {root,controller:{...controller,setModels:(rows,extra={})=>controller.setModels(rows,{error:'',operationErrors:new Map(),pending:new Set(),...extra})},select,add,nodes,actions,deletions};
}
for(const location of ['user','builtin'])for(const state of ['idle','complete'])test(`installed resource action never offers deletion (${location}, ${state})`,async()=>{
 const f=selectorFixture(['installed-yui']),button=f.nodes['pngtuber-resource-action'];
 f.controller.setModels([{id:'yui-chibi',name:'YUI Chibi',installed:true,installed_folder:'installed-yui',installed_location:location,state}]);
 assert.equal(button.hidden,true);
 assert.equal(button.disabled,true);
 await button.events.click();
 assert.deepEqual(f.actions,[]);assert.deepEqual(f.deletions,[]);
});
for(const state of ['idle','downloading','failed','cancelled'])test(`resource action keeps download, cancel and retry (${state})`,async()=>{
 const f=selectorFixture(),button=f.nodes['pngtuber-resource-action'];
 f.controller.setModels([{id:'yui-chibi',name:'YUI Chibi',published:true,installed:false,state,total:100,received:40,download_size:100}]);
 f.select.value='optional:yui-chibi';f.controller.paintSelection();
 assert.equal(button.hidden,false);assert.equal(button.disabled,false);
 assert.doesNotMatch(button.getAttribute('aria-label'),/删除/);
 await button.events.click();assert.deepEqual(f.actions,['yui-chibi']);assert.deepEqual(f.deletions,[]);
});
test('installed resource with a failed list still exposes retry rather than disappearing',async()=>{
 const f=selectorFixture(),button=f.nodes['pngtuber-resource-action'];
 f.controller.setModels([{id:'yui-chibi',name:'YUI Chibi',published:true,installed:true,installed_folder:'installed-yui',state:'idle'}],{refreshFailed:new Set(['yui-chibi'])});
 f.select.value='optional:yui-chibi';f.controller.paintSelection();
 assert.equal(button.hidden,false);assert.equal(button.disabled,false);assert.equal(button.title,'重试加载');
 await button.events.click();assert.deepEqual(f.actions,['yui-chibi']);
});
test('optional model keeps its clean name separate from download progress',()=>{
 const f=selectorFixture(['installed-yui']),option=f.select.options[0];
 const model={id:'yui',name:'YUI (v1)',installed:true,installed_folder:'installed-yui',state:'downloading',received:100,total:100};
 f.controller.setModels([model]);
 assert.match(option.textContent,/下载中 100%/);
 assert.equal(option.dataset.optionalName,'YUI (v1)');
 f.controller.setModels([{...model,state:'complete'}]);
 assert.equal(option.textContent,'YUI (v1)');
 assert.equal(option.dataset.optionalName,'YUI (v1)');
 f.controller.setModels([]);
 assert.equal(option.dataset.optionalName,undefined);
});
for(const status of [{installed:false},{installed:true}])test(`usable same-folder local model stays independent (${JSON.stringify(status)})`,()=>{
 const f=selectorFixture(['yui-chibi']),local=f.select.options[0];
 f.controller.setModels([{id:'yui-chibi',folder:'yui-chibi',name:'YUI',installed_folder:'yui-chibi-version',download_size:100,state:'idle',...status}]);
 assert.equal(f.select.value,'yui-chibi');assert.equal(local.dataset.optionalUnavailable,undefined);assert.equal(local.dataset.optionalId,undefined);assert.equal(f.select.options.length,2);assert.equal(f.select.options[1].dataset.optionalUnavailable,'true');
 f.controller.setModels([{id:'yui-chibi',folder:'yui-chibi',name:'YUI',installed_folder:'yui-chibi-version',download_size:100,state:'idle',...status}]);assert.equal(f.select.options.length,2);
});
test('valid builtin fallback in the model list is ready rather than stuck verifying',()=>{
 const f=selectorFixture(['yui-chibi']);
 f.controller.setModels([{id:'yui-chibi',folder:'yui-chibi',name:'YUI',installed_folder:'yui-chibi',installed_location:'builtin',download_size:100,state:'idle',installed:true}]);
 const option=f.select.options[0],button=f.nodes['pngtuber-resource-action'];
 assert.equal(option.dataset.optionalReady,'true');assert.equal(option.dataset.optionalUnavailable,'false');
 assert.equal(button.dataset.mode,'installed');assert.equal(button.getAttribute('aria-busy'),'false');
 assert.doesNotMatch(f.nodes['live2d-model-select-text'].textContent,/校验中/);
 assert.equal(f.select.value,'yui-chibi');
});

test('completed install replaces only placeholder and preserves local package',()=>{
 const f=selectorFixture(['yui-chibi']);const model={id:'yui-chibi',folder:'yui-chibi',name:'YUI',installed_folder:'yui-chibi-version',download_size:100,state:'idle',installed:false};f.controller.setModels([model]);f.select.value='optional:yui-chibi';f.add('yui-chibi-version');f.controller.setModels([{...model,state:'complete',installed:true}]);
 assert.equal(f.select.value,'yui-chibi-version');assert.equal(f.select.options.length,2);assert.ok(f.select.options.some(o=>o.value==='yui-chibi'&&!o.dataset.optionalId));assert.equal(f.select.options.find(o=>o.value==='yui-chibi-version').dataset.optionalUnavailable,'false');
});


function concurrentSwitchFixture() {
 const requests=[],previews=[],events=[];let installed;
 const select={options:[{value:'live2d-old',dataset:{modelType:'live2d'}}],value:'live2d-old',get selectedIndex(){return this.options.findIndex(o=>o.value===this.value);},set innerHTML(value){this.options=[];this.value='';},appendChild(option){this.options.push(option);if(!this.value)this.value=option.value;}};
 const box={pngtuberModelListSequence:0,pngtuberModelListJob:null,currentModelType:'pngtuber',userModelSelectionGeneration:0,modelDisplaySwitchGeneration:0,stale:false,modelSelect:select,live2dModelSelectBtn:{},window:{addEventListener:(name,fn)=>installed=fn},RequestHelper:{fetchJson:()=>new Promise((resolve,reject)=>requests.push({resolve,reject}))},document:{createElement:()=>({dataset:{},getAttribute(key){return this[key]??null;},setAttribute(key,value){if(key==='data-model-type')this.dataset.modelType=value;this[key]=value;}})},updateLive2DModelDropdown:()=>events.push('dropdown'),updateLive2DModelSelectButtonText:()=>events.push('label'),showStatus:()=>events.push('error'),t:()=>'',console:{error(){}},selectAndPreviewFirstPNGTuberModelAfterModeSwitch:async preferred=>{previews.push({preferred,folder:select.options.find(o=>o.dataset.modelType==='pngtuber')?.value});}};
 runInstallBlock(pageBlock("    window.addEventListener('pngtuber-optional-installed', async event => {",'    function clearPNGTuberPreviewControls('),box);
 const start=pageSource.indexOf('                void loadPNGTuberModels({ isStale: chainStale }).catch(() => {});');assert.ok(start>0);const end=pageSource.indexOf('            } catch (error) {',start);
 vm.runInNewContext('async function switching(){const chainStale=()=>stale;const options={preferredPNGTuberConfig:{idle_image:"preferred.png"}};'+pageSource.slice(start,end)+'}',box);
 const reply=(index,folder='installed-yui')=>requests[index].resolve({success:true,models:[{folder,name:folder,pngtuber:{idle_image:folder+'.png'}}]});
 return {box,select,requests,previews,events,reply,install:event=>installed(event)};
}
for(const order of ['old-first','new-first','old-never-returns','old-fails'])test(`download completion and model switch await the winning list (${order})`,{timeout:2000},async()=>{
 const f=concurrentSwitchFixture();const switching=f.box.switching(),install=f.install();assert.equal(f.requests.length,2);
 if(order==='old-first'){f.reply(0,'obsolete');await flush();assert.equal(f.previews.length,0);}
 if(order==='old-fails'){f.requests[0].reject(Error('old failed'));await flush();assert.equal(f.previews.length,0);assert.ok(!f.events.includes('error'));}
 f.reply(1);await install;await switching;assert.equal(f.previews.length,1);assert.equal(f.previews[0].folder,'installed-yui');assert.equal(f.previews[0].preferred.idle_image,'preferred.png');
 if(order==='new-first'){const count=f.events.length;f.reply(0,'obsolete');await flush();assert.equal(f.events.length,count);assert.equal(f.select.options[0].value,'installed-yui');}
});
test('switch follows several superseding lists without waiting on obsolete requests', {timeout:2000},async()=>{
 const f=concurrentSwitchFixture();const switching=f.box.switching(),install=f.install(),third=f.box.loadPNGTuberModels();f.reply(2,'latest-yui');await third;await switching;assert.equal(f.previews.length,1);assert.equal(f.previews[0].folder,'latest-yui');f.reply(1);await install;f.reply(0);await flush();assert.equal(f.previews.length,1);assert.equal(f.select.options[0].value,'latest-yui');
});
for(const cancellation of ['type-switch','new-user-selection'])test(`winning download list cannot restart a cancelled model switch (${cancellation})`,{timeout:2000},async()=>{
 const f=concurrentSwitchFixture();const switching=f.box.switching(),install=f.install();f.box.stale=true;
 if(cancellation==='type-switch'){f.box.currentModelType='live2d';f.box.modelDisplaySwitchGeneration++;}else f.box.userModelSelectionGeneration++;
 f.reply(1);await install;assert.equal(await switching,false);assert.equal(f.previews.length,0);f.reply(0);await flush();assert.equal(f.previews.length,0);
});
for(const superseded of [false,true])test(`failed list still reaches preferred-config preview fallback (superseded=${superseded})`, {timeout:2000},async()=>{
 const f=concurrentSwitchFixture();
 f.box.localStorage={getItem:()=>null};f.box.findPNGTuberOptionByConfig=()=>null;
 f.box.previewPNGTuberConfig=async preferred=>{f.previews.push({preferred,folder:undefined});return true;};
 vm.runInNewContext(pageBlock('    async function selectAndPreviewFirstPNGTuberModelAfterModeSwitch(', '    function rememberSelectedPNGTuberModel('),f.box);
 const switching=f.box.switching();const install=superseded?f.install():null;
 f.box.setTimeout=fn=>{queueMicrotask(fn);return 1;};
 f.requests[superseded?1:0].reject(Error('list offline'));
 if(install){for(let i=0;i<2;i++){await flush();f.requests.at(-1).reject(Error('list still offline'));}await install;}await switching;
 assert.equal(f.previews.length,1);assert.equal(f.previews[0].preferred.idle_image,'preferred.png');assert.equal(f.previews[0].folder,undefined);
 assert.ok(f.events.includes('error'));if(superseded){f.reply(0);await flush();assert.equal(f.previews.length,1);}
});
test('ordinary model switch previews once after its own list completes', {timeout:2000},async()=>{
 const f=concurrentSwitchFixture();const switching=f.box.switching();f.reply(0,'ordinary');await switching;assert.equal(f.previews.length,1);assert.equal(f.previews[0].folder,'ordinary');
});


for(const scenario of ['retry-success','changed-selection','superseded','new-list-during-backoff'])test(`installation completion retries safely and previews only original optional choice (${scenario})`,async()=>{
 const src=pageBlock("    window.addEventListener('pngtuber-optional-installed', async event => {",'    async function loadPNGTuberModels(');
 let handler,calls=0,previews=[];const pending={value:'optional:yui',dataset:{optionalId:'yui',optionalUnavailable:'true'}};
 const ready={value:'installed-yui',dataset:{optionalId:'yui',optionalUnavailable:'false'}};
 const select={value:pending.value,selectedIndex:0,options:[pending]};
 const box={pngtuberModelListSequence:0,window:{addEventListener:(name,fn)=>handler=fn},currentModelType:'pngtuber',userModelSelectionGeneration:0,modelDisplaySwitchGeneration:0,
  modelSelect:select,waitForLatestPNGTuberModelList:async()=>false,updateLive2DModelDropdown(){},updateLive2DModelSelectButtonText(){},
  setTimeout:fn=>{if(scenario==='changed-selection'){box.userModelSelectionGeneration++;select.value='other';}if(scenario==='new-list-during-backoff')box.pngtuberModelListSequence++;fn();},
  loadSelectedPNGTuberOption:async(option,options)=>previews.push({value:option.value,dirty:options.markDirty}),
  loadPNGTuberModels:async({onError})=>{calls++;if(calls===1){if(scenario!=='superseded')onError();return false;}select.options=[ready];select.value='default';return true;}};
 runInstallBlock(src,box);await handler({detail:{modelId:'yui'}});
 if(scenario==='retry-success'){assert.equal(calls,2);assert.equal(select.value,'installed-yui');assert.deepEqual(previews,[{value:'installed-yui',dirty:true}]);}
 else {assert.equal(calls,scenario==='changed-selection'?2:1);assert.equal(previews.length,0);}
});


for(const scenario of ['cancelled','still-working','server-error','download-error'])test(`lost action response clears only a confirmed cancellation (${scenario})`,async()=>{
 const f=fixture();await flush();f.setData({state:scenario==='download-error'?'idle':'downloading'});await f.controller.refresh();
 f.setFail(true);await f.panel.children[0].children[1].events.click();f.setFail(false);
 f.setData({state:scenario==='still-working'?'cancelling':'cancelled',error:scenario==='server-error'?'server rejected':null});await f.controller.refresh();
 const expected=scenario==='cancelled'?'':scenario==='server-error'?'server rejected':'offline';
 assert.equal(f.panel.children[0].children[2].textContent,expected);f.controller.destroy();
});

test('installation list refresh preserves a later choice while publishing newly installed options',async()=>{
 const f=concurrentSwitchFixture();f.select.options=[{value:'original',dataset:{modelType:'pngtuber'}},{value:'other',dataset:{modelType:'pngtuber'}}];f.select.value='original';
 const installing=f.install();f.box.userModelSelectionGeneration++;f.select.value='other';
 f.requests[0].resolve({success:true,models:[{folder:'installed',pngtuber:{}},{folder:'other',pngtuber:{}}]});await installing;
 assert.ok(f.select.options.some(option=>option.value==='installed'));assert.equal(f.select.value,'other');assert.equal(f.previews.length,0);
});

test('list network failure differs from stale results and permits upload direct-config fallback',async()=>{
 const f=concurrentSwitchFixture();const failed=f.box.loadPNGTuberModels();f.requests[0].reject(Error('offline'));
 assert.equal(await failed,null);const old=f.box.loadPNGTuberModels();const latest=f.box.loadPNGTuberModels();
 f.reply(1);assert.equal(await old,false);f.reply(2);assert.equal(await latest,true);
});

test('programmatic pngtuber mode refresh observes the updated mode selector',()=>{
 const start=pageSource.indexOf('        if (modelTypeSelect) modelTypeSelect.value = type;');
 const end=pageSource.indexOf('        const sidebar =',start);assert.ok(start>=0&&end>start);
 const observed=[];const box={modelTypeSelect:{value:'live2d'},type:'pngtuber',CustomEvent:class{},window:{dispatchEvent:()=>observed.push(box.modelTypeSelect.value)}};
 vm.runInNewContext(pageSource.slice(start,end),box);assert.deepEqual(observed,['pngtuber']);
});

test('unified delete modal rejects stale lists and requires explicit checkbox selection',async()=>{
 class Element {
  constructor(){this.children=[];this.attrs={};this.events={};this.checked=false;this.disabled=false;this.style={};this._html='';}
  set innerHTML(value){this._html=value;this.children=[];}get innerHTML(){return this._html;}
  appendChild(child){this.children.push(child);}setAttribute(k,v){this.attrs[k]=v;}getAttribute(k){return this.attrs[k];}
  addEventListener(k,f){this.events[k]=f;}dispatchEvent(){this.events.change?.({target:this});}
  querySelectorAll(){return this.children.flatMap(item=>item.children).filter(child=>child.type==='checkbox');}
 }
 const list=new Element(),requests=[];let shown=false;
 const box={deleteModelModal:{classList:{add(){shown=true;},remove(){shown=false;},contains(){return shown;}}},userModelList:list,
  updateConfirmDeleteButton(){},window:{},Event:class{},document:{createElement:()=>new Element()},currentModelInfo:null,vrmModelSelect:null,
  getBoundPNGTuberDeleteKeys:()=>({}),isBoundPNGTuberDeleteKey:()=>false,t:(_,fallback)=>fallback,setModelManagerLocalizedText(element,_key,fallback){element.textContent=fallback;},console,
  RequestHelper:{fetchJson:()=>new Promise(resolve=>requests.push(resolve))}};
 vm.runInNewContext(pageBlock('    var selectedDeleteModels = new Set();','    function updateConfirmDeleteButton()'),box);
 const first=box.showDeleteModelModal();box.hideDeleteModelModal();const current=box.showDeleteModelModal();
 const reply=(offset,folder)=>{for(let i=0;i<4;i++)requests[offset+i]({success:true,models:i===3?[{folder,name:folder,location:'user'}]:[]});};
 reply(4,'new');await current;reply(0,'old');await first;
 assert.equal(list.querySelectorAll()[0].getAttribute('data-delete-key'),'new');assert.equal(box.selectedDeleteModels.size,0);
 const valid=box.showDeleteModelModal();reply(8,'old');await valid;
 assert.equal(box.window.openOptionalPNGTuberDelete,undefined);
 const checkbox=list.querySelectorAll()[0];assert.equal(checkbox.checked,false);assert.equal(box.selectedDeleteModels.size,0);
 checkbox.checked=true;checkbox.dispatchEvent();assert.equal(box.selectedDeleteModels.has('pngtuber:old'),true);
});


for(const scenario of ['newly-ready','already-ready','other-resource'])test(`completion notification previews only its newly ready selected resource (${scenario})`,async()=>{
 const previous={value:'optional:yui',dataset:{optionalId:'yui',optionalUnavailable:scenario==='already-ready'?'false':'true'}};
 const ready={value:'ready-yui',dataset:{optionalId:'yui',optionalUnavailable:'false'}};let listener,previews=0;
 const box={window:{addEventListener:(name,fn)=>listener=fn},currentModelType:'pngtuber',userModelSelectionGeneration:0,modelDisplaySwitchGeneration:0,
  modelSelect:{value:previous.value,selectedIndex:0,options:[previous]},updateLive2DModelDropdown(){},updateLive2DModelSelectButtonText(){},
  loadPNGTuberModels:async()=>{box.modelSelect.options=[ready];return true;},loadSelectedPNGTuberOption:async()=>previews++};
 runInstallBlock(pageBlock("    window.addEventListener('pngtuber-optional-installed', async event => {",'    async function loadPNGTuberModels('),box);
 await listener({detail:{modelId:scenario==='other-resource'?'other':'yui'}});assert.equal(previews,scenario==='newly-ready'?1:0);
});

for(const scenario of ['superseded-list','changed-selection','list-failure'])test(`upload operation handles list replacement without losing valid preview (${scenario})`,async()=>{
 const f=concurrentSwitchFixture(),selected=[],fallback=[];f.box.uploadStatus={style:{}};f.box.uploadBtn={};f.box.setUploadStatusMessage=()=>{};
 f.box.modelManagerMutationFetch=async()=>({json:async()=>({success:true,folder:'imported',pngtuber:{idle_image:'imported.png'}})});
 f.box.FormData=class{append(){}};f.box.Event=class{};f.box.setTimeout=()=>0;f.select.dispatchEvent=()=>selected.push(f.select.value);
 f.box.window.loadPNGTuberAvatar=async config=>fallback.push(config.idle_image);
 vm.runInNewContext(pageBlock('    async function uploadPNGTuberFiles(', '    if (pngtuberModelUpload)'),f.box);
 const uploading=f.box.uploadPNGTuberFiles([{name:'model.json'}]);await flush();const latest=f.box.loadPNGTuberModels();
 if(scenario!=='superseded-list')f.reply(0,'obsolete');await flush();if(scenario==='changed-selection')f.box.userModelSelectionGeneration++;
 if(scenario==='list-failure')f.requests[1].reject(Error('offline'));else f.reply(1,'imported');
 await latest;await uploading;
 assert.deepEqual(selected,scenario==='superseded-list'?['imported']:[]);assert.deepEqual(fallback,scenario==='list-failure'?['imported.png']:[]);
});


test('invalidated upload never replaces a newer valid mode-switch list task',async()=>{
 const f=concurrentSwitchFixture();let finishUpload;f.box.uploadStatus={style:{}};f.box.uploadBtn={};f.box.setUploadStatusMessage=()=>{};f.box.FormData=class{append(){}};f.box.Event=class{};f.box.setTimeout=()=>0;
 f.box.modelManagerMutationFetch=()=>new Promise(resolve=>finishUpload=()=>resolve({json:async()=>({success:true,folder:'imported',pngtuber:{}})}));
 vm.runInNewContext(pageBlock('    async function uploadPNGTuberFiles(', '    if (pngtuberModelUpload)'),f.box);
 const uploading=f.box.uploadPNGTuberFiles([{name:'model.json'}]);f.box.modelDisplaySwitchGeneration+=2;
 const latest=f.box.loadPNGTuberModels();assert.equal(f.requests.length,1);finishUpload();await uploading;assert.equal(f.requests.length,1);
 f.reply(0,'valid-switch');assert.equal(await latest,true);
});

for(const cancelled of ['none','selection','type'])test(`superseded installation completion follows winning list before preview (${cancelled})`,{timeout:2000},async()=>{
 const f=concurrentSwitchFixture(),previews=[];
 f.select.options=[{value:'optional:yui',dataset:{optionalId:'yui',optionalUnavailable:'true'}}];f.select.value='optional:yui';
 f.box.updateLive2DModelDropdown=()=>{for(const o of f.select.options){o.dataset.optionalId='yui';o.dataset.optionalUnavailable='false';}};
 f.box.loadSelectedPNGTuberOption=async(o,options)=>previews.push({value:o.value,dirty:options.markDirty});
 const install=f.install({detail:{modelId:'yui'}}),winner=f.box.loadPNGTuberModels();
 if(cancelled==='selection')f.box.userModelSelectionGeneration++;
 if(cancelled==='type'){f.box.currentModelType='live2d';f.box.modelDisplaySwitchGeneration++;}
 f.reply(0,'obsolete');await flush();assert.equal(previews.length,0);
 f.reply(1,'installed-yui');await winner;await install;
 assert.deepEqual(previews,cancelled==='none'?[{value:'installed-yui',dirty:true}]:[]);
 assert.equal(f.requests.length,2);
});

for(const changed of [false,true])test(`background list failure preserves latest selection (${changed})`,async()=>{
 const f=concurrentSwitchFixture();f.select.options=[{value:'a',dataset:{}},{value:'b',dataset:{}}];f.select.value='a';
 const job=f.box.loadPNGTuberModels({preserveSelection:true});if(changed)f.select.value='b';
 f.requests[0].reject(Error('offline'));assert.equal(await job,null);assert.equal(f.select.value,changed?'b':'a');assert.equal(f.select.options.length,2);
});
test('superseded install previews the winner even when original fetch never settles',{timeout:2000},async()=>{
 const f=concurrentSwitchFixture(),previews=[];f.select.options=[{value:'optional:yui',dataset:{optionalId:'yui',optionalUnavailable:'true'}}];f.select.value='optional:yui';
 f.box.updateLive2DModelDropdown=()=>{for(const o of f.select.options){o.dataset.optionalId='yui';o.dataset.optionalUnavailable='false';}};
 f.box.loadSelectedPNGTuberOption=async o=>previews.push(o.value);
 const install=f.install({detail:{modelId:'yui'}}),winner=f.box.loadPNGTuberModels();f.reply(1,'installed-yui');await winner;await install;assert.deepEqual(previews,['installed-yui']);
});


test('remaining: disappearing catalog removes synthetic selection but preserves local models',()=>{
 const f=selectorFixture(['local']);f.controller.setModels([{id:'x',name:'X',download_size:100,installed:false,state:'idle'}]);
 f.select.value='optional:x';f.controller.setModels([]);assert.deepEqual(f.select.options.map(o=>o.value),['local']);assert.equal(f.select.value,'local');
});

test('remaining: failed installed-list notification is retryable without downloading again',async()=>{
 let ready=false,notifications=0;const f=fixture({onInstalled:()=>{notifications++;return ready;}});await flush();
 f.setData({state:'complete',installed:true});await f.controller.refresh();const button=f.panel.children[0].children[1];
 assert.equal(button.disabled,false);assert.equal(button.textContent,'重试加载');const posts=f.calls.filter(c=>c.options?.method==='POST').length;
 ready=true;await button.events.click();assert.equal(button.disabled,true);assert.equal(notifications,2);assert.equal(f.calls.filter(c=>c.options?.method==='POST').length,posts);
 await f.controller.refresh();assert.equal(notifications,2);f.controller.destroy();
});


for(const phase of ['confirmation','delete'])test(`remaining: old ${phase} cannot edit a reopened deletion modal`,async()=>{
 let release;const pending=new Promise(resolve=>release=resolve),requests=[],writes=[];const selected=new Set(['pngtuber:old']);
 const box={selectedDeleteModels:selected,deleteModelModalGeneration:1,currentModelInfo:null,vrmModelSelect:null,
 getBoundPNGTuberDeleteKeys:()=>({}),isBoundPNGTuberDeleteKey:()=>false,showStatus(){},updateConfirmDeleteButton:()=>writes.push('button'),
 t:(_,fallback)=>fallback,setModelManagerLocalizedText(element,_key,fallback){element.textContent=fallback;},showConfirm:async()=>phase==='confirmation'?await pending:true,confirmDeleteBtn:{},
 RequestHelper:{fetchJson:async(url,options)=>{requests.push({url,options});return await pending;}},
 loadUserModels:async generation=>{if((generation??box.deleteModelModalGeneration)===box.deleteModelModalGeneration)writes.push('list');},
 currentModelType:'pngtuber',loadPNGTuberModels:async()=>{},window:{dispatchEvent(){}},CustomEvent:class{},showAlert:async()=>{},console};
 vm.runInNewContext(pageBlock('    async function deleteSelectedModels()', '    if (deleteModelBtn)'),box);
 const operation=box.deleteSelectedModels();await flush();box.deleteModelModalGeneration++;selected.clear();selected.add('pngtuber:new');
 release(phase==='confirmation'?true:{success:true});await operation;
 assert.deepEqual([...selected],['pngtuber:new']);assert.deepEqual(writes,[]);assert.equal(requests.length,phase==='delete'?1:0);
});

for(const mode of ['failed','ready','changed-type'])test(`remaining: install acknowledgment confirms real options only (${mode})`,async()=>{
 let handler,result,calls=0;const option={value:'ready',dataset:{optionalId:'yui',optionalUnavailable:'false'}};
 const box={window:{addEventListener:(_,fn)=>handler=fn},currentModelType:'pngtuber',userModelSelectionGeneration:0,modelDisplaySwitchGeneration:0,pngtuberModelListSequence:0,
 modelSelect:{value:'old',options:[]},updateLive2DModelDropdown(){},updateLive2DModelSelectButtonText(){},setTimeout:fn=>fn(),
 loadPNGTuberModels:async({onError})=>{calls++;if(mode==='failed'){onError();return null;}box.modelSelect.options=[option];if(mode==='changed-type'){box.currentModelType='live2d';box.modelDisplaySwitchGeneration++;}return true;}};
 runInstallBlock(pageBlock("    window.addEventListener('pngtuber-optional-installed', async event => {",'    async function loadPNGTuberModels('),box);
 await handler({detail:{modelId:'yui',complete:value=>result=value}});assert.equal(result,mode==='changed-type'?'deferred':mode==='ready');assert.equal(calls,mode==='failed'?3:1);
});


for(const throws of [false,true])test(`cloud six: list refresh error persists through status polls and clears on confirmed retry (${throws})`,async()=>{
 let ready=false;const f=fixture({onInstalled:()=>{if(ready)return true;if(throws)throw Error('list transport failed');return false;}});await flush();f.setData({state:'complete',installed:true});await f.controller.refresh();
 const row=f.panel.children[0],expected=throws?'list transport failed':'模型已安装，列表加载失败，请重试加载';assert.equal(row.children[2].textContent,expected);await f.controller.refresh();assert.equal(row.children[2].textContent,expected);
 ready=true;await row.children[1].events.click();assert.equal(row.children[2].textContent,'');assert.equal(row.children[1].disabled,true);f.controller.destroy();
});

for(const order of ['panel-first','receiver-first','hidden-before-ready'])test('latest review: installed notification waits for its receiver ('+order+')',async()=>{
 const f=fixture();f.controller.destroy();const listeners=new Map();let calls=0,acks=0;
 const type={value:'pngtuber',addEventListener(){}};f.document.getElementById=id=>id==='pngtuber-optional-models'?f.panel:id==='model-type-select'?type:null;
 const root={document:f.document,setTimeout:()=>1,clearTimeout(){},addEventListener(name,fn){const list=listeners.get(name)||[];list.push(fn);listeners.set(name,list);},
 dispatchEvent(event){for(const fn of listeners.get(event.type)||[])void fn(event);},CustomEvent:class{constructor(type,options={}){this.type=type;this.detail=options.detail;}},
 requestOptionalPNGTuber:async()=>{calls++;return {models:[{id:'x',name:'X',download_size:100,published:true,state:'complete',installed:true}]};}};
 vm.runInNewContext(source,root);
 const installReceiver=()=>{
  const option={value:'x',dataset:{optionalId:'x',optionalUnavailable:'false'}};
  const box={window:root,CustomEvent:root.CustomEvent,currentModelType:'pngtuber',userModelSelectionGeneration:0,modelDisplaySwitchGeneration:0,modelSelect:{value:'x',selectedIndex:0,options:[option]},
   loadPNGTuberModels:async()=>true,updateLive2DModelDropdown(){},updateLive2DModelSelectButtonText(){}};
  root.addEventListener('pngtuber-optional-installed',event=>{const complete=event.detail.complete;event.detail.complete=value=>{acks++;complete(value);};});
  runInstallBlock(pageBlock("    window.addEventListener('pngtuber-optional-installed', async event => {",'    async function loadPNGTuberModels('),box);
 };
 if(order==='receiver-first')installReceiver();root.dispatchEvent({type:'DOMContentLoaded'});await flush();
 if(order!=='receiver-first')assert.equal(calls,0,'panel queried installation before the receiver was ready');
 if(order==='hidden-before-ready')root.dispatchEvent({type:'pagehide'});
 if(order!=='receiver-first')installReceiver();await flush();
 if(order==='hidden-before-ready'){assert.equal(calls,0);root.dispatchEvent({type:'pageshow',persisted:true});await flush();}
 assert.equal(calls,1);assert.equal(acks,1);root.dispatchEvent({type:'pngtuber-optional-refresh'});await flush();assert.equal(calls,2);root.dispatchEvent({type:'pagehide'});
});

function localeTranslator(language) {
 const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../../static/locales',language+'.json'),'utf8'));
 return (key,params={})=>{
  const value=key.split('.').reduce((node,part)=>node?.[part],data);assert.equal(typeof value,'string','missing '+language+' '+key);
  return value.replace(/{{([^{}]+)}}/g,(_,name)=>String(params[name]??''));
 };
}
for(const language of ['zh-CN','zh-TW','en','ja','ko','ru','es','pt'])test('download i18n: real locale renders states, errors and selector in '+language,async()=>{
 const translate=localeTranslator(language),key=name=>'live2d.pngtuberDownload.'+name;
 const f=fixture();f.root.t=translate;await flush();const row=f.panel.children[0];assert.equal(row.children[1].textContent,translate(key('download')));
 for(const state of ['downloading','verifying','installing','cancelling','cancelled','failed']){
  f.setData({state,total:100,received:40});await f.controller.refresh();assert.ok(row.children[0].textContent.includes(translate(key(state))));
 }
 f.setFail(true);await f.controller.refresh();assert.ok(f.panel.children.at(-1).textContent.includes(translate(key('statusUnavailable'),{error:'offline'})));f.controller.destroy();
 const selector=selectorFixture();selector.root.t=translate;
 selector.controller.setModels([{id:'yui',name:'YUI',state:'idle',published:true,installed:false,download_size:2097152}]);selector.select.value='optional:yui';selector.controller.paintSelection();
 assert.equal(selector.nodes['pngtuber-resource-action'].title,translate(key('download')));assert.ok(selector.nodes['live2d-model-select-text'].textContent.includes(translate(key('downloadRequired'),{size:'2.0'})));
 selector.controller.setModels([{id:'yui',name:'YUI',state:'downloading',published:true,installed:false,download_size:2097152,total:100,received:40}]);
 assert.ok(selector.nodes['live2d-model-select-text'].textContent.includes(translate(key('downloadProgress'),{percent:40})));assert.equal(selector.nodes['pngtuber-resource-action'].getAttribute('aria-label'),translate(key('downloadCancel')));
 const local=selector.add('installed');selector.select.value=local.value;
 selector.controller.setModels([{id:'yui',name:'YUI',state:'complete',published:true,installed:true,installed_folder:'installed',installed_location:'builtin',download_size:2097152}]);
 assert.equal(selector.nodes['pngtuber-resource-action'].hidden,true);assert.equal(selector.nodes['pngtuber-resource-action'].disabled,true);assert.equal(selector.nodes['pngtuber-resource-action'].title,translate(key('installed')));
});
async function sameFolderIdentityFixture(){
 const f=concurrentSwitchFixture();
 const models=['builtin','user'].map(location=>({name:'Twin',folder:'shared',location,
  url:`${location==='builtin'?'/static/pngtuber':'/user_pngtuber'}/shared/model.json`,
  pngtuber:{folder:'shared',idle_image:`${location==='builtin'?'/static/pngtuber':'/user_pngtuber'}/shared/idle.png`}}));
 const loading=f.box.loadPNGTuberModels();f.requests[0].resolve({success:true,models});await loading;
 return {...f,models};
}
test('source identity: same-folder options select and preview the user model without changing folder',async()=>{
 const f=await sameFolderIdentityFixture(),[builtin,user]=f.select.options;
 assert.notEqual(builtin.value,user.value);f.select.value=user.value;assert.equal(f.select.selectedIndex,1);
 let preview;f.box.rememberSelectedPNGTuberModel=()=>{};f.box.previewPNGTuberConfig=async(config,info)=>preview={config,info};
 vm.runInNewContext(pageBlock('    async function loadSelectedPNGTuberOption(', '    function findPNGTuberOptionByConfig('),f.box);
 await f.box.loadSelectedPNGTuberOption(user);assert.equal(preview.info.folder,'shared');assert.equal(preview.info.name,'shared');assert.equal(preview.info.url,f.models[1].url);
 assert.equal(preview.config.idle_image,f.models[1].pngtuber.idle_image);
});
test('source identity: refreshing or reordering same-folder models preserves the selected URL',async()=>{
 const f=await sameFolderIdentityFixture();f.select.value=f.select.options[1].value;
 for(const models of [f.models,[...f.models].reverse()]){
  const loading=f.box.loadPNGTuberModels({preserveSelection:true});f.requests.at(-1).resolve({success:true,models});await loading;
  assert.equal(f.select.options[f.select.selectedIndex].getAttribute('data-url'),f.models[1].url);
 }
});
test('source identity: a duplicate arriving or disappearing does not change the chosen source',async()=>{
 const f=await sameFolderIdentityFixture();f.select.value=f.select.options[1].value;
 for(const models of [[f.models[1]],f.models]){
  const loading=f.box.loadPNGTuberModels({preserveSelection:true});f.requests.at(-1).resolve({success:true,models});await loading;
  assert.equal(f.select.options[f.select.selectedIndex].getAttribute('data-url'),f.models[1].url);
 }
});
for(const saved of ['config','remembered'])test(`source identity: legacy folder remains supported with path matching first (${saved})`,async()=>{
 const f=await sameFolderIdentityFixture();f.box.localStorage={getItem:()=>saved==='remembered'?JSON.stringify({value:'shared',folder:'shared',idle_image:f.models[1].pngtuber.idle_image}):null};
 f.box.loadSelectedPNGTuberOption=async option=>option;
 vm.runInNewContext(pageBlock('    function findPNGTuberOptionByConfig(', '    function rememberSelectedPNGTuberModel('),f.box);
 assert.equal(await f.box.selectAndPreviewFirstPNGTuberModelAfterModeSwitch(saved==='config'?f.models[1].pngtuber:null),f.select.options[1]);
 assert.equal(f.box.findPNGTuberOptionByConfig({folder:'shared'}),f.select.options[0]);
});
test('source identity: optional installation attaches to the correct same-folder source',()=>{
 const f=selectorFixture(['shared']),builtin=f.select.options[0],user=f.add('shared');
 builtin.value='/static/pngtuber/shared/model.json';builtin.setAttribute('data-location','builtin');
 user.value='/user_pngtuber/shared/model.json';user.setAttribute('data-location','user');f.select.value=user.value;
 f.controller.setModels([{id:'twin',name:'Twin',installed:true,state:'idle',installed_folder:'shared',installed_location:'user'}]);
 assert.equal(user.dataset.optionalId,'twin');assert.equal(builtin.dataset.optionalId,undefined);assert.equal(f.select.value,user.value);
});
test('source identity: legacy folder fallback still rejects malformed model configuration',async()=>{
 const f=await sameFolderIdentityFixture();f.select.options[0].setAttribute('data-pngtuber','invalid json');
 vm.runInNewContext(pageBlock('    function findPNGTuberOptionByConfig(', '    async function selectAndPreviewFirstPNGTuberModelAfterModeSwitch('),f.box);
 assert.equal(f.box.findPNGTuberOptionByConfig({folder:'shared'}),f.select.options[1]);
});
test('source identity: upload selects the same-folder user package',async()=>{
 const f=await sameFolderIdentityFixture();f.select.dispatchEvent=()=>{};
 Object.assign(f.box,{uploadCurrent:()=>true,result:{folder:'shared'},Event:class{}});
 await vm.runInNewContext('(async()=>{'+pageBlock('                if (uploadCurrent() && result.folder && modelSelect) {',"                setTimeout(() => { uploadStatus.textContent = ''; }, 3000);")+'})()',f.box);
 assert.equal(f.select.options[f.select.selectedIndex].getAttribute('data-url'),f.models[1].url);
});

for(const state of ['idle','downloading','failed'])test(`invalidated optional installation leaves local selection independent (${state})`,()=>{
 const ready=[],f=selectorFixture(['installed'],ids=>ready.push(Array.from(ids))),local=f.select.options[0];local.textContent='Custom local name';
 const model={id:'yui',name:'YUI',installed:true,installed_folder:'installed',installed_location:'user',state:'idle'};
 f.controller.setModels([model]);f.controller.syncOptions({acknowledgeLoaded:true});ready.length=0;
 f.controller.setModels([{...model,installed:false,installed_folder:null,installed_location:null,state}]);
 for(let i=0;i<2;i++){
  f.select.value=local.value;f.controller.syncOptions();assert.equal(f.select.value,local.value);
  for(const key of ['optionalId','optionalReady','optionalUnavailable','optionalName'])assert.equal(local.dataset[key],undefined);
 }
 assert.equal(local.textContent,'Custom local name');assert.ok(ready.every(ids=>!ids.includes('yui')));
 assert.equal(f.nodes['pngtuber-resource-action'].hidden,true);assert.ok(f.select.options.some(o=>o.value==='optional:yui'));
 f.controller.setModels([model]);assert.equal(f.select.value,local.value);assert.equal(local.dataset.optionalReady,'true');
});
test('optional association moves only a selected placeholder to a verified resource',()=>{
 const f=selectorFixture(['old','new']),[old,next]=f.select.options;
 const model={id:'yui',name:'YUI',installed:true,installed_folder:'old',installed_location:'user',state:'idle'};
 f.controller.setModels([model]);f.select.value=old.value;
 f.controller.setModels([{...model,installed_folder:'new'}]);assert.equal(f.select.value,old.value);assert.equal(old.dataset.optionalId,undefined);assert.equal(next.dataset.optionalId,'yui');
 f.controller.setModels([{...model,installed:false,installed_folder:null}]);f.select.value='optional:yui';
 f.controller.setModels([{...model,installed_folder:'new'}]);assert.equal(f.select.value,next.value);
});
test('removing a catalog association restores the local option name',()=>{
 const f=selectorFixture(['local']),option=f.select.options[0];option.textContent='Independent local';
 f.controller.setModels([{id:'yui',name:'Catalog name',installed:true,installed_folder:'local',state:'idle'}]);
 f.controller.setModels([]);assert.equal(option.textContent,'Independent local');assert.equal(option.dataset.optionalId,undefined);
});

test('download i18n: changing language repaints an installed-list error without a request or replacing focus targets',async()=>{
 const f=fixture({onInstalled:()=>false});f.root.t=localeTranslator('en');await flush();f.setData({state:'complete',installed:true});await f.controller.refresh();
 const row=f.panel.children[0],button=row.children[1],count=f.calls.length;assert.equal(row.children[2].textContent,localeTranslator('en')('live2d.pngtuberDownload.listRefreshFailed'));
 f.root.t=localeTranslator('ja');f.controller.refreshLabels();assert.equal(f.panel.children[0],row);assert.equal(row.children[1],button);assert.equal(f.calls.length,count);assert.equal(button.textContent,localeTranslator('ja')('live2d.pngtuberDownload.retryLoad'));assert.equal(row.children[2].textContent,localeTranslator('ja')('live2d.pngtuberDownload.listRefreshFailed'));f.controller.destroy();
});
