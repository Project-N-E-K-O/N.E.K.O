'use strict';
const { app, BrowserWindow, WebContentsView, View, ipcMain, screen: displays, session } = require('electron');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { setTimeout: delay } = require('node:timers/promises');
const config = JSON.parse(process.env.YUI15_RUN);
const { profile, origin, out, pc } = config;
const from = name => require(path.join(pc,'src',name));
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
for (const key of ['userData','sessionData','crashDumps','appData']) app.setPath(key,profile);
app.setAppLogsPath(profile);
const report = {version:process.versions.electron,day:config.day,preset:config.preset,external:0,windows:[],errors:[],phases:[]};
// The PC host asks Electron for the cursor before consulting the fixture's
// point provider. Expose display geometry only, with a local pointer even
// before the first hover. No system pointer or screen pixels are forwarded.
let cursor;
report.syntheticCursorReads = 0;
const screen = Object.assign(new EventEmitter(), {
    getAllDisplays: () => displays.getAllDisplays(),
    getPrimaryDisplay: () => displays.getPrimaryDisplay(),
    getDisplayMatching: rect => displays.getDisplayMatching(rect),
    getDisplayNearestPoint: point => displays.getDisplayNearestPoint(point),
    getCursorScreenPoint() {
        report.syntheticCursorReads++;
        return cursor ? {x:cursor.x,y:cursor.y} : {x:-1,y:-1};
    },
});
// Keep core IPC dispatch intact, without polling Win32 mouse buttons.
const desktopIpc = {
    on: ipcMain.on.bind(ipcMain),
    listenerCount: ipcMain.listenerCount.bind(ipcMain),
    removeListener: ipcMain.removeListener.bind(ipcMain),
    handle(channel, handler) {
        if (channel !== 'get-cursor-point') return ipcMain.handle(channel,handler);
        return ipcMain.handle(channel,(event,options) => handler(event,{...options,includeMouseButtonState:false}));
    },
};
const sha = file=>require('node:crypto').createHash('sha256').update(fs.readFileSync(file)).digest('hex');
report.hashes = Object.fromEntries(['templates/index.html','templates/chat.html','static/tutorial/yui15/chat.js',
    'static/dist/app-shell/neko-pet-shell.iife.js','static/dist/app-shell/neko-chat-shell.iife.js',
    'static/react/neko-chat/neko-chat-window.iife.js'].map(f=>[f,sha(path.join(config.root,f))]));
report.pc = Object.fromEntries(['ipc-router.js','preload/entries/pet.js','preload/entries/compact-chat.js',
    'main/tutorial/tutorial-overlay-relay.js','main/tutorial/tutorial-chat-surface-takeover.js']
    .map(f=>[f,sha(path.join(pc,'src',f))]));
