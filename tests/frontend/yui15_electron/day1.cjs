'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// A compact resize can invalidate one Chromium surface while the drawer
// opens. Retry only a lost capture and verify the cue is still active.
async function capture(win, delay) {
    for (let retry=0; ; retry++) {
        try { return await win.webContents.capturePage(); }
        catch (error) {
            if (error.message !== 'UnknownVizError' || retry >= 2) throw error;
            await delay(90);
        }
    }
}

// The pet and /chat paint in different renderers. Check the native view
// while the pet is still speaking, never a transcript left in history.
async function watchDayOne(ctx) {
    const {pet, evaluate, wait, report, out} = ctx;
    const bank = require(path.join(ctx.root, 'static/tutorial/yui15/dialogue', ctx.locale + '.json'));
    const samples = report.speech = [];
    const preferences = () => evaluate(pet, () =>
        ['chatSurfaceMode','desktopCompactSurfacePosition'].map(key =>
            localStorage.getItem('neko.reactChatWindow.' + key)));
    const before = await preferences();
    async function opening() {
        const view = ctx.chat;
        await wait(view, 'first compact practice', () => {
            const bar = document.querySelector('#react-chat-window-root[data-yui15-practice] [data-yui15-step] .compact-chat-surface-frame');
            if (!bar?.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})) return false;
            const editor = bar.querySelector('textarea.composer-input');
            if (!editor?.readOnly || editor.value || document.activeElement === editor) return false;
            const r = bar.getBoundingClientRect();
            return r.width > 112 && r.height > 0 && r.left >= 0 && r.right <= innerWidth &&
                r.top >= 0 && r.bottom <= innerHeight;
        });
        assert.ok(view.isVisible(), 'The practice starts in a hidden native window');
        assert.equal(ctx.surfaceStateStore.getStateSnapshot().compactPresentation, 'expanded');
        assert.equal(report.relay.filter(e=>e.action==='yui_guide_prepare_compact_chat').length,1);
    }
    async function cue(number) {
        const key = '1-' + number;
        const speaking = id => document.querySelector('#yui15-guide')?.dataset.line === id;
        await wait(pet, 'voice ' + key, speaking, key);
        if (number === 101 && ctx.preset !== 'compact') {
            assert.equal(ctx.selected(), ctx.preset === 'full' ? 'full' : 'compact');
            if (ctx.preset === 'full') assert.ok(!ctx.chat);
            else assert.equal((await ctx.inspect(ctx.chat)).surface, 'minimized');
            assert.ok(!report.relay.some(e=>e.action==='yui_guide_prepare_compact_chat'));
            return;
        }
        const view = ctx.chat;
        await ctx.delay(240); // Let the native speech line and any drawer finish their entrance.
        const sample = await wait(view, 'readable compact cue ' + key, expected => {
            const root = document.querySelector('#react-chat-window-root[data-yui15-practice] [data-yui15-step]');
            const bar = root?.querySelector('.compact-chat-surface-frame');
            const text = root?.querySelector('.compact-chat-speech .compact-chat-capsule-text[data-compact-preview-streaming="true"]');
            if (!bar || text?.textContent !== expected || document.visibilityState === 'hidden') return;
            const visible = el => el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true});
            if (!visible(bar) || !visible(text)) return;
            const r = bar.getBoundingClientRect();
            if (r.width < 112 || !r.height || r.left < 0 || r.right > innerWidth || r.top < 0 || r.bottom > innerHeight) return;
            const range = document.createRange();
            range.selectNodeContents(text);
            const ink = range.getBoundingClientRect();
            const clip = text.closest('.compact-chat-speech-view').getBoundingClientRect();
            const width = Math.min(clip.right,ink.right,innerWidth) - Math.max(clip.left,ink.left,0);
            const height = Math.min(clip.bottom,ink.bottom,innerHeight) - Math.max(clip.top,ink.top,0);
            // Short cues must fit in full. Long translations can use the native scrolling line.
            if (!ink.width || !ink.height || width < Math.min(ink.width, 20) ||
                width + 2 < Math.min(ink.width,clip.width) || height + 2 < ink.height) return;
            return {position:text.closest('.compact-chat-speech').dataset.speechPosition,
                bar:[r.left,r.top,r.width,r.height], textWidth:ink.width, visibleWidth:width, visibleHeight:height};
        }, bank[key].cues[0][1]);
        samples.push({key, ...sample});
        assert.ok(['inline','ticker'].includes(sample.position));
        assert.ok(view.isVisible(), 'Hidden /chat during ' + key);
        const frame = await capture(view,ctx.delay);
        assert.ok(!frame.isEmpty());
        fs.writeFileSync(path.join(out,'cue-' + key + '-chat.png'), frame.toPNG());
        assert.ok(await evaluate(pet, speaking, key), 'Chat missed ' + key);
    }
    async function restored() {
        await wait(ctx.chat, 'practice released', () => !document.querySelector('[data-yui15-practice]'));
        assert.deepEqual(await preferences(), before, 'Practice changed the compact mode or anchor');
        for (const action of ['prepare_compact_chat','compact_chat_ready','restore_compact_chat','tutorial_lifecycle_ended']) {
            const events = report.relay.filter(e=>e.action==='yui_guide_' + action);
            assert.equal(events.length, 1, action + ' must belong to a single practice visit');
            if (action === 'compact_chat_ready') assert.equal(events[0].ready, true);
        }
    }
    return {opening, cue, restored};
}

