'use strict';
const {app, BrowserWindow, session}=require('electron');
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const {observeCurtain,checkCurtain}=require('./curtain.cjs');
const {setTimeout:delay}=require('node:timers/promises');
const profile=process.env.QA_PROFILE, origin=process.env.QA_ORIGIN;
assert.equal(process.versions.electron,'41.10.7');
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
app.enableSandbox();
app.setPath('userData',profile);
app.setPath('sessionData',profile);
app.setPath('crashDumps',profile);
app.setAppLogsPath(profile);
let phase='load',done=false;
const windows=[];
const report={version:process.versions.electron,scenario:'b',visible:0,external:0,blocked:0,seen:[]};
function finish(error){
    if(done)return;done=true;
    if(error)report.failure=phase+' '+String(error.message).slice(0,180);
    for(const win of windows)if(!win.isDestroyed())win.destroy();
    report.remaining=BrowserWindow.getAllWindows().length;
    report.ok=!error&&windows.length===2&&report.separateProcesses&&!report.visible&&!report.external&&!report.blocked&&!report.remaining;
    fs.writeFileSync(path.join(process.env.TEMP,'electron.json'),JSON.stringify(report,null,2));
    console.log(report);app.exit(report.ok?0:1);
}
app.on('render-process-gone',(_,wc,d)=>finish(Error(d.reason+' '+d.exitCode)));
app.on('child-process-gone',(_,d)=>finish(Error(d.type+' '+d.reason+' '+d.exitCode)));
setTimeout(()=>finish(Error('timeout')),240000);
async function notify(event,frame){
    const reply=await fetch(origin+'/_test',{method:'POST',headers:{authorization:process.env.QA_KEY},
        body:JSON.stringify({event,frame})});
    assert.equal(reply.status,200);return reply.json();
}
const evaluate=(win,fn,...args)=>win.webContents.executeJavaScript('('+fn+')(...'+JSON.stringify(args)+')');
async function setup(ses,chat,identity){
    const win=new BrowserWindow({
        show:false,skipTaskbar:true,focusable:false,width:1360,height:790,useContentSize:true,
        webPreferences:{session:ses,contextIsolation:true,sandbox:true,nodeIntegration:false,webSecurity:true,
            backgroundThrottling:false,offscreen:true}
    });
    windows.push(win);
    win.on('show',()=>{report.visible++;win.hide()});
    const wc=win.webContents;
    wc.setFrameRate(30);
    wc.on('paint',()=>{});
    const prefs=wc.getLastWebPreferences();
    assert.ok(prefs.sandbox&&prefs.contextIsolation&&prefs.webSecurity&&!prefs.nodeIntegration);
    wc.setWindowOpenHandler(()=>{report.blocked++;return {action:'deny'}});
    await win.loadURL(origin+(chat?'/chat':'/'));
    const dict=JSON.parse(fs.readFileSync(path.resolve(__dirname,'../../../static/locales/zh-CN.json'),'utf8'));
    await evaluate(win,async(chat,identity,dict)=>{
        if(typeof process!=='undefined'||typeof require!=='undefined')throw Error('renderer not isolated');
        const load=name=>new Promise((resolve,reject)=>{
            const script=document.createElement('script');
            script.onload=()=>resolve();script.onerror=()=>reject(Error(name));
            script.src='/static/'+name;document.head.append(script);
        });
        document.documentElement.lang='zh-CN';
        const {lanlan_name,character_uid,csrf,tid,pid}=identity;
        window.t=key=>key.split('.').reduce((o,k)=>o?.[k],dict)||key;
        window.lanlan_config={lanlan_name};
        window.__NEKO_MULTI_WINDOW__=true;
        window.__NEKO_IS_ELECTRON_PET__=!chat;
        await load('dist/app-shell/neko-'+(chat?'chat':'pet')+'-shell.iife.js');
        const domain=name=>window.__NEKO_APP_SHELL__.initDomain(name);
        domain('app-state');domain('cross-window-bus');
        Object.assign(appState,{lanlan_name,isTextSessionActive:true,proactiveChatEnabled:false,socket:{readyState:1}});
        window.appChatAvatarState={getIdentity:()=>({name:lanlan_name,uid:character_uid,identityEpoch:1})};
        window.nekoTerminalControl={urlQuery:()=>new URLSearchParams({tid,pid}).toString(),actionScope:()=>'initial'};
        window.nekoLocalMutationSecurity={getMutationHeaders:async()=>({'X-CSRF-Token':csrf})};
        window.NekoSettingsStore={get:()=>undefined,isAvailable:()=>false,subscribe:()=>()=>{},
            bindManager(){},settlesLater:()=>false,isPending:()=>false,getDisplayState:()=>({value:false})};
        window.appVolume={voice:{isMuted:()=>true,get:()=>50,subscribe:()=>()=>{}},sfx:{isMuted:()=>false,get:()=>80}};
        window.showStatusToast=()=>{};
        window.framesSent=[];
        appState.socket.send=raw=>framesSent.push(JSON.parse(raw));
        if(chat){
            domain('chat-host-core');await load('react/neko-chat/neko-chat-window.iife.js');
            for(const part of ['chat-host-surface','chat-host-features','chat-host-api'])domain(part);
            window.master_name=window.master_display_name='合成访客';
            window.resetProactiveChatBackoff=()=>{};
            window.getCurrentTimeString=()=>'10:00';
            window.opens=0;
            const host=reactChatWindowHost,open=host.openWindow.bind(host);
            host.openWindow=options=>{if(options.source==='user')opens++;return open(options)};
            domain('app-chat-text-utils');domain('app-chat-adapter');domain('app-buttons');appButtons.init();
        }
        await load('tutorial/encounter-host.js');
        if(!chat){
            await load('avatar/avatar-ui-icons.js');await load('neko-ui.js');await load('avatar/avatar-ui-menu.js');
            const popup=document.getElementById('quick');
            NekoAvatarMenu.buildQuickPanel({closePopupById(){popup.hidden=true}},'live2d',popup);
        }
    },chat,identity,dict);
    return win;
}

