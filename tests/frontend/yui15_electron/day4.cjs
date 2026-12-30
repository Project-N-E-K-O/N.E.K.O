'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

function observe() {
    const audit = window.__dayFourAudit = {events:[], steps:[], clicks:[], receipts:[]};
    const guide = document.getElementById('yui15-guide');
    new MutationObserver(() => {
        const id = guide.dataset.step || guide.dataset.line;
        if (id && id !== audit.steps.at(-1)) audit.steps.push(id);
    }).observe(guide, {attributes:true, attributeFilter:['data-step','data-line']});
    for (const name of ['cat-return-commit','cat-return-complete','cat-return-abort',
        'tutorial-completed','tutorial-skipped','tutorial-ended-without-completion']) {
        window.addEventListener('neko:'+name, e => {
            audit.events.push({name, day:e.detail?.day, source:e.detail?.source, replay:e.detail?.replay});
        });
    }
    window.addEventListener('click', e => {
        const el = e.target.closest('[id^="live2d-btn-"],#live2d-lock-icon,[data-yui15-action]');
        if (el) audit.clicks.push([el.id || el.dataset.yui15Action, e.isTrusted]);
    },true);
    window.nekoCrossWindowBus.subscribe('interpage', e => {
        const r = e.payload;
        if (e.senderRole === 'compact-chat' && r?.action === 'yui15_practice' && r.kind === 'result') {
            audit.receipts.push([r.result?.action,r.result?.choiceId,r.result?.ok]);
        }
    });
}

function center(sel) {
    const el = document.querySelector(sel);
    if (!el || el.disabled || el.closest('[hidden],[inert]')) return null;
    const r=el.getBoundingClientRect();
    const x=Math.round(r.x+r.width/2), y=Math.round(r.y+r.height/2);
    if (r.width < 1 || r.height < 1 || !el.contains(document.elementFromPoint(x,y))) return null;
    return {x,y};
}

