'use strict';

// node tests/frontend/tutorial_encounter/finale.cjs
// Set YUI_STAGE_DIR to exercise the actual packaged player instead of synthetic stage messages.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');
const { mount } = require('../tutorial_encounter_host.browser.cjs');
const { observeCurtain, checkCurtain } = require('./curtain.cjs');
const root = path.resolve(__dirname,'../../..');
const all = ['zh-CN','en','zh-TW','ja','ko','es','pt','ru'];
const packed = !!process.env.YUI_STAGE_DIR;
const box = '#neko-encounter';
let sequence = 0;

for (const lang of all) {
    const ui = require('../../../static/locales/'+lang+'.json').tutorialEncounter;
    for (const key of ['selectorTitle','selectorHint','selectorFailed','selectorBack','selectorOpen'])
        assert.ok(ui[key]?.trim(), lang+' missing tutorialEncounter.'+key);
}

async function prepare(host) {
    // Use the same production selector launcher as the settings arrow.
    // Stop at the named-window boundary. Never open or start a real session.
    const { page } = host;
    await page.evaluate(() => {
        window.NekoYui15 = window.NekoYui15Schedule = { active:true };
        window.proactiveTheaterInviteEnabled = false;
        window.selections = [];
        window.openOrFocusWindow = (url, name) => {
            selections.push({url,name});
            return window.blockPopup ? null : {};
        };
    });
    for (const name of ['theater_transport','theater_market'])
        await page.addScriptTag({path:path.join(root,'static/js/'+name+'.js')});
}

async function begin(host,lang,muted=true) {
    const runId = 'day-15-'+(++sequence);
    await host.page.evaluate(args => {
        window.stopFinale = new AbortController();
        window.outcome = NekoTutorialEncounter.playFinale({...args, signal:stopFinale.signal});
    },{runId,lang,muted});
    await host.page.locator(box+'.playing iframe').waitFor({state:'visible',timeout:30000});
    const f = host.page.frames().find(f=>f.url().includes('/tutorial/encounter/stage.html'));
    const url = new URL(f.url());
    assert.equal(url.hash,'#15');
    assert.deepEqual(Object.fromEntries(url.searchParams),{lang,runId,muted:'1',embed:'1',finale:'1'});
    return f;
}

async function result(host,status,chat=false) {
    await host.closed();
    assert.deepEqual(await host.page.evaluate(()=>outcome),chat?{status,chat}:{status});
    assert.equal(await host.page.evaluate(()=>sentFrames.length),0);
}

async function selector(frame,patch={}) {
    await frame.evaluate(patch=>{
        Object.assign(stageState,{done:true,name:'end',finishedStory:true,answer:'two'},patch);
        reply({type:'neko:tutorial-selector'});
    },patch);
}

async function route(context,lang,desktop) {
    const chat = desktop ? await mount(context,lang,'chat',packed) : null;
    const host = await mount(context,lang,desktop?'pet':'web',packed);
    await prepare(host);
    const target = chat?.page || host.page;
    const draft = 'Unsent draft '+lang;
    await target.evaluate(async()=>{
        await reactChatWindowHost.openWindow({source:'user',desiredCompactState:'input'});
        opened.length=0;
    });
    await target.locator('textarea.composer-input').first().fill(draft);
    const f = await begin(host,lang,false);
    if (packed) {
        await f.locator('#begin').click();
        await f.waitForFunction(()=>candy.state().want==='answer'&&candy.state().hit,null,{timeout:48000});
        await f.frameLocator('#iceHost iframe:not([inert])').locator('.composer-choice-option').nth(+desktop).click();
        checkCurtain(await host.page.evaluate(observeCurtain), desktop?'two':'one');
        assert.equal(await f.locator('#panelHost iframe').count(),0);
    }
    assert.equal(await host.page.evaluate(()=>selections.length),0);
    if (desktop) {
        if (packed) {
            await f.locator('#next').click();
            await f.waitForFunction(()=>candy.state().voice===1512);
            assert.equal(await host.page.evaluate(()=>selections.length),0);
            await f.waitForFunction(()=>candy.state().done,null,{timeout:20000});
        } else {
            await selector(f);
            await selector(f);
        }
        await host.page.waitForFunction(()=>selections.length>0);
        assert.deepEqual(await host.page.evaluate(()=>selections),[{url:'/theater',name:'neko_theater'}]);
        assert.equal(await host.page.evaluate(()=>proactiveTheaterInviteEnabled),false);
    }
    assert.deepEqual(host.calls.map(c=>c.action),['begin']);
    assert.equal(await target.evaluate(()=>opened.length),0);
    if (packed) await f.locator(desktop?'#returnToChat':'#carry').click();
    else await f.evaluate(b=>{
        stageState.returning=true;
        reply({choice:b?'b':'a'});
        reply({choice:b?'b':'a'});
    },desktop);
    await result(host,'completed',true);
    await target.waitForFunction(()=>opened.some(x=>x.source==='user'));
    assert.equal(await target.locator('textarea.composer-input').first().inputValue(),draft);
    assert.equal(await target.evaluate(()=>sentFrames.length),0);
    assert.deepEqual(host.calls.map(c=>c.action),['begin','finish']);
    assert.equal(host.calls[1].data.choice,desktop?'b':'a');
    if (chat) await chat.cleanup();
    await host.cleanup();
    console.log(lang,desktop?'selector and desktop chat':'direct web chat','OK');
}