const windows = {};
const evaluate = (win, fn, ...args) => win.webContents.executeJavaScript('('+fn+')(...'+JSON.stringify(args)+')');
async function wait(win, label, fn, ...args) {
    report.phases.push(label);
    console.log(label);
    const deadline = Date.now()+20000;
    while (Date.now()<deadline) {
        const value = await evaluate(win,fn,...args);
        if (value) return value;
        await delay(100);
    }
    throw Error('Timed out: '+label);
}
let pointer, sameWindowChatHost;
function installHostedChat(pet) {
    // Nothing is ever shown to the OS. For the production host's visibility
    // gate use the offscreen presenter's actual paint activity.
    const wc=pet.webContents;
    assert.ok(wc.isOffscreen());
    const osVisible=pet.isVisible.bind(pet);
    let painted=false;
    wc.once('paint',()=>{painted=true;});
    const presented=()=>painted && !wc.isDestroyed() && wc.isPainting();
    Object.defineProperty(pet,'isVisible',{value:presented,configurable:true});
    const hosting=from('main/chat/same-window-chat-host');
    const host=hosting.installSameWindowChatHost({
        screen,WebContentsView,ContainerView:View,readPrimaryButtonDown:()=>null,
    });
    assert.ok(host.enabled,'PC same-window mode is unavailable on this platform');
    host.stopCreatingHostWindows();
    assert.ok(host.attachPet(pet));
    report.hosted = {fullView:host.fullView, input:host.inputMethod,
        get osVisible(){return !pet.isDestroyed() && osVisible();},
        get presented(){return presented();}};
    return host;
}
function hostHit(point) {
    const host=windows.chat.getHostWindow();
    const decision=sameWindowChatHost.getInputArbiter().getAppliedDecision(host);
    return {parent:host?.id, ignored:decision?.ignore, source:decision?.source, chatHit:decision?.chatHit,
        visible:windows.chat.isVisible(), input:windows.chat.isInputActive(),
        contains:sameWindowChatHost.isPointInChatInput(point),
        page:windows.chat.getContentBounds(),shape:windows.chat.getBounds()};
}
async function hover(win,x,y,label='point') {
    // OSR does not propagate overlap between windows. Give both renderers the
    // same physical sample, without moving the user's real desktop pointer.
    const other=win===windows.pet ? windows.chat : win===windows.chat ? windows.pet : null;
    for (const dx of [-14,-9,-3,0]) {
        const point=pointer.at(win,x+dx,y);
        if(other && !other.isDestroyed()){
            const b=other.getContentBounds();
            const ox=point.x-b.x, oy=point.y-b.y;
            if(ox>=0 && oy>=0 && ox<b.width && oy<b.height) {
                other.webContents.sendInputEvent({type:'mouseMove',x:ox,y:oy});
            }
        }
        win.webContents.sendInputEvent({type:'mouseMove',x:x+dx,y});
        await delay(48);
    }
    await delay(320);
    for(let i=0;i<10 && pointer.ignored(win)===true;i++) await delay(100);
    const ignored=pointer.ignored(win);
    const host=sameWindowChatHost?.isSurface(win) ? hostHit(cursor) : undefined;
    (report.input ||= []).push({label,window:win.id,x,y,host,ignored:ignored??null});
    return ignored!==true;
}
async function click(win, selector) {
    const p = await wait(win,selector,sel=>{
        const el=document.querySelector(sel);
        if (!el || el.disabled || !el.getClientRects().length) return;
        const r=el.getBoundingClientRect(),x=Math.round(r.x+r.width/2),y=Math.round(r.y+r.height/2);
        return el.contains(document.elementFromPoint(x,y)) && {x,y};
    }, selector);
    await hover(win,p.x,p.y,selector);
    for(const type of ['mouseDown','mouseUp']) {
        win.webContents.sendInputEvent({type,...p,button:'left',clickCount:1});
        await delay(55);
    }
}
const routes = new Set(['/memory_browser','/character_card_manager','/model_manager','/card_maker',
    '/settings_window','/theater','/agenthud','/avatar_tool_editor','/drawing_guess_demo','/voice_identity']);
