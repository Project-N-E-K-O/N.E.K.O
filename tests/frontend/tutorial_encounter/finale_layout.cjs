'use strict';

// node tests/frontend/tutorial_encounter/finale_layout.cjs [zh-CN en ...]
// Use the shipping embedded player and its localized cues, without a provider.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');
const { mount } = require('../tutorial_encounter_host.browser.cjs');
const languages = ['zh-CN','zh-TW','ja','ko','en','es','pt','ru'];
const out = process.env.YUI_LAYOUT_PREVIEW;

// Keep the real rig and player. Sample the same Cubism mesh anchors as the
// renderer, while driving the existing stage clock between user actions.
function observe() {
    if (!location.pathname.endsWith('/encounter/stage.html')) return;
    const raf = requestAnimationFrame;
    window.requestAnimationFrame = fn => fn.name==='loop' && window.candy ? 0 : raf.call(window,fn);
    window.playhead = 0;
    Object.defineProperty(window,'createYuiRig',{configurable:true,set(create) {
        Object.defineProperty(window,'createYuiRig',{configurable:true,value:async options=>{
            window.rigForTest=await create(options);
            return window.rigForTest;
        }});
    }});
}

async function advance(goal) {
    const caption = document.getElementById('caption');
    const desk = document.getElementById('desk');
    const checked = new Set();
    for (let i=0; i<200; ++i) {
        const s = candy.tick(window.playhead+=.23);
        await Promise.resolve();
        const panel = document.querySelector('#iceHost iframe');
        const input = panel?.contentDocument?.querySelector('textarea.composer-input');
        const hasInput = !!input?.getClientRects().length &&
            panel.checkVisibility({opacityProperty:true,visibilityProperty:true});
        const visible = !!caption.getClientRects().length;
        if (visible !== (!caption.hidden && !hasInput)) {
            throw Error(JSON.stringify({id:s.id,age:s.age,hasInput,visible,hidden:caption.hidden}));
        }
        if (visible) {
            const r=caption.getBoundingClientRect(), b=desk.getBoundingClientRect(), scale=b.width/1600;
            const left=(r.left-b.left)/scale, top=(r.top-b.top)/scale;
            const right=left+r.width/scale, bottom=top+r.height/scale;
            const {mouth,eyes,leftEar,rightEar}=window.rigForTest.anchors();
            const fail=message=>{throw Error(JSON.stringify({message,id:s.id,age:s.age,left,top,right,bottom,mouth,eyes}));};
            if (!s.voice || !caption.textContent) fail('unexpected caption');
            if (left<0 || right>1600 || bottom>900 || caption.scrollWidth>caption.clientWidth+1) fail('clipping');
            if (s.id===1506 || s.id===1507) {
                if (left<710) fail('reply lane');
            } else {
                if (Math.abs((left+right)/2-eyes.x)>225 || top-mouth.y<35 || top-mouth.y>235) fail('outside bodice');
            }
            for (const {x,y} of [mouth,eyes,leftEar,rightEar]) {
                if (x>left-60 && x<right+60 && y>top-45 && y<bottom+45) fail('face or ears');
            }
            checked.add(s.id);
        }
        if (s.id===goal && s.voice===goal || s.want===goal && s.hit) return [...checked];
    }
    throw Error('Could not reach '+goal);
}

