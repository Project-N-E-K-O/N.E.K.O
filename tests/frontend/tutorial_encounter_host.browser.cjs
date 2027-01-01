'use strict';

// node tests/frontend/tutorial_encounter_host.browser.cjs
// The standalone test intercepts HTTP and uses a fresh offline browser with synthetic identities.
// Set YUI_STAGE_DIR to the assembled stage directory for a full A+B run.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');
const {observeCurtain,checkCurtain}=require('./tutorial_encounter/curtain.cjs');
const root = path.resolve(__dirname, '../..');
const file = name => path.resolve(root, name);
const languages = ['en','zh-CN','zh-TW','ja','ko','es','pt','ru'];
const defaultOrigin = 'http://127.0.0.1:48911';
const base = '/static/tutorial/encounter/';
const endpoint = '/api/icebreaker/tutorial-theater/';
const hostFile = 'static/tutorial/encounter-host.js';
const selector = '#neko-encounter';
const hostCss = ['css/neko-ui.css','css/neko-avatar-menu.css','tutorial/encounter-host.css','react/neko-chat/neko-chat-window.css'];
const hostAssets = new Set([
    ...hostCss, 'react/neko-chat/assets/Yozai-Medium.ttf', 'assets/ui/refract-day.webp',
    'assets/neko-idle/chat-minimized-yarn-ball-body.png', 'icons/chat_icon.png', 'icons/expand_icon_off_ball.png',
]);
const stageAssets = new Set([
    'libs/live2dcubismcore.min.js', 'libs/live2d.min.js', 'libs/pixi.min.js', 'libs/index.min.js',
    'avatar/avatar-ui-icons.js', 'react/neko-chat/neko-chat-window.iife.js', 'locales/zh-CN.json',
]);
function stageAsset(name, locale) {
    return stageAssets.has(name) || name==='locales/'+locale+'.json'
        || /^yui-lolita\/yui-lolita\.(?:moc3|(?:model3|physics3|cdi3)\.json)$/.test(name)
        || /^yui-lolita\/(?:yui-lolita\.4096\/texture_\d+\.png|expressions\/[\w-]+\.exp3\.json|[\w-]+\.motion3\.json)$/.test(name);
}
const story = '<!doctype html><button id="leave">Leave</button><script>(' + function () {
    const runId = new URL(location.href).searchParams.get('runId');
    window.stageState = { name:'invitation', answer:'one', finishedStory:true, returning:false };
    window.candy = { ready:Promise.resolve(), state:()=>stageState };
    window.reply = patch => parent.postMessage({
        type:'neko:tutorial-curtain',runId,episode:'rain-v1',choice:'a',...patch
    },location.origin);
    document.querySelector('#leave').onclick=()=>reply({type:'neko:tutorial-leave'});
    addEventListener('message', e => {
        if(e.source===parent && e.origin===location.origin && e.data.runId===runId
            && e.data.type==='neko:tutorial-curtain-result')parent.observed.push(e.data.ok);
    });
}.toString() + ')()</script>';

function html(role) {
    return '<!doctype html><html><head><meta charset=utf-8>' +
        hostCss.map(n=>'<link rel="stylesheet" href="/static/'+n+'">').join('') +
        '</head><body '+(role==='chat'?'class="electron-chat-window neko-electron-runtime" data-chat-host-kind="compact"':'')+'>' +
        '<div id="react-chat-window-overlay" hidden><div id="react-chat-window-shell"><div id="react-chat-window-root"></div></div></div>' +
        '<div id="quick" style="width:330px"></div></body></html>';
}