// On PC the authoritative shell can acknowledge expansion while the React
// component is still showing only the compact capsule. Keep its real renderer.
async function desktopAuthority(context) {
    const chat = await mount(context,'en','chat');
    const pet = await mount(context,'en','pet');
    await prepare(pet);
    await chat.page.evaluate(async()=>{
        const host=window.reactChatWindowHost;
        host.setChatSurfaceMode('compact');
        const open=host.openWindow.bind(host);
        host.openWindow=async options=>{
            const result=await open({...options,desiredCompactState:undefined});
            host.setCompactChatState('default');
            const promise=new Promise(resolve=>{window.acceptCompact=resolve;});
            return {...result,opened:true,promise};
        };
    });
    await pet.page.evaluate(()=>{
        window.receipts=[];
        window.nekoCrossWindowBus.subscribe('interpage',message=>{
            if (message.payload?.action==='tutorial_encounter_chat_ready') receipts.push(message.payload.opened);
        });
    });
    const input=chat.page.locator('#react-chat-window-root textarea.composer-input');
    for (const mode of ['rejected','interrupted','accepted']) {
        const f=await begin(pet,'en');
        assert.ok(await pet.page.locator(box+'.dialog-overlay:modal').isVisible());
        await f.evaluate(()=>{stageState.returning=true; reply({choice:'a'});});
        await result(pet,'completed',true);
        await chat.page.waitForFunction(()=>!!window.acceptCompact);
        await input.waitFor({state:'hidden'});
        const index=await pet.page.evaluate(()=>receipts.length);
        await chat.page.evaluate(mode=>{
            if(mode==='interrupted')appState.isRecording=true;
            acceptCompact({accepted:mode!=='rejected'});
            delete window.acceptCompact;
        },mode);
        await pet.page.waitForFunction(n=>receipts.length>n,index,{timeout:4500});
        const ok=mode==='accepted';
        assert.equal(await pet.page.evaluate(()=>receipts.at(-1)),ok);
        assert.equal(await input.isVisible(),ok);
        if(ok)assert.ok(await input.evaluate(el=>el===document.activeElement));
        await chat.page.evaluate(()=>{appState.isRecording=false;});
        assert.equal(await chat.page.evaluate(()=>sentFrames.length),0);
    }
    await chat.cleanup();
    await pet.cleanup();
    console.log('Native compact acceptance, interruption and real input focus OK');
}

