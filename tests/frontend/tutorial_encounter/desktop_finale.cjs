'use strict';

// Run with tests/frontend/yui15_electron/run.cjs --same-window --day 15 and --host
// tests/frontend/tutorial_encounter/desktop_fixture.py. Add --manual to take
// the other branch with a real, pre-existing unsent draft in the chat window.
const assert = require('node:assert/strict');
const { observeCurtain, checkCurtain } = require('./curtain.cjs');

// Resolve each iframe's transformed coordinates and check the whole hit path.
function position(key) {
    const doc = document.querySelector('#neko-encounter iframe')?.contentDocument;
    const el = key === 'A' || key === 'B'
        ? doc?.querySelector('#iceHost iframe:not([inert])')?.contentDocument
            ?.querySelectorAll('.composer-choice-option')[Number(key === 'B')]
        : doc?.querySelector(key);
    if (!el?.getClientRects().length || el.disabled) return;
    const r = el.getBoundingClientRect();
    let x = r.x + r.width / 2, y = r.y + r.height / 2;
    let win = el.ownerDocument.defaultView;
    if (!el.contains(win.document.elementFromPoint(x,y))) return;
    while (win.frameElement) {
        const frame = win.frameElement, b = frame.getBoundingClientRect();
        x = b.x + x * b.width / frame.offsetWidth;
        y = b.y + y * b.height / frame.offsetHeight;
        win = frame.ownerDocument.defaultView;
        if (win.document.elementFromPoint(x,y) !== frame) return;
    }
    return {x: Math.round(x), y: Math.round(y)};
}