async function wait(win,key,test,...args){
    phase=key;console.log(key);
    for(let i=0;i<920;i++){
        const val=await evaluate(win,test,...args);
        if(val)return val;
        if(i===24||i===116||i===310)console.log('waiting',key,await evaluate(win,()=>{
            const f=document.querySelector('#neko-encounter iframe')?.contentWindow;
            return f?.candy?.state?.()??{opened:window.opens};
        }));
        await delay(100);
    }
    throw Error('No response');
}
async function click(win,key,scope='host'){
    const {x,y}=await wait(win,key,(key,scope)=>{
        const f=document.querySelector('#neko-encounter iframe');
        const d=f?.contentDocument;
        let target;
        if(scope==='host')target=document.querySelector(key);
        else if(scope==='stage')target=d?.querySelector(key);
        else if(scope==='option')target=d?.querySelector('#iceHost iframe:not([inert])')?.contentDocument.querySelectorAll('.composer-choice-option')[1];
        else target=d?.querySelector('#panelHost iframe')?.contentDocument.querySelector(key);
        if(!target||!target.getClientRects().length||target.disabled)return null;
        const r=target.getBoundingClientRect();
        let x=r.x+r.width/2,y=r.y+r.height/2,win=target.ownerDocument.defaultView;
        while(win.frameElement){
            const node=win.frameElement,b=node.getBoundingClientRect(),scale=b.width/node.offsetWidth;
            x=b.x+scale*x;y=b.y+scale*y;win=node.ownerDocument.defaultView;
        }
        return {x:Math.round(x),y:Math.round(y)};
    },key,scope);
    for(const type of ['mouseMove','mouseDown','mouseUp']){
        win.webContents.sendInputEvent({type,x,y,button:'left',clickCount:1});
        await delay(35);
    }
}
async function run(){
    const ses=session.fromPartition('tutorial-only',{cache:false});
    ses.setPermissionCheckHandler(()=>false);
    ses.setPermissionRequestHandler((_wc,_permission,cb)=>cb(false));
    ses.webRequest.onBeforeRequest((req,cb)=>{
        const local=req.url.startsWith(origin+'/')||/^(about|blob|data):/.test(req.url);
        if(!local)report.external++;
        cb({cancel:!local});
    });
    const identity=await notify('ready');
    const chat=await setup(ses,true,identity),pet=await setup(ses,false,identity);
    report.separateProcesses=chat.webContents.getOSProcessId()!==pet.webContents.getOSProcessId();
    const stage=want=>wait(pet,want,want=>{
        const s=document.querySelector('#neko-encounter iframe')?.contentWindow.candy?.state?.();
        return s?.want===want && s.hit&&s;
    },want);
    await delay(500);
    await click(pet,'.nk-quick__encounter');
    await click(pet,'#neko-encounter .nk-btn--primary');
    await wait(pet,'stage-ready',()=>!!document.querySelector('#neko-encounter.playing iframe'));
    await delay(660);
    await click(pet,'#begin','stage');
    await stage('answer');await delay(350);await click(pet,'B','option');
    phase='closing lines';
    const trace=await evaluate(pet,observeCurtain);
    report.seen=trace.lines.map(line=>line.id);
    report.mediaGapMs=checkCurtain(trace,'two');
    await stage('guide');
    assert.equal(await evaluate(chat,()=>framesSent.length),0);
    await notify('played',report.mediaGapMs);
    await click(pet,'#next','stage');
    await wait(pet,'line-1512',seq=>{
        const s=document.querySelector('#neko-encounter iframe')?.contentWindow.candy?.state?.();
        return s?.id===1512&&s.voice===1512&&s.seq===seq+1;
    },trace.invite.seq);
    await stage('enter');await click(pet,'.theater-market-enter','panel');
    await stage('story');await delay(400);await click(pet,'[data-story-id="story_ccc0763441e3"]','panel');
    await stage('close');await click(pet,'[data-neko-window-control="close"]','panel');
    const end=await wait(pet,'end',()=>{
        const s=document.querySelector('#neko-encounter iframe')?.contentWindow.candy?.state?.();
        return s?.name==='end'&&s;
    });
    assert.ok(end.finishedStory&&!end.returning&&!end.continued&&end.answer==='two');
    await delay(850);
    assert.equal(await evaluate(chat,()=>framesSent.length),0);
    assert.equal(await evaluate(pet,()=>framesSent.length),0);
    await click(pet,'#returnToChat','stage');
    await wait(pet,'curtain',()=>!document.querySelector('#neko-encounter'));
    await wait(chat,'chat reopened',()=>window.opens===1&&document.querySelector('textarea.composer-input')?.getClientRects().length);
    for(const win of [pet,chat]){
        const state=await evaluate(win,()=>({
            name:appState.lanlan_name,uid:appChatAvatarState.getIdentity().uid,count:framesSent.length,
            draft:document.querySelector('textarea.composer-input')?.value??''
        }));
        assert.deepEqual(state,{name:identity.lanlan_name,uid:identity.character_uid,count:0,draft:''});
    }
    let instruction=await notify('open');
    for(let count=1;count<=2;count++){
        assert.equal(instruction.number,count);
        await click(chat,'textarea.composer-input');
        await chat.webContents.insertText(instruction.text);
        assert.equal(await evaluate(chat,()=>document.querySelector('textarea.composer-input').value),instruction.text);
        for(const type of ['keyDown','keyUp'])chat.webContents.sendInputEvent({type,keyCode:'Enter'});
        await wait(chat,'sent '+count,n=>framesSent.length>=n,count);
        await delay(220);
        const outcome=await evaluate(chat,text=>({
            frames:framesSent,
            status:reactChatWindowHost.getState().messages.some(m=>m.role==='user'&&m.status==='sent'&&m.blocks.some(b=>b.text===text)),
            cleared:document.querySelector('textarea.composer-input').value===''
        }),instruction.text);
        assert.ok(outcome.cleared&&outcome.status);
        assert.equal(outcome.frames.length,count);
        const frame=outcome.frames[count-1];
        assert.equal(frame.data,instruction.text);assert.equal(frame.action,'stream_data');assert.equal(frame.source,'react-chat-window');
        instruction=await notify('sent',frame);
    }
    assert.equal(instruction.done,true);
}
app.whenReady().then(run).then(()=>finish(),finish);