function configureWindow(win) {
    const wc=win.webContents;
    report.windows.push(win.id);
    // Electron guest WebContents can inherit throttling despite the option.
    // Keep hidden test windows painting at their normal rate, even after load.
    const paint = () => {
        if (!wc.isDestroyed() && wc.backgroundThrottling) wc.setBackgroundThrottling(false);
    };
    paint();
    wc.on('did-finish-load',paint);
    wc.setFrameRate(30);
    wc.on('paint',(_event,_dirty,bitmap)=>{
        if (sameWindowChatHost?.isSurface(win) && !bitmap.isEmpty()) {
            report.hosted.bitmap=bitmap.getSize();
        }
    });
    wc.on('preload-error',(_,file,error)=>{report.errors.push([path.basename(file),error.message]); console.error(error.stack);});
    wc.on('render-process-gone',(_,d)=>finish(Error('renderer '+d.reason)));
    wc.setWindowOpenHandler(({url,features,...details})=>{
        const to = new URL(url);
        if (to.origin!==origin || !routes.has(to.pathname)) return {action:'deny'};
        const policy = from('main/windows/manager-window-policy').getManagerWindowOpenPolicy(url,screen,features,win,details);
        // Chromium's default guest WebContents can have a 0x0 view under OSR.
        // Construct the native guest explicitly, retaining Electron's opener options.
        const bounds={width:1200,height:800,...policy?.browserWindowOptions};
        return {action:'allow',createWindow(options) {
            const child=new BrowserWindow({...options,...bounds,useContentSize:true,show:false,skipTaskbar:true,
                webPreferences:{...options.webPreferences,offscreen:true,contextIsolation:true,
                    nodeIntegration:false,sandbox:true,backgroundThrottling:false}});
            configureWindow(child);
            return child.webContents;
        }};
    });
}
function create(key,width,height,desktop) {
    // The two source preloads use CommonJS imports and install their bridges on
    // the page's own window. Match the PC host; never enable page Node access.
    let bounds = {};
    if (key==='pet') {
        if (desktop) bounds = desktop.getPetStartupBounds();
        else if (config.monitor) bounds = screen.getPrimaryDisplay().bounds;
    } else if (key==='full-chat' && desktop) {
        bounds = desktop.computeFullChatBounds();
    }
    // Match the fresh standalone PC carrier, before the first model bounds arrive.
    if(key==='compact-chat'){
        const {x,y,height:room}=screen.getPrimaryDisplay().workArea;
        Object.assign(bounds,{x,y:Math.max(y,y+room-600-320),width:440,height:600,resizable:false,thickFrame:false,
            fullscreenable:false,hasShadow:false});
    }
    if (key==='compact-chat' && sameWindowChatHost) {
        const {x,y,width,height} = bounds;
        const surface = sameWindowChatHost.createSurface({
            initialBounds:{x,y,width,height},
            webPreferences:{offscreen:true,backgroundThrottling:false,contextIsolation:false,
                sandbox:false,nodeIntegration:false,webSecurity:true,
                preload:path.join(pc,'src/preload/entries/compact-chat.js')},
        });
        surface.setMinimumSize(320,280);
        configureWindow(surface);
        surface.webContents.once('did-finish-load',()=>surface.showInactive());
        return surface;
    }
    const win = new BrowserWindow({ width,height,...bounds,useContentSize:true,show:false,
        skipTaskbar:true,frame:false,transparent:true,backgroundColor:'#00000000',
        webPreferences:{ offscreen:true,backgroundThrottling:false,contextIsolation:false,
            ...(key==='full-chat'?{partition:'qa-full-chat'}:{}),
            sandbox:false,nodeIntegration:false,webSecurity:true,
            preload:path.join(pc,'src/preload/entries',key+'.js') } });
    if (key==='pet' && desktop) {
        desktop.schedulePetBoundsRepair(win,bounds,()=>{});
        report.desktop = { target:bounds, initial:win.getBounds() };
    }
    configureWindow(win);
    return win;
}
async function inspect(win) {
    return evaluate(win,()=>({
        hosted:document.body?.classList.contains('neko-same-window-chat'),
        viewport:{width:innerWidth,height:innerHeight,scale:devicePixelRatio},
        path:location.pathname,desktop:window.__NEKO_IS_ELECTRON_PET__ || document.body?.classList.contains('neko-electron-runtime'),
        role:document.body?.dataset.chatHostKind, shell:!!window.__NEKO_APP_SHELL__,
        identity:!!window.appChatAvatarState?.getIdentity?.()?.uid,
        bus:window.nekoCrossWindowBus?.getTransportMode?.(), socket:window.appState?.socket?.readyState,
        model:!!window.live2dManager?.currentModel, guide:!!window.NekoYui15Schedule,
        visible:document.getElementById('react-chat-window-overlay')?.hidden===false,
        surface:window.reactChatWindowHost?.getChatSurfaceMode?.(),
        step:document.getElementById('yui15-guide')?.dataset?.step,
        line:document.getElementById('yui15-guide')?.dataset?.line,
        practice:document.querySelector('[data-yui15-step]')?.dataset.yui15Step,
        composer:!!document.querySelector('textarea.composer-input')?.getClientRects().length,
        host:!!window.reactChatWindowHost, authority:window.reactChatWindowHost?.getShellState?.()?.authoritativeSnapshotActive
    }));
}
let done=false;
async function finish(error) {
    if(done)return;
    done=true;
    const independent=Object.values(windows);
    if(error) {
        report.error=String(error.message).slice(0,300);
        console.error(error.stack);
        for(const [key,win] of Object.entries(windows)) {
            if (win.isDestroyed()) continue;
            try {
                console.log(key, await inspect(win));
                fs.writeFileSync(path.join(out,key+'-failure.png'),(await win.webContents.capturePage()).toPNG());
            }catch{}
        }
    }
    if (report.hosted) report.hosted={...report.hosted};
    report.pass=!error&&!report.external&&!report.errors.length&&independent.length>=2;
    if (sameWindowChatHost) {
        if (windows.chat && !windows.chat.isDestroyed()) windows.chat.destroy();
        sameWindowChatHost.dispose();
    }
    for (const win of BrowserWindow.getAllWindows()) if(!win.isDestroyed())win.destroy();
    report.remaining=BrowserWindow.getAllWindows().length;
    fs.writeFileSync(path.join(out,'report.json'),JSON.stringify(report,null,2));
    console.log('native QA',report.pass,report.external,report.errors.length);
    app.exit(report.pass?0:1);
}
function secure(ses) {
    ses.setPermissionCheckHandler(()=>false);
    ses.setPermissionRequestHandler((_w,_p,cb)=>cb(false));
    ses.webRequest.onBeforeRequest((d,cb)=>{
        const local=d.url.startsWith(origin+'/') || d.url.startsWith(origin.replace('http:','ws:')+'/') ||
            /^(?:data|blob|about):/.test(d.url);
        if(!local)report.external++;
        cb({cancel:!local});
    });
}
async function run() {
    secure(session.defaultSession);
    const full = config.preset === 'full';
    if (full) secure(session.fromPartition('qa-full-chat'));
    // Use PC's startup and repair policy with a fresh synthetic position store.
    const desktop = config.desktop && from('window-manager/display-bounds-and-clamp')
        .createDisplayBoundsAndClamp({screen,loadWindowPositions:()=>({})});
    const pet=windows.pet=create('pet',1360,790,desktop);
    if(config.sameWindow) sameWindowChatHost=installHostedChat(pet);
    function wireChat(win) {
        win.webContents.on('dom-ready',()=>pet.webContents.send('neko:ws-trigger-ready-recheck'));
        return win;
    }
    function createInitialChat() {
        if (full) return windows.fullChat=wireChat(create('full-chat',1000,730,desktop));
        return windows.chat=wireChat(create('compact-chat',1000,730));
    }
    let first=sameWindowChatHost ? null : createInitialChat();
    const ctx={...config,pet,get chat(){return windows.chat;},windows,app,BrowserWindow,screen,ipcMain:desktopIpc,from,delay,sameWindowChatHost,
        evaluate,wait,click,hover,inspect,report,getMainWindow:()=>pet,log:()=>{},
        ensureCompact(){
            if(!windows.chat){
                report.createdOnDemand=true;
                const win=windows.chat=wireChat(create('compact-chat',1000,730));
                from('main/windows/window-surface-registry').setKind(win,'reactChat');
                win.loadURL(origin+'/chat').catch(finish);
            }
            return windows.chat;
        }};
    await require('./desktop.cjs')(ctx);
    ctx.ipcMain=ipcMain;
    pointer=ctx.pointer;
    const { at, resetPoint, ignored } = pointer;
    if (sameWindowChatHost) {
        // The hosted view does not own a native mouse-ignore flag. Require a
        // hit in the PC's exact, clipped view region *and* an active host.
        pointer.ignored = win => {
            if (sameWindowChatHost.isSurface(win)) {
                if (!cursor || !sameWindowChatHost.isPointInChatInput(cursor)) return true;
                win=win.getHostWindow();
            }
            // _ignoreStateByWindow tracks the pet's request, before the shared
            // host adds the view's hit ticket. Read the committed native result.
            if (win===pet) return sameWindowChatHost.getInputArbiter().getAppliedDecision(win)?.ignore;
            return ignored(win);
        };
    }
    pointer.at = (...args) => {
        cursor = at(...args);
        return cursor;
    };
    pointer.resetPoint = () => {
        cursor = null;
        resetPoint();
    };
    const firstURL=origin+(full?'/chat_full':'/chat');
    if (sameWindowChatHost) {
        // Mirror PC's storage gate: release the initial chat only after the
        // pet document has finished loading and the loopback service is ready.
        const [,status]=await Promise.all([
            pet.loadURL(origin+'/'),
            fetch(origin+'/api/system/status').then(res=>res.json()),
        ]);
        assert.equal(status.ready,true);
        report.hosted.startup='pet-loaded-storage-ready';
        first=createInitialChat();
        ctx.bindInitialChat(first);
        await first.loadURL(firstURL);
    } else {
        await Promise.all([pet.loadURL(origin+'/'),first.loadURL(firstURL)]);
    }
    assert.notEqual(pet.webContents.getOSProcessId(),first.webContents.getOSProcessId());
    await Promise.all([pet,first].map((win,i)=>wait(win,i?'chat IPC':'pet IPC',()=>
        window.nekoCrossWindowBus?.getTransportMode?.()==='electron-ipc')));
    report.start=[await inspect(pet),await inspect(first)];
    if (desktop) report.desktop.loaded = pet.getBounds();
    console.log('loaded',report.start);
    const stop=config.record && await require(config.record)(ctx);
    try {
        const scenario=require(config.scenario);
        report.result=await scenario(ctx);
        if(config.after) report.after=await require(config.after)(ctx);
    } finally { if(typeof stop==='function')await stop(); }
    report.final=await Promise.all(Object.values(windows).map(inspect));
    if (desktop) report.desktop.final = pet.getBounds();
    if (sameWindowChatHost && (windows.chat || !full)) {
        const chat=windows.chat;
        assert.ok(chat && sameWindowChatHost.isSurfaceWebContents(chat.webContents));
        assert.ok(chat.getHostWindow()===pet,'Expected chat to be attached to the pet');
        assert.ok(await evaluate(chat,()=>document.body.classList.contains('neko-same-window-chat')));
        assert.equal(report.hosted.osVisible,false);
        assert.equal(report.hosted.presented,true);
        assert.equal(BrowserWindow.getAllWindows().some(win=>win.webContents===chat.webContents),false);
        const layers=pet.contentView.children;
        const container=layers.find(v=>v.children?.some(child=>child.webContents===chat.webContents));
        const view=(container?.children || layers).find(child=>child.webContents===chat.webContents);
        assert.ok(view instanceof WebContentsView,'Expected a native child view');
        Object.assign(report.hosted,{parent:pet.id,id:chat.id,shape:chat.getBounds(),
            container:container?.getBounds(),view:view.getBounds(),
            geometry:chat.getProtocolGeometry(),page:chat.getContentBounds()});
    }
    if(config.measure){
        report.traffic=await (await fetch(origin+'/qa/traffic')).json();
        if(!config.after) assert.equal(report.traffic.stream_data,0,'Exercise sent a real text turn');
    }
}
app.on('window-all-closed',()=>{});
app.whenReady().then(run).then(()=>finish(),finish);