async function run(context,lang,index) {
    const h=await mount(context,lang,'web',true);
    const {page}=h;
    const controls=require('../../../static/locales/'+lang+'.json');
    const exit=page.locator('#neko-encounter .encounter-close');
    await page.addInitScript(observe);
    const preview=async label=>{
        if (out) await page.screenshot({path:path.join(out,lang+'-'+label+'.png')});
    };
    async function button(done=false) {
        const label=done?controls.tutorialEncounter.cancel:controls.tutorial15.skip;
        assert.equal(await exit.innerText(),label);
        assert.equal(await exit.getAttribute('aria-label'),label);
        const row=await exit.evaluate(async el=>{
            const frame=document.querySelector('#neko-encounter iframe');
            const doc=frame.contentDocument;
            // Let the player's resize listener and the host's ResizeObserver settle.
            await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
            const viewport=frame.getBoundingClientRect();
            const stage=doc.getElementById('desk').getBoundingClientRect();
            const scale=Math.min(innerWidth/1600,innerHeight/900);
            const near=(a,b)=>Math.abs(a-b)<1;
            if (viewport.x || viewport.y || !near(viewport.width,innerWidth) || !near(viewport.height,innerHeight) ||
                !near(stage.width,1600*scale) || !near(stage.height,900*scale) ||
                !near(stage.x*2+stage.width,innerWidth) || !near(stage.y*2+stage.height,innerHeight)) return 'stage bounds';
            const nodes=['pause','mute'].map(id=>doc.getElementById(id)).filter(n=>!n.hidden);
            nodes.push(el);
            let last;
            for(const n of nodes) {
                const b=n.getBoundingClientRect();
                if(b.left<0 || b.top<0 || b.right>innerWidth || b.height<32 || n.scrollWidth>n.clientWidth+1 ||
                    n.ownerDocument.elementFromPoint(b.x+b.width/2,b.y+b.height/2)!==n) return 'clipped '+n.id;
                if(last && (!near(last.top,b.top) || !near(last.height,b.height) ||
                    b.left-last.right<5 || b.left-last.right>14)) return 'misaligned '+n.id;
                last=b;
            }
            if (innerWidth-last.right>24 || last.top>20 || (innerWidth>=1600 && innerHeight>=900 && last.height<44)) {
                return 'small or misplaced exit';
            }
            return 'aligned';
        });
        assert.equal(row,'aligned',lang+' '+JSON.stringify(page.viewportSize())+': '+row);
    }
    async function start() {
        await page.evaluate(lang=>{
            window.outcome=NekoTutorialEncounter.playFinale({lang,muted:true});
        },lang);
        await page.locator('#neko-encounter.playing iframe').waitFor({state:'visible',timeout:36000});
        const frame=page.frames().find(f=>f.url().includes('/encounter/stage.html'));
        await frame.waitForFunction(()=>getComputedStyle(document.getElementById('choose')).display==='none' &&
            document.getElementById('desk').classList.contains('encounter-finale'));
        await button();
        return frame;
    }
    async function finish(status) {
        await exit.click();
        await h.closed();
        assert.deepEqual(await page.evaluate(()=>outcome),{status});
        assert.equal(await page.evaluate(()=>sentFrames.length+opened.length),0);
        assert.ok(h.calls.every(call=>call.action==='begin'));
    }
    const skip=await start();
    if (index%2) {
        await skip.locator('#begin').click();
        await skip.evaluate(advance,1501);
        await button();
    }
    await finish('skipped');
    const f=await start();
    async function central(locator,tolerance=.12) {
        const r=await locator.boundingBox();
        assert.ok(r && Math.abs((r.x+r.width/2)/page.viewportSize().width-.5)<tolerance,
            'Off-centre '+lang+' '+JSON.stringify(r));
    }
    await central(f.locator('#begin'));
    await preview('cover');
    await f.locator('#begin').click();
    const lines=new Set();
    async function step(goal) {
        for(const id of await f.evaluate(advance,goal)) lines.add(id);
        await preview(String(goal));
    }
    await step(1501);
    // The native input can change without the player advancing its clock.
    const visibility=await page.evaluate(()=>{
        const saved=window.NekoYui15Chat;
        const caption=document.querySelector('#neko-encounter iframe').contentDocument.getElementById('caption');
        const cue=caption.textContent;
        try {
            return [true,false].map(value=>{
                window.NekoYui15Chat={inputVisible:()=>value};
                window.dispatchEvent(new Event('yui15-chat-geometry'));
                return [!!caption.getClientRects().length,caption.textContent===cue];
            });
        } finally {
            window.NekoYui15Chat=saved;
            window.dispatchEvent(new Event('yui15-chat-geometry'));
        }
    });
    assert.deepEqual(visibility,[[false,true],[true,true]]);
    await button();
    await f.locator('#pause').click();
    assert.ok(await f.evaluate(()=>candy.state().paused));
    const audio=f.locator('#mute'), label=await audio.innerText();
    if (index===0) {
        for (const theme of ['dark','light']) {
            await page.evaluate(theme=>{ document.documentElement.dataset.theme=theme; },theme);
            await page.waitForFunction(()=>{
                const el=document.querySelector('#neko-encounter .encounter-close');
                const tools=document.querySelector('#neko-encounter iframe').contentDocument.getElementById('tools');
                const tone=n=>{const css=n.ownerDocument.defaultView.getComputedStyle(n);return css.color+' '+css.backgroundColor;};
                return tools.dataset.theme===document.documentElement.dataset.theme &&
                    [...tools.querySelectorAll('#pause,#mute')].every(n=>tone(n)===tone(el));
            });
            await button();
        }
    }
    for (const [width,height] of [[1024,768],[1600,720],[800,450],[390,844]]) {
        await page.setViewportSize({width,height});
        await button();
    }
    await page.setViewportSize({width:1920,height:1080});
    await button();
    await audio.click();
    assert.notEqual(await audio.innerText(),label);
    await audio.click();
    assert.equal(await audio.innerText(),label);
    await f.locator('#pause').click();
    assert.equal(await f.evaluate(()=>candy.state().paused),false);
    await step(1503);
    await step('answer');
    const bar=f.frameLocator('#iceHost iframe:not([inert])');
    await central(bar.locator('textarea.composer-input'),.035);
    const option=bar.locator('.composer-choice-option').nth(index%2);
    await central(option,.035);
    await option.click();
    const reply=index%2?1508:1506;
    await step(reply);
    assert.ok(await f.evaluate(()=>{
        const el=document.getElementById('caption');
        return !!el.textContent && !el.hidden && !el.getClientRects().length &&
            document.querySelector('#iceHost iframe').checkVisibility({opacityProperty:true,visibilityProperty:true});
    }),'Synchronous reply must not duplicate the visible input');
    await f.evaluate(()=>candy.tick(window.playhead+=.52));
    assert.ok(await f.locator('#caption').isVisible(),'Restore the current subtitle after the reply fades');
    await preview('resumed');
    if (!(index%2)) await step(1507);
    await step(1510);
    await step(1511);
    await button();
    await step('guide');
    await button(true);
    assert.ok(await f.locator('#next').isVisible() && await f.locator('#carry').isVisible());
    assert.equal(await f.locator('#caption').isVisible(),false);
    await central(f.locator('#next'));
    await f.locator('#next').click();
    await step(1512);
    await button(true);
    await finish('completed');
    assert.deepEqual([...lines],[1501,1502,1503,1504,1505,...(index%2 ? [1508,1509] : [1506,1507]),1510,1511,1512]);
    await h.cleanup();
    console.log(lang,index%2?'B':'A','caption, exit and handoff OK');
}

(async()=>{
    const browser=await chromium.launch({channel:'chromium',headless:true,chromiumSandbox:true,
        args:['--disable-background-networking','--mute-audio']});
    try {
        const context=await browser.newContext({offline:true,permissions:[],serviceWorkers:'block',viewport:{width:1920,height:1080}});
        const langs=process.argv.length>2?process.argv.slice(2):languages;
        for (const [index,lang] of langs.entries()) await run(context,lang,index);
        await context.close();
    } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