async function mount(context, locale, role='web', packed=false, withAssets=true, bridge=null) {
    assert.ok(languages.includes(locale));
    const page = await context.newPage(), calls=[], issues=[], served=new Set();
    let fail='';
    const origin = bridge?.identity?.origin || defaultOrigin;
    assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
    const identity = bridge?.identity || {lanlan_name:'Example',character_uid:'synthetic-uid',
        tid:'test-terminal',pid:'test-page',csrf:'synthetic',origin};
    const {lanlan_name,character_uid,tid,pid}=identity;
    const names = {lanlan_name,character_uid};
    const catalog = JSON.parse(fs.readFileSync(file('static/locales/'+locale+'.json'),'utf8'));
    page.setDefaultTimeout(7000);
    page.on('pageerror',e=>issues.push(e.message.slice(0,160)));
    page.on('websocket',()=>issues.push('network'));
    page.on('popup',popup=>{issues.push('popup'); void popup.close()});
    await page.route('**/*',async route=>{
        const request=route.request(), u=new URL(request.url()), p=u.pathname;
        if(['blob:','data:','about:'].includes(u.protocol))return route.continue();
        if(u.origin!==origin){issues.push('external request');return route.abort();}
        if(p==='/'||p==='/chat')return route.fulfill({contentType:'text/html',body:html(role)});
        if(p.startsWith('/static/')){
            const name=p.slice('/static/'.length);
            let src;
            if(request.method()==='GET'){
                if(p.startsWith(base)){
                    const asset=p.slice(base.length);
                    if(!packed && asset==='stage.html')
                        return route.fulfill({contentType:'text/html',body:fail==='stage'?'Not available':story});
                    if(packed && (asset==='stage.html' || asset==='voices/'+locale+'.js'))
                        src=path.join(process.env.YUI_STAGE_DIR||file('static/tutorial/encounter'),asset);
                }else if(hostAssets.has(name) || (packed && stageAsset(name,locale))){
                    src=file('static/'+name);
                }
            }
            if(!src || !fs.statSync(src,{throwIfNoEntry:false})?.isFile()){
                issues.push((src?'missing':'unexpected')+' static asset '+p);
                return route.fulfill({status:404,body:''});
            }
            served.add(p);
            return route.fulfill({path:src});
        }
        if(bridge && request.method()==='GET'){
            if(p==='/api/characters/master/avatar')return route.fulfill({status:204,body:''});
            if(p==='/api/audio-message/status')return route.fulfill({json:{available:false}});
            if(p==='/api/avatar-tools')return route.fulfill({json:{tools:[]}});
        }
        if(p.startsWith(endpoint)){
            const action=p.slice(endpoint.length), data=request.postDataJSON();
            calls.push({action,data});
            if(request.method()!=='POST'||request.headers()['x-csrf-token']!==identity.csrf
                ||request.headers().origin!==origin)issues.push('mutation headers');
            // Only the opt-in ASGI fixture has a live loopback receiver. Let
            // Chromium attach its Fetch Metadata headers at the socket layer.
            if(bridge&&request.method()==='POST'&&['begin','finish'].includes(action))
                return route.continue();
            if(fail===action)return route.fulfill({json:{ok:false,reason:'route_busy'}});
            if(fail==='delay')await new Promise(r=>setTimeout(r,280));
            const result=action==='begin'?{ticket:'synthetic-ticket'}:{status:fail==='ack'?'skipped':'pending'};
            return route.fulfill({json:{ok:true,...names,...result}}).catch(()=>{});
        }
        if(request.method()!=='GET')issues.push('unexpected '+request.method()+' '+p);
        return route.fulfill({status:404,json:{}});
    });
    await page.goto(origin+(role==='chat'?'/chat':'/'));
    await page.evaluate(({locale,catalog,role,lanlan_name})=>{
        document.documentElement.lang=locale;
        window.t=key=>key.split('.').reduce((o,k)=>o?.[k],catalog)||key;
        window.lanlan_config={lanlan_name};
        window.__NEKO_MULTI_WINDOW__=role!=='web';
        window.__NEKO_IS_ELECTRON_PET__=role==='pet';
        window.observed=[];
        window.opened=[];
        window.alerts=[];
        window.showStatusToast=label=>alerts.push(label);
    },{locale,catalog,role,lanlan_name});
    const script=name=>page.addScriptTag({path:file('static/'+name)});
    await script('dist/app-shell/neko-'+(role==='chat'?'chat':'pet')+'-shell.iife.js');
    if(bridge)await page.evaluate(()=>window.__NEKO_APP_SHELL__.initDomain('app-state'));
    if(role!=='web')await page.evaluate(()=>window.__NEKO_APP_SHELL__.initDomain('cross-window-bus'));
    if(role!=='pet'){
        await page.evaluate(()=>window.__NEKO_APP_SHELL__.initDomain('chat-host-core'));
        await script('react/neko-chat/neko-chat-window.iife.js');
        await page.evaluate(()=>{
            for (const name of ['chat-host-surface','chat-host-features','chat-host-api'])
                window.__NEKO_APP_SHELL__.initDomain(name);
            const host=window.reactChatWindowHost;
            const open=host.openWindow.bind(host);
            host.openWindow=options=>{opened.push(options);return open(options)};
        });
    }
    await page.evaluate(({lanlan_name,character_uid,tid,pid,csrf})=>{
        const state=window.appState||{};
        window.sentFrames=[];
        Object.assign(state,{lanlan_name,socket:{readyState:1,send:raw=>sentFrames.push(JSON.parse(raw))}});
        if(!window.appState)window.appState=state;
        window.appChatAvatarState={getIdentity:()=>({name:lanlan_name,uid:character_uid,identityEpoch:1})};
        window.nekoTerminalControl={urlQuery:()=>new URLSearchParams({tid,pid}).toString(),actionScope:()=>'initial'};
        window.nekoLocalMutationSecurity={getMutationHeaders:async()=>({'X-CSRF-Token':csrf})};
        window.NekoSettingsStore={get:()=>undefined,isAvailable:()=>false,subscribe:()=>()=>{},
            bindManager(){},settlesLater:()=>false,isPending:()=>false,getDisplayState:()=>({value:false})};
        window.appVolume={voice:{isMuted:()=>true,get:()=>50,subscribe:()=>()=>{}},sfx:{isMuted:()=>false,get:()=>80}};
    },identity);
    if(bridge&&role!=='pet')await bridge.prepare(page);
    if(withAssets)await page.addScriptTag({path:file(hostFile)});
    if(role!=='chat'){
        await script('avatar/avatar-ui-icons.js');
        await script('neko-ui.js');
        await script('avatar/avatar-ui-menu.js');
        await page.evaluate(()=>{
            const popup=document.getElementById('quick');
            NekoAvatarMenu.buildQuickPanel({closePopupById(){popup.hidden=true}},'live2d',popup);
        });
        assert.equal(await page.locator('#quick .nk-quick__tiles > *').count(),3);
        assert.equal(await page.locator('#quick .nk-quick__encounter').count(),withAssets?1:0);
    }
    assert.equal(calls.length,0);
    async function intro(){
        await page.evaluate(()=>{document.getElementById('quick').hidden=false});
        await page.locator('#quick .nk-quick__encounter').click();
        assert.equal(await page.locator(selector+' h2').innerText(),catalog.tutorialEncounter.entry);
        assert.equal(await page.locator(selector+' p').innerText(),catalog.tutorialEncounter.intro);
        assert.equal(await page.locator(selector+' iframe').count(),0);
    }
    async function start(playing=true){
        await intro();
        await page.locator(selector+' .nk-btn--primary').click();
        if(!playing)return;
        await page.locator(selector+'.playing iframe').waitFor({state:'visible',timeout:25000});
        const frame = page.frames().find(f=>f.url().includes(base+'stage.html'));
        const u = new URL(frame.url());
        assert.equal(u.hash,'#15');
        assert.equal(u.searchParams.get('muted'),'1');
        assert.equal(u.searchParams.get('lang'),locale);
        assert.equal(u.searchParams.get('embed'),'1');
        assert.match(u.searchParams.get('runId'),/^[0-9a-f]{32}$/);
        assert.ok(!u.href.includes('synthetic'));
        return frame;
    }
    async function unavailable(){
        await page.waitForFunction(s=>document.querySelector('#neko-encounter p')?.textContent===s,catalog.tutorialEncounter.unavailable);
        await page.locator(selector+' .nk-btn--ghost').click();
        await closed();
    }
    async function closed(){
        await page.locator(selector).waitFor({state:'detached'});
    }
    async function cleanup(){
        assert.deepEqual(issues,[]);
        for(const {action,data} of calls)assert.deepEqual(data,{
            ...names,tid,pid,
            ...(action==='finish'?{choice:data.choice,completed:true,ticket:bridge?.ticket||'synthetic-ticket'}:{})
        });
        await page.close();
    }
    return {page,calls,issues,served,fail:value=>{fail=value},intro,start,closed,cleanup,unavailable};
}