module.exports = async function finale(ctx) {
    const {pet, chat, day, origin, BrowserWindow, manual, pointer, evaluate, wait, click, delay,
        sameWindowChatHost: host, surfaceStateStore, windowManager} = ctx;
    assert.equal(day,15);
    assert.equal(!!host,ctx.sameWindow);
    if (host) assert.ok(host.isSurface(chat) && chat.getHostWindow()===pet);
    const result = {answer:manual ? 'A' : 'B', sameWindow:!!host, checks:[], samples:0, clicks:[]};
    // Standalone windows start offscreen. Distinguish controller visibility
    // from actual OS visibility, without overriding the native methods.
    const initiallyVisible = chat.isVisible();
    function surface() {
        const snapshot = surfaceStateStore.getStateSnapshot();
        return {visible:snapshot.visible, native:chat.isVisible(),
            userClosed:windowManager.isReactChatUserClosed() || snapshot.suppressions.includes('user-closed'),
            ...(host && {onHost:chat.isOnHostNow(), input:chat.isInputActive(),
                regions:host.getChatInputScreenRects().length})};
    }
    let sampler, leak;
    function sample() {
        const s = surface();
        result.samples++;
        if (s.visible || s.native || s.onHost || s.input || s.regions || s.userClosed) leak ||= s;
        return s;
    }
    function checkCovered(label) {
        result.checks.push({label,...sample()});
        assert.equal(leak,undefined,'Chat obstructed '+label+': '+JSON.stringify(leak));
    }
    const state = () => evaluate(pet,()=>document.querySelector('#neko-encounter iframe')?.contentWindow?.candy?.state?.());
    const stats = () => evaluate(pet, async()=>({
        ...await (await fetch('/qa/encounter')).json(), ...await (await fetch('/qa/traffic')).json(),
    }));
    async function eventually(label, fn) {
        const end = Date.now() + 60000;
        while (Date.now() < end) {
            const value = await fn();
            if (value) return value;
            await delay(100);
        }
        throw Error('Timeout waiting for ' + label);
    }
    async function hit(key) {
        const pos = await wait(pet, key, position, key);
        if (key==='A' || key==='B') {
            result.answerX=pos.x/result.viewport[0];
            assert.ok(Math.abs(result.answerX-.5)<.035,'Reply option is not centred');
        }
        assert.ok(await ctx.hover(pet,pos.x,pos.y,key),'Pointer would pass through '+key);
        checkCovered(key);
        if (key==='#carry' || key==='#returnToChat') clearInterval(sampler);
        for (const type of ['mouseDown','mouseUp']) {
            pet.webContents.sendInputEvent({type,...pos,button:'left',clickCount:1});
            await delay(70);
        }
        result.clicks.push(key);
    }
    const draft = manual ? 'Unsent station draft' : '';
    const composer = 'textarea.composer-input';
    if (manual) {
        await wait(chat,'native compact host',()=>window.reactChatWindowHost?.getShellState?.()?.authoritativeSnapshotActive);
        // The standalone carrier resizes once its first layout arrives.
        // Wait for the capsule to settle before resolving the native click.
        await wait(pet,'home ready',()=>!!window.live2dManager?.currentModel);
        let previous, since;
        const selector=await eventually('stable composer target',async()=>{
            const target=await evaluate(chat,sel=>{
                if (!window.appChatAvatarState?.getIdentity?.()?.uid) return;
                for (const key of [sel,'[data-compact-hit-region-id="capsule:text"]']) {
                    const node=document.querySelector(key);
                    if (!node?.getClientRects().length) continue;
                    const r=node.getBoundingClientRect();
                    return {key,x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)};
                }
            },composer);
            const mark=JSON.stringify([target,chat.getContentBounds()]);
            if (mark!==previous) { previous=mark; since=Date.now(); }
            return Date.now()-since>600 && target?.key;
        });
        await click(chat,selector);
        assert.notEqual(ctx.report.input.at(-1).ignored,true);
        await wait(chat,'focused editor',sel=>document.activeElement?.matches(sel),composer);
        await chat.webContents.insertText(draft);
        await wait(chat,'draft entered',(sel,text)=>document.querySelector(sel)?.value===text,composer,draft);
    }
    async function checkComposer(label) {
        const point = await wait(chat,label,(sel,text)=>{
            const el = document.querySelector(sel);
            if (!el?.getClientRects().length || document.activeElement!==el ||
                el.disabled || el.readOnly || el.value!==text) return;
            const r = el.getBoundingClientRect();
            const x=Math.round(r.x+r.width/2), y=Math.round(r.y+r.height/2);
            return document.elementFromPoint(x,y)===el && {x,y};
        },composer,draft);
        const pos = pointer.at(chat,point.x,point.y);
        if (host) await eventually('live chat hit',()=>host.isPointInChatInput(pos));
        const s=surface();
        result.checks.push({label,...s});
        assert.ok(s.visible && !s.userClosed);
        if (host) {
            assert.ok(s.native && s.onHost && s.input && s.regions>0);
            assert.ok(await ctx.hover(chat,point.x,point.y,label));
            assert.equal(pointer.ignored(chat),false);
            assert.ok(host.isPointInChatInput(pos));
        } else {
            assert.equal(s.native,initiallyVisible);
        }
    }
    try {
        if (manual) {
            await checkComposer('draft before replay');
            await evaluate(pet,()=>{void NekoYui15Schedule.replay(15);});
        }
        await wait(pet,'finale cover',()=>document.querySelector('#neko-encounter.playing iframe')?.contentWindow?.candy?.state?.().name==='cover');
        const size = await evaluate(pet,()=>{
            const r=document.querySelector('#neko-encounter').getBoundingClientRect();
            return [r.width,r.height,innerWidth,innerHeight];
        });
        assert.deepEqual(size.slice(0,2),size.slice(2));
        result.viewport = size.slice(0,2);
        await evaluate(pet,async()=>{await window.NekoYui15Cover.settled();});
        const railSide = () => document.getElementById('live2d-floating-buttons')?.dataset.nkSide;
        result.railSide=await wait(pet,'native avatar controls',railSide);
        checkCovered('cover');
        sampler=setInterval(sample,75);
        await hit('#begin');
        // A draft in the covered native view must not hide the spoken line.
        await wait(pet,'opening caption',()=>{
            const frame=document.querySelector('#neko-encounter iframe');
            return frame?.contentWindow.candy.state().voice===1501 &&
                frame.contentDocument.getElementById('caption').getClientRects().length &&
                !window.NekoYui15Chat.inputVisible();
        });
        await hit('#pause');
        const stopped = await state();
        assert.ok(stopped.paused);
        await delay(650);
        assert.equal((await state()).age, stopped.age);
        await hit('#pause');
        await eventually('reply choices',async()=>{
            const s=await state();
            return s?.want==='answer' && s.hit;
        });
        await hit(result.answer);
        const trace = await evaluate(pet,observeCurtain);
        result.gap = checkCurtain(trace,manual?'one':'two');
        const before = await stats();
        assert.equal(before.begin,1);
        assert.equal(before.finish + before.browses + before.stream_data + before.writes,0);
        if (manual) {
            await hit('#carry');
        } else {
            await hit('#next');
            await eventually('spoken invitation',async()=>(await state())?.voice===1512);
            const selector = await eventually('real selector',()=>BrowserWindow.getAllWindows()
                .find(win=>win.webContents.getURL()===origin+'/theater'));
            await wait(selector,'selectable story',()=>{
                const btn=document.getElementById('theater-start-btn');
                if (!btn || btn.disabled || !document.querySelector('[data-story-id="demo-rain"]')) return;
                const r=btn.getBoundingClientRect();
                return btn.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
            });
            result.selector = await evaluate(selector,()=>[innerWidth,innerHeight]);
            assert.ok((await state())?.done);
            const browsed=await stats();
            assert.ok(browsed.browses>0);
            assert.equal(browsed.finish + browsed.stream_data + browsed.writes,0);
            selector.close();
            await hit('#returnToChat');
        }
        await wait(pet,'released',()=>!window.NekoYui15Schedule.active&&!document.querySelector('#neko-encounter'));
        await delay(550);
        await checkComposer('ready to type');
        assert.equal(await evaluate(pet,railSide),result.railSide,'Avatar controls changed sides');
        result.composer = manual ? 'draft-retained' : 'empty';
        result.traffic=await stats();
        assert.equal(result.traffic.begin,1);
        assert.equal(result.traffic.finish,1);
        assert.equal(result.traffic.stream_data+result.traffic.writes,0);
        if (manual) assert.equal(result.traffic.browses,0);
        return result;
    } finally {
        clearInterval(sampler);
        pointer.resetPoint();
    }
};