module.exports = async function dayOne(ctx) {
    const {pet,click,evaluate,wait,delay,out,inspect,report,pointer}=ctx;
    const bar = await watchDayOne(ctx);
    const branch = ctx.choice === 'B' ? 'B' : 'A';
    const {labels} = require(path.join(ctx.root, 'static/tutorial/yui15/lessons/01', ctx.locale + '.json'));
    let chat = ctx.chat;
    const full = ctx.preset==='full';
    const minimized = ctx.preset==='minimized';
    const button = name => '#yui15-guide [data-yui15-action="'+name+'"]';
    const step = name => wait(pet,name,expected=>document.getElementById('yui15-guide')?.dataset.step===expected,name);
    const practice = '#react-chat-window-root[data-yui15-practice] [data-yui15-step] ';
    const state = async label=>{
        const item = {label,pet:await inspect(pet),chat:await inspect(chat||ctx.windows.fullChat),selected:ctx.selected(),
            ignore:[pointer.ignored(pet),pointer.ignored(chat||ctx.windows.fullChat)]};
        (report.states ||= []).push(item);
        console.log('state',label,item.pet.step,item.chat.practice,item.chat.visible,item.chat.composer);
        for(const [name,win] of Object.entries(ctx.windows)){
            const frame=await capture(win,delay);
            fs.writeFileSync(path.join(out,label+'-'+name+'.png'),frame.toPNG());
            const pixels=frame.toBitmap();
            let painted=0;
            for(let i=3;i<pixels.length;i+=4) if(pixels[i]>32)painted++;
            (item.frames ||= {})[name]={...frame.getSize(),painted};
        }
    };
    const press = async (name,selector)=>{
        await step(name);
        if (!chat) {
            await wait(pet,'requested compact',()=>window.NekoYui15?.active);
            for(let i=0;i<60&&!ctx.chat;i++)await delay(100);
            chat=ctx.chat;
            assert.ok(chat,'No compact window created');
        }
        const action = {send:'send',plus:'tools',sugar:'lollipop',choice:'choice'}[name];
        await wait(chat,'mounted '+name,expected=>
            document.querySelector('#react-chat-window-overlay')?.dataset.yui15Action===expected &&
            !!document.querySelector('[data-yui15-practice] [data-yui15-step]'), action);
        await delay(1700);
        if (name === 'send') {
            const greeting = await evaluate(chat, expected => {
                const field = document.querySelector('[data-yui15-step] textarea.composer-input');
                const label = document.querySelector('[data-yui15-step] .compact-chat-speech-label');
                const line = document.querySelector('[data-yui15-step] .compact-export-history-message');
                return {
                    draft: field?.value === expected,
                    history: !!line?.getBoundingClientRect().height,
                    emptyLabel: !!label?.getBoundingClientRect().width &&
                        !label.parentElement.querySelector('.compact-chat-capsule-text')?.textContent?.trim(),
                };
            }, labels.draft);
            assert.deepEqual(greeting, {draft:true, history:true, emptyLabel:false});
        }
        if(name==='send' && (full || !ctx.sameWindow)) {
            // Sample transparency first. A standalone window that has always
            // accepted input has no committed ignore decision yet.
            const blank=await evaluate(chat,()=>{
                for(const x of [22,90,140])for(const y of [22,60,100]){
                    const node=document.elementFromPoint(x,y);
                    if(!node || node===document.body || node===document.documentElement) return {x,y};
                }
            });
            assert.ok(blank,'No transparent margin');
            await ctx.hover(chat,blank.x,blank.y,'transparent margin');
            assert.equal(pointer.ignored(chat),true);
        }
        await state(name);
        assert.equal(report.states.at(-1).chat.surface,'compact');
        assert.equal(report.states.at(-1).chat.composer,true);
        if(name==='choice') {
            assert.ok(await evaluate(chat,(a,b)=>{
                const buttons=document.querySelectorAll('.compact-chat-choice-anchor .composer-galgame-option');
                return buttons.length===2 && buttons[0].textContent.includes(a) && buttons[1].textContent.includes(b);
            },labels.A,labels.B));
        }
        await click(chat,name==='choice' ? selector : practice+selector);
    };
    await wait(pet,'model ready',()=>!!window.live2dManager?.currentModel);
    await wait(pet,'day one started',()=>document.getElementById('yui15-guide')?.dataset.day==='1');
    await delay(600);
    if(full) {
        assert.equal(ctx.selected(),'full');
        assert.ok(!chat,'compact must not exist before the first exercise');
    }
    if(minimized) await wait(chat,'initial minimized',()=>reactChatWindowHost.getChatSurfaceMode()==='minimized');
    if(!full && !minimized) await bar.opening();
    await evaluate(pet,()=>{
        const guide=document.getElementById('yui15-guide');
        const lines=[];
        const watch=new MutationObserver(()=>{
            if(guide.dataset.line && guide.dataset.line!==lines.at(-1)) lines.push(guide.dataset.line);
        });
        watch.observe(guide,{attributes:true,attributeFilter:['data-line']});
        window.__dayOneLines=()=>{watch.disconnect();delete window.__dayOneLines;return lines;};
    });
    await state('intro');
    await click(pet,button('start'));
    await bar.cue(101);
    await press('send','.send-button-circle');
    await bar.cue(102);
    await press('plus','.compact-input-tool-toggle');
    await bar.cue(103);
    await press('sugar','[data-compact-tool-id="lollipop"]');
    await step('feed');
    for(const name of ['eat','lastBite','drop']) {
        await delay(1550);
        const pos=await wait(pet,'candy target',()=>{
            const r=document.querySelector('.yui15-d01-ring')?.getBoundingClientRect();
            if(!r?.width)return null;
            const x=Math.round(r.x+r.width/2),y=Math.round(r.y+r.height/2);
            return document.elementFromPoint(x,y)===window.live2dManager?.pixi_app?.view && {x,y};
        });
        await ctx.hover(pet,pos.x,pos.y,name);
        for(const type of ['mouseDown','mouseUp']) {
            pet.webContents.sendInputEvent({type,...pos,button:'left',clickCount:1});
            await delay(55);
        }
        await step(name);
        if(name==='eat') await bar.cue(104);
    }
    await state('drop');
    await click(chat,practice+'[data-compact-tool-id="lollipop"]');
    await bar.cue(112);
    await press('choice','.compact-chat-choice-anchor .composer-galgame-option:nth-of-type('+(branch==='A'?1:2)+')');
    const reply=branch==='A'?108:109;
    await bar.cue(reply);
    await step('zoom');
    report.lines=await evaluate(pet,()=>window.__dayOneLines());
    assert.deepEqual(report.lines,[101,102,103,104,112,reply].map(n=>'1-'+n));
    await bar.restored();
    await delay(1300);
    const {x,y,scale}=await evaluate(pet,()=>{
        const m=live2dManager.currentModel,r=m.getBounds();
        return {x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height*.36),scale:m.scale.x};
    });
    await ctx.hover(pet,x,y,'wheel');
    pet.webContents.sendInputEvent({type:'mouseWheel',x,y,deltaX:0,deltaY:-125,canScroll:true});
    await wait(pet,'wheel zoom',s=>window.live2dManager.currentModel.scale.x<s,scale);
    await step('outro');
    if(full) {
        for(let i=0;i<40&&ctx.selected()!=='full';i++) await delay(100);
        assert.equal(ctx.selected(),'full');
        assert.equal(report.createdOnDemand,true);
    }
    if(minimized) await wait(chat,'restored minimized',()=>reactChatWindowHost.getChatSurfaceMode()==='minimized');
    await delay(1800);
    await state('outro');
    if(minimized)assert.ok(report.states.at(-1).frames.chat.painted>100,'Restored ball must actually be painted');
    if(full) {
        assert.ok(report.states.at(-1).frames.fullChat.painted>100);
        assert.equal((await inspect(ctx.windows.fullChat)).surface,'full');
        assert.equal(report.states[0].frames.chat,undefined);
    }
    if(!ctx.after) {
        await click(pet,button('finish'));
        await wait(pet,'day one closed',()=>!window.NekoYui15Schedule.active&&!document.querySelector('#yui15-guide'));
        await evaluate(pet,()=>window.NekoSevenDayTutorialState.flush());
        const saved=await evaluate(pet,async()=> (await (await fetch('/api/seven-day-tutorial/state')).json()).state);
        assert.ok(saved.completedRounds.includes(1));
        assert.ok(!saved.skippedRounds.includes(1));
        assert.equal(await evaluate(chat,()=>!!document.querySelector('[data-yui15-practice]')),false);
    }
    const zoom=await evaluate(pet,()=>live2dManager.currentModel.scale.x);
    assert.ok(zoom<scale);
    await bar.restored();
    for(const item of report.input){
        if(item.label!=='transparent margin') assert.equal(item.ignored,false,'Native hit test: '+item.label);
    }
    return {bites:3,zoom:[scale,zoom],choice:branch,preset:ctx.preset,restored:minimized ? report.states.at(-1).chat.surface : ctx.selected()};
};
module.exports.watchDayOne = watchDayOne;