async function success(context,locale,desktop,packed,bridge=null){
    const chat=desktop?await mount(context,locale,'chat',packed,true,bridge):null;
    const host=await mount(context,locale,desktop?'pet':'web',packed,true,bridge);
    const target=chat?.page||host.page;
    const draft=(packed?desktop:['en','zh-CN'].includes(locale))?'An unfinished chat draft':'';
    const currentIdentity=page=>page.evaluate(()=>({name:appState.lanlan_name,avatar:appChatAvatarState.getIdentity()}));
    const owner=await currentIdentity(target);
    if(draft){
        await target.evaluate(async()=>{
            await reactChatWindowHost.openWindow({source:'user',desiredCompactState:'input'});
            opened.length=0;
        });
        await target.locator('textarea.composer-input').first().fill(draft);
    }
    const f=await host.start();
    if(packed){
        const tap=async id=>f.locator(id).click({timeout:12000});
        await tap('#begin');
        const wait=want=>f.waitForFunction(w=>candy.state().want===w&&candy.state().hit,want,{timeout:48000});
        await wait('answer');
        // A standalone demo with inline assets must not pass as the application build.
        for(const asset of [base+'voices/'+locale+'.js','/static/yui-lolita/yui-lolita.moc3',
            '/static/react/neko-chat/neko-chat-window.iife.js','/static/locales/'+locale+'.json'])
            assert.ok(host.served.has(asset),'Missing application request '+asset);
        const options=f.frameLocator('#iceHost iframe:not([inert])').locator('.composer-choice-option');
        await options.nth(desktop?1:0).click();
        const trace=await host.page.evaluate(observeCurtain);
        const gapMs=checkCurtain(trace,desktop?'two':'one');
        await wait('guide');
        assert.deepEqual(host.calls.map(c=>c.action),['begin']);
        if(bridge)await bridge.beforeReturn(target,gapMs);
        if(desktop){
            await tap('#next');
            await f.waitForFunction(seq=>{
                const s=candy.state();
                return s.id===1512&&s.voice===1512&&s.seq===seq+1;
            },trace.invite.seq);
            await wait('enter');
            const theater=f.frameLocator('#panelHost iframe');
            await theater.locator('.theater-market-enter').click();
            await wait('story');
            await theater.locator('[data-story-id="story_ccc0763441e3"]').click();
            await wait('close');
            await theater.locator('[data-neko-window-control="close"]').click();
            await f.waitForFunction(()=>candy.state().name==='end');
        }
        assert.deepEqual(host.calls.map(c=>c.action),['begin']);
        assert.equal(await target.evaluate(()=>sentFrames.length),0);
        await tap(desktop?'#returnToChat':'#carry');
    }else{
        await f.evaluate(b=>{
            if(b)Object.assign(stageState,{answer:'two',name:'end'});
            stageState.returning=true;
            const payload={choice:b?'b':'a'};
            reply(payload);reply(payload);
        },desktop);
    }
    await host.closed();
    // The complete app-chat-adapter may have performed its normal auto-open
    // at startup. Only a user open counts as returning from this stage.
    await target.waitForFunction(()=>opened.some(intent=>intent.source==='user'));
    await target.locator('#react-chat-window-root textarea.composer-input').first().waitFor({state:'visible'});
    assert.deepEqual(await target.evaluate(()=>opened.filter(intent=>intent.source!=='auto')),
        [{source:'user',requireExpanded:true,desiredCompactState:'input'}]);
    assert.equal(await target.locator('textarea.composer-input').first().inputValue(),draft);
    assert.deepEqual(host.calls.map(c=>c.action),['begin','finish']);
    assert.equal(host.calls[1].data.choice,desktop?'b':'a');
    assert.deepEqual(await currentIdentity(target),owner);
    assert.equal(await target.evaluate(()=>sentFrames.length),0);
    if(desktop)assert.equal(await host.page.evaluate(()=>sentFrames.length),0);
    if(bridge){
        if(draft)await target.locator('textarea.composer-input').first().clear();
        await bridge.verify(target,host.calls[1].data.choice);
    }
    if(!packed)assert.deepEqual(await host.page.evaluate(()=>observed),[true]);
    if(chat)await chat.cleanup();
    await host.cleanup();
    console.log(locale,desktop?'desktop':'web',packed?'packaged':'simulated','OK');
}