module.exports = async function dayFour(ctx) {
    const {day,pet,chat,pointer,report,delay,evaluate,wait,out} = ctx;
    assert.equal(day,4);
    assert(!ctx.manual, 'Day 4 must be selected by the scheduler');
    const guide = name => '#yui15-guide [data-yui15-action="'+name+'"]';
    const lock = '#live2d-lock-icon', planet = '#live2d-btn-social';
    const recall = '#live2d-btn-return';
    const choice = '.compact-chat-choice-anchor .composer-galgame-option';
    const step = name => wait(pet,name,key=>document.querySelector('#yui15-guide')?.dataset.step===key,name);
    const saved = () => evaluate(pet, async () => (await (await fetch('/api/seven-day-tutorial/state')).json()).state);
    async function snap(label, win = pet) {
        const frame = await win.webContents.capturePage();
        fs.writeFileSync(path.join(out,label+'.png'), frame.toPNG());
    }
    async function move(win,point) {
        pointer.at(win,point.x,point.y);
        win.webContents.sendInputEvent({type:'mouseMove',...point});
        await delay(380);
    }
    async function press(win, label, sel) {
        let spot = await wait(win, label+' target', center, sel);
        // Hover first so the native click-through check sees the same
        // physical point as both renderers. Do not click through a blocker.
        for (let n=0;n<3;n++) {
            const ok = await ctx.hover(win,spot.x,spot.y,label);
            const next = await evaluate(win,center,sel);
            assert(next,label+' covered');
            if (next.x!==spot.x || next.y!==spot.y) { spot=next; continue; }
            const hit = {label, spot, ignore:pointer.ignored(win)??null, pet:win===pet,
                bounds:win.getContentBounds(),chatBounds:chat.getContentBounds(),
                chatVisible:chat.isVisible(),chatIgnored:pointer.ignored(chat)??null};
            (report.hits ||= []).push(hit);
            await snap(label,win);
            assert(ok && pointer.ignored(win)!==true,label+' hit-test still passes through');
            if (win===pet && hit.chatVisible) {
                const x=hit.bounds.x+spot.x-hit.chatBounds.x, y=hit.bounds.y+spot.y-hit.chatBounds.y;
                if (x>=0 && y>=0 && x<hit.chatBounds.width && y<hit.chatBounds.height) {
                    assert.equal(hit.chatIgnored,true,label+' compact window covers pet');
                }
            }
            for (const type of ['mouseDown','mouseUp']) {
                win.webContents.sendInputEvent({type,...spot,button:'left',clickCount:1});
                await delay(55);
            }
            return;
        }
        throw Error(label+' did not settle');
    }
    const modelPoint = () => evaluate(pet,()=>{
        const r=window.live2dManager.currentModel.getBounds();
        return {x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height*.32)};
    });
    await wait(pet,'day 4 automatic',()=>document.getElementById('yui15-guide')?.dataset.day==='4'
        && window.__NEKO_IS_ELECTRON_PET__ && !!window.live2dManager?.currentModel);
    await step('intro');
    report.before = await saved();
    assert.deepEqual(report.before.completedRounds,[1,2,3]);
    report.layout = {pet:pet.getContentBounds(),chat:chat.getContentBounds()};
    await evaluate(pet,observe);
    try {
        // Start can paint before the real compact view finishes mounting.
        // Observe its read-only surface even when its IPC receipt preceded us.
        if (ctx.preset === 'compact') {
            await wait(chat,'opening compact view',()=>{
                const el = document.querySelector(
                    '#react-chat-window-root[data-yui15-practice] [data-yui15-step] textarea.composer-input'
                );
                return el?.readOnly && !el.value && el !== document.activeElement && el.getClientRects().length > 0;
            });
        }
        await press(pet,'intro',guide('start'));
        await step('lock');
        await move(pet,await modelPoint());
        await press(pet,'lock',lock);
        await step('fade');
        await move(pet,await modelPoint());
        await delay(1050);
        await snap('locked');
        assert.equal(await evaluate(pet,s=>document.querySelector(s).dataset.nkLocked,lock),'true');
        await step('unlock');
        await press(pet,'unlock',lock);
        await step('rest');
        assert.equal(await evaluate(pet,s=>document.querySelector(s).dataset.nkLocked,lock),'false');
        await press(pet,'rest','#live2d-btn-goodbye');
        await step('kitty');
        report.cat = await evaluate(pet,()=>({
            active:window.isNekoGoodbyeModeActive?.(),
            mic:window.nekoSessionControl.isMicActive(),
            screen:window.nekoSessionControl.isScreenSharing(),
        }));
        assert.deepEqual(report.cat,{active:true,mic:false,screen:false});
        await press(pet,'recall',recall);
        await wait(pet,'confirmed recall',()=>window.__dayFourAudit.events.some(x=>x.name==='cat-return-complete')
            && !window.isNekoGoodbyeModeActive?.() && !window.appState.voiceChatActive);
        await step('choice');
        await wait(chat,'two choices in compact',sel=>document.body.dataset.chatHostKind==='compact'
            && !!document.querySelector('#react-chat-window-root[data-yui15-practice] [data-yui15-step]')
            && document.querySelectorAll(sel).length===2,choice);
        assert.equal(await evaluate(pet,()=>!!document.querySelector('[data-yui15-practice]')),false);
        await evaluate(chat, sel=>{
            window.addEventListener('click',e=>{
                if (e.target.closest(sel)) window.__dayFourReply = e.isTrusted;
            },true);
        },choice);
        await delay(950);
        await press(chat,'tail',choice+':last-child');
        await wait(chat,'practice released',()=>!document.querySelector('[data-yui15-practice]'));
        assert.equal(await evaluate(chat,()=>window.__dayFourReply),true);
        await step('offer');
        await move(pet,await modelPoint());
        await press(pet,'planet',planet);
        report.social = await wait(pet,'social hub',()=>{
            const panel=document.querySelector('.neko-social-hub-layer:not([hidden]) .neko-social-hub-panel');
            const step=document.querySelector('#yui15-guide')?.dataset.step;
            return !!panel?.getClientRects().length && ['login','community','offline'].includes(step) && step;
        });
        await snap('hub');
        await step('closeSocial');
        await press(pet,'close',planet);
        await step('outro');
        assert.equal(await evaluate(pet,()=>!!document.querySelector('.neko-social-hub-layer:not([hidden]) .neko-social-hub-panel')?.getClientRects().length),false);
        await press(pet,'finish',guide('finish'));
        await wait(pet,'tutorial finished',()=>!window.NekoYui15Schedule.active&&!document.querySelector('#yui15-guide'));
        await evaluate(pet,()=>window.NekoSevenDayTutorialState.flush());
        report.saved = await saved();
        assert.deepEqual(report.saved.completedRounds,[1,2,3,4]);
        assert.deepEqual(report.saved.skippedRounds,[]);
        const audit = await evaluate(pet,()=>window.__dayFourAudit);
        const expected = [['choice','tail',true]];
        if (audit.receipts[0]?.[0] === 'view') expected.unshift(['view',undefined,true]);
        assert.deepEqual(audit.receipts,expected);
        assert.deepEqual(audit.events.map(e=>e.name),['cat-return-commit','cat-return-complete','tutorial-completed']);
        assert.equal(audit.events.at(-1).source,'auto');
        assert.equal(audit.events.at(-1).replay,false);
        assert(audit.clicks.every(([,trusted])=>trusted));
        assert(!audit.steps.includes('busy') && !audit.steps.includes('charging'));
        return {cat:true,recall:true,choice:'tail',social:report.social,completed:true};
    } finally {
        report.audit = await evaluate(pet,()=>window.__dayFourAudit);
    }
};