async function guards(context) {
    const h = await mount(context,'zh-CN');
    const {page} = h;
    await prepare(h);
    await page.evaluate(()=>NekoTutorialEncounter.open());
    assert.equal(await page.locator(box).count(),0);
    for (const key of ['isInTutorial','isNekoHomeTutorialPending','readonly','aborted']) {
        const outcome = await page.evaluate(async k=>{
            const ac=new AbortController();
            if(k==='aborted')ac.abort();
            if(k==='readonly')nekoTerminalControl.isReadonly=()=>true;
            else window[k]=true;
            const answer=await NekoTutorialEncounter.playFinale({signal:ac.signal});
            if(k==='readonly')delete nekoTerminalControl.isReadonly;
            else delete window[k];
            return answer;
        },key);
        assert.deepEqual(outcome,{status:'cancelled'});
    }
    assert.equal(h.calls.length,0);
    const early = await begin(h,'ja');
    assert.deepEqual(await page.evaluate(()=>NekoTutorialEncounter.playFinale()),{status:'cancelled'});
    await early.evaluate(()=>Object.assign(stageState,{name:'line-1510',finishedStory:false}));
    await early.locator('#leave').click();
    await result(h,'skipped');
    await begin(h,'zh-CN');
    await page.evaluate(()=>stopFinale.abort());
    await result(h,'cancelled');
    await begin(h,'zh-CN');
    await page.locator(box+' .encounter-close').click();
    await result(h,'completed');

    const locked = await begin(h,'zh-CN');
    await page.evaluate(()=>{nekoTerminalControl.isReadonly=()=>true});
    await selector(locked);
    await result(h,'cancelled');
    await page.evaluate(()=>{delete nekoTerminalControl.isReadonly; window.blockPopup=true});
    const f = await begin(h,'zh-CN');
    await selector(f,{name:'line-1512',done:false});
    await selector(f,{voice:1512});
    await f.evaluate(()=>{
        stageState.voice=0;
        reply({type:'neko:tutorial-selector',episode:'other'});
        reply({type:'neko:tutorial-selector',runId:'stale'});
    });
    await selector(f,{paused:true});
    await selector(f,{paused:false,returning:true});
    await selector(f,{returning:false});
    const retry = page.locator(box+'.selector-retry');
    await retry.waitFor({state:'visible'});
    assert.equal(await page.evaluate(()=>selections.length),1);
    const ui=require('../../../static/locales/zh-CN.json').tutorialEncounter;
    assert.equal(await retry.locator('h2').innerText(),ui.selectorTitle);
    assert.equal(await retry.locator('.nk-btn--ghost').innerText(),ui.selectorBack);
    assert.equal(await retry.locator('.nk-btn--primary').innerText(),ui.selectorOpen);
    await page.evaluate(()=>{window.blockPopup=false});
    await retry.locator('.nk-btn--primary').click();
    await retry.waitFor({state:'detached'});
    assert.equal(await page.evaluate(()=>selections.length),2);
    await page.evaluate(()=>{
        window.nekoTheaterRuntime={isActive:()=>true};
        window.dispatchEvent(new CustomEvent('neko:theater-stage'));
    });
    await result(h,'completed');
    await page.evaluate(()=>{delete window.nekoTheaterRuntime});
    const pet = await begin(h,'zh-TW');
    await selector(pet);
    await page.waitForFunction(()=>selections.length===3);
    await page.evaluate(()=>{
        window.nekoGalCurtain={state:()=>({active:true})};
        window.dispatchEvent(new CustomEvent('neko:gal-stage',{detail:{kind:'begin'}}));
    });
    await result(h,'completed');
    await page.evaluate(()=>{delete window.nekoGalCurtain; window.blockPopup=true});
    const blocked = await begin(h,'zh-CN');
    await selector(blocked);
    await retry.locator('.nk-btn--ghost').click();
    await blocked.locator('#leave').click();
    await result(h,'completed');
    assert.equal(await page.evaluate(()=>selections.length),4);
    assert.ok(h.calls.every(c=>c.action==='begin'));
    assert.equal(await page.evaluate(()=>opened.length),0);
    await h.cleanup();
    console.log('Finale cancellation, ownership, early messages, popup retry and release OK');
}

(async()=>{
    const browser=await chromium.launch({channel:'chromium',headless:true,chromiumSandbox:true,
        args:['--disable-background-networking','--mute-audio']});
    try {
        const ctx=await browser.newContext({offline:true,permissions:[],serviceWorkers:'block',viewport:{width:1360,height:790}});
        if (!packed) { await guards(ctx); await desktopAuthority(ctx); }
        const langs=process.argv.length>2?process.argv.slice(2):packed?['zh-CN','en']:all;
        for (const [i,lang] of langs.entries()) await route(ctx,lang,i%2===1);
        await ctx.close();
    } finally { await browser.close(); }
})().catch(e=>{ console.error(e);process.exitCode=1; });