async function guards(context){
    const no=await mount(context,'en','web',false,false);
    assert.equal(await no.page.evaluate(()=>!!window.NekoTutorialEncounter),false);
    await no.cleanup();
    const host=await mount(context,'en');
    const {page,calls}=host;
    await host.intro();await page.keyboard.press('Escape');await host.closed();
    assert.equal(calls.length,0);
    const f=await host.start();
    const runId=new URL(f.url()).searchParams.get('runId');
    await f.evaluate(()=>stageState.returning=true);
    await page.evaluate(id=>{
        const w=document.querySelector('#neko-encounter iframe').contentWindow;
        const data={type:'neko:tutorial-curtain',choice:'a',episode:'rain-v1',runId:id};
        for(const [source,origin] of [[w,'null'],[w,'https://other.invalid'],[window,location.origin]]){
            dispatchEvent(new MessageEvent('message',{source,origin,data}));
        }
    },runId);
    await f.evaluate(async()=>{
        // Wait until the host has handled each message before changing state.
        async function attempt(state,patch) {
            Object.assign(stageState,state);
            await new Promise(resolve=>{
                const observed=e=>{
                    if(e.source!==window||e.data?.type!=='neko:tutorial-curtain')return;
                    parent.removeEventListener('message',observed);
                    resolve();
                };
                parent.addEventListener('message',observed);
                reply(patch);
            });
        }
        await attempt({},{runId:'wrong'});
        await attempt({},{choice:'b'});
        await attempt({},{episode:'other'});
        await attempt({},{choice:'unexpected'});
        await attempt({finishedStory:false},{});
        await attempt({finishedStory:true,returning:false},{});
        await attempt({name:'end',answer:'two'},{choice:'b'});
        await attempt({name:'line-1510',answer:'one',returning:true},{});
        await attempt({name:'line-1511'},{});
        await attempt({name:'invitation',paused:true},{});
        await attempt({paused:false,continued:true},{});
    });
    assert.deepEqual(calls.map(c=>c.action),['begin']);
    await f.locator('#leave').click();await host.closed();
    for(const fault of ['stage','begin','finish','ack','switch','socket','readonly','cancel']){
        host.fail(fault==='cancel'?'delay':fault);
        const frame=await host.start(!['stage','begin','cancel'].includes(fault));
        if(fault==='cancel'){
            await page.locator(selector+' .nk-btn--ghost').click();
            await page.waitForTimeout(320);await host.closed();
            assert.equal(await page.locator(selector+' iframe').count(),0);
            continue;
        }
        if(frame){
            if(fault==='switch')await page.evaluate(()=>{appState._switchAttemptCounter=1});
            if(fault==='socket')await page.evaluate(()=>{appState.socket={readyState:1}});
            if(fault==='readonly')await page.evaluate(()=>{nekoTerminalControl.isReadonly=()=>true});
            await frame.evaluate(()=>{stageState.returning=true;reply({})});
        }
        await host.unavailable();
        await page.evaluate(()=>{nekoTerminalControl.isReadonly=()=>false});
    }
    assert.equal(calls.filter(c=>c.action==='finish').length,2);
    assert.deepEqual(await page.evaluate(()=>opened),[]);
    assert.equal(await page.evaluate(()=>sentFrames.length),0);
    await host.cleanup();
    const blank=await context.newPage();
    await blank.goto(pathToFileURL(file(hostFile)).href);
    await blank.addScriptTag({path:file(hostFile)});
    assert.equal(await blank.evaluate(()=>!!window.NekoTutorialEncounter),false);
    await blank.close();
    console.log('Opt-in, inactive host, message, failure, identity and cancellation guards OK');
}

module.exports={mount,success};
if(require.main===module)(async()=>{
    const browser=await chromium.launch({channel:'chromium',headless:true,chromiumSandbox:true,args:[
        '--disable-background-networking','--mute-audio']});
    try{
        const context=await browser.newContext({viewport:{width:1360,height:790},offline:true,permissions:[],serviceWorkers:'block'});
        if(process.env.YUI_STAGE_DIR){
            const run=process.argv.length>2?process.argv.slice(2):['zh-CN','en'];
            assert.ok(run.every(lang=>languages.includes(lang)));
            for(let i=0;i<run.length;i++)await success(context,run[i],i%2===1,true);
        }else{
            await guards(context);
            for(let i=0;i<languages.length;i++)await success(context,languages[i],i%2===1,false);
        }
        await context.close();
    }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
