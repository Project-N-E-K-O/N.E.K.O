'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');
const script = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/yui15/steps.js'), 'utf8'));
const flush = () => new Promise(resolve => setImmediate(resolve));
const pending = () => {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise,resolve};
};
const ack = ({runId,stepId,action}, reason) => ({runId,stepId,action,ok:!reason,reason});

function rehearsal(day = 1) {
    const open = [], cues = [], captions = [], controls = [], buttons = new Map();
    const abort = new AbortController(), timers = new Map();
    let now = 0, counter = 0;
    function setTimeout(fn, delay) {
        timers.set(++counter, {fn,time:now+delay});
        return counter;
    }
    async function advance(ms) {
        const end = now + ms;
        await flush();
        for (;;) {
            const next = [...timers].sort((a,b) => a[1].time-b[1].time)[0];
            if (!next || next[1].time > end) break;
            now = next[1].time;
            timers.delete(next[0]);
            next[1].fn();
            await flush();
        }
        now = end;
        await flush();
    }
    const root = {
        nekoWindowRole:{pinnedUid:'Yui'},
        NekoYui15Chat:{
            open(step) { open.push(step); return root.answer(step); },
            close(id) { controls.push('close:' + id); return 'previous'; },
            cue(id,value) { assert.equal(id,'run'); cues.push(value); return true; },
        },
        answer:step=>ack(step),
        NekoYui15Relay:{wait:()=>true},
        NekoYui15Cover:{
            hold(signal, ticket) {
                assert.equal(signal,abort.signal);
                controls.push('hold:' + (ticket || 'intro'));
                return () => { controls.push('release'); return root.release?.(); };
            },
            settled() { controls.push('settled'); return root.settle?.(); },
        },
    };
    script.runInNewContext({window:root,AbortController,DOMException,setTimeout,clearTimeout:id=>timers.delete(id)});
    const run = {
        day, runId:'run', signal:abort.signal, tr:key=>key,
        copy:{ title:'day', intro:'intro', labels:{draw:'draw',watch:'watch'},
            steps:{send:['send'],drop:['drop'],choice:['choice'],start:['start'],star:['star'],character:['character']} },
        view:{layer:Object.assign(new EventTarget(),{dataset:{},removeAttribute(){}}), storyTime:()=>now,
            paint:key=>{ run.painted = key; buttons.clear(); }, point(){}, sub:value=>captions.push(value),
            find:selector=>root.find?.(selector),
            action(k,fn) { buttons.set(k,fn); return {classList:{add(){}},dataset:{}}; }},
        voiceURL:key=>key,
        bank:{'1-101':{cues:[[0,'hi'],[.4,'hi'],[.8,'next']]},'1-104':{cues:[[0,'sweet']]}},
        performance:{ async play({onTime}) { for(const s of [0,.2,.4,.7,.8,.95]) onTime(s); } },
    };
    run.bank['2-101'] = run.bank['1-101'];
    const lesson = root.Yui15Steps.create(run);
    return {root,run,...lesson,open,controls,cues,captions,buttons,advance,timers,abort};
}

test('completion holds the intact card while the desktop fades back in', async () => {
    const f = rehearsal(10);
    const end = f.finish();
    f.buttons.get('finish')();
    await end;
    assert.equal(f.run.painted, 'outro');
    assert.ok(f.buttons.has('finish'));
});

test('the start prompt renders immediately but waits for an acknowledged empty view', async () => {
    const f = rehearsal(), ready = pending();
    f.root.answer = () => ready.promise;
    let started = false;
    const first = f.intro().then(()=>{ started=true; });
    assert.deepEqual({...f.open[0],messages:[...f.open[0].messages]},
        {runId:'run',stepId:'1',action:'view',messages:[],onlyIfExpanded:true});
    assert.deepEqual(f.controls,[]);
    f.buttons.get('start')();
    await flush();
    assert.equal(started,false);
    ready.resolve(ack(f.open[0]));
    await first;
    assert.equal(started,true);
    await f.api.say(101);
    assert.deepEqual(f.cues,['hi','next','']);
    assert.deepEqual(f.captions,f.cues);
    assert.equal(f.timers.size,0);
});

test('send, first bite and a fresh view share one run up to the explicit zoom cover', async () => {
    const f = rehearsal();
    const intro = f.intro();
    f.buttons.get('start')();
    await intro;
    await f.api.practice('send',{action:'send',fixedDraft:true,draft:'local'});
    const release = pending();
    f.root.answer = () => release.promise;
    const bite = f.api.practice('drop',{action:'drop'});
    assert.equal(f.run.escapeOwned,true);
    await f.api.say(104);
    assert.deepEqual(f.cues,['sweet','']);
    release.resolve(ack(f.open[2]));
    await bite;
    f.root.answer = step=>ack(step);
    assert.equal(await f.api.showBar(),true);
    await f.api.practice('choice',{action:'choice'});
    assert.deepEqual(f.open.map(s=>s.action),['view','send','drop','view','choice']);
    assert.deepEqual(f.open.map(s=>s.stepId),['1','2','3','4','5']);
    assert.ok(f.open.every(s=>s.runId==='run' && (s.action==='view' ? s.onlyIfExpanded : !('onlyIfExpanded' in s))));
    assert.deepEqual(f.controls,[]);
    await f.api.closeChat();
    assert.deepEqual(f.controls,['close:run','hold:previous','settled']);
});

test('an inactive host is left alone until an explicit practice', async () => {
    const f = rehearsal();
    f.root.answer = step=>ack(step,step.onlyIfExpanded ? 'inactive' : null);
    const intro = f.intro();
    f.buttons.get('start')();
    await intro;
    assert.equal(f.open.length,1);
    assert.deepEqual(f.controls,['close:run']);
    assert.equal((await f.api.practice('send',{action:'send'})).ok,true);
});

async function start(f) {
    const intro = f.intro();
    f.buttons.get('start')();
    await intro;
}

test('ordinary days keep one empty bar across opening lines, the theater is independent', async () => {
    for (let day=1;day<=14;day++) {
        const f = rehearsal(day);
        await start(f);
        await f.api.say(101);
        await f.api.say(101);
        assert.deepEqual(f.cues,['hi','next','','hi','next',''], 'day ' + day);
        assert.deepEqual(f.open.map(s=>s.action),['view']);
        assert.equal(f.open[0].onlyIfExpanded,true);
        assert.equal(f.open[0].messages.length,0);
        assert.deepEqual(f.controls,[]);
    }
    const finale = rehearsal(15);
    await start(finale);
    assert.equal(finale.open.length,0);
});

test('history, chat, answer and export take over the same visit without an intermediate close', async () => {
    for (const [day,action] of [[2,'history'],[7,'view'],[8,'choice'],[11,'choice'],[12,'send'],[13,'export']]) {
        const f = rehearsal(day);
        await start(f);
        await f.api.practice('choice',{action});
        assert.deepEqual(f.controls,[]);
        assert.deepEqual(f.open.map(s=>s.action),['view',action]);
        assert.equal(f.open[1].runId,f.open[0].runId);
        assert.ok(!('onlyIfExpanded' in f.open[1]));
        await f.api.say(101);
        assert.deepEqual(f.cues,['hi','next','']);
        await f.api.closeChat();
        assert.deepEqual(f.controls,['close:run','hold:previous','settled']);
    }
});

const star = f=>f.api.act('star',{}, {until:()=>true});
const child = async f=>{
    f.root.find = selector=>selector==='#neko-settings-window';
    assert.equal(await f.api.settings('star','settings'),true);
    return f.api.relay('character','settings',{target:'character'});
};
const board = f=>f.api.choice('start',['draw','watch']);

test('a pet control, an already-open settings page and the board choice wait for native release', async () => {
    for (const [day,enter] of [[3,star],[4,star],[5,star],[6,star],[9,child],[10,child],[14,board]]) {
        const f = rehearsal(day), gate = pending();
        await start(f);
        f.root.settle = ()=>gate.promise;
        const action = enter(f);
        await flush();
        assert.equal(f.run.painted,'','day ' + day);
        assert.deepEqual(f.controls,['close:run','hold:previous','settled']);
        gate.resolve();
        await flush();
        if (enter===board) {
            assert.equal(f.run.painted,'start');
            f.buttons.get('choice')();
        }
        assert.ok(await action);
        await star(f);
        assert.deepEqual(f.controls,['close:run','hold:previous','settled']);
        if (day===3) {
            await f.api.practice('choice',{action:'choice'});
            assert.equal(f.controls.at(-1),'release');
        }
    }
});

test('a refused preview never hides a ball or full window before a direct control', async () => {
    for (const enter of [star,child,board]) {
        const f = rehearsal(9);
        f.root.answer = step=>ack(step,'inactive');
        await start(f);
        const action = enter(f);
        if (enter===board) f.buttons.get('choice')();
        assert.ok(await action);
        assert.deepEqual(f.controls,['close:run']);
    }
});

test('cancelling while the cover settles cannot paint an action or start a child relay', async () => {
    for (const enter of [star,child,board]) {
        const f = rehearsal(10), gate = pending();
        await start(f);
        f.root.settle = ()=>gate.promise;
        const action = enter(f);
        await flush();
        f.abort.abort();
        gate.resolve();
        await assert.rejects(action,{name:'AbortError'});
        assert.equal(f.run.painted,'');
        assert.ok(!f.run.escapeOwned);
    }
});

test('cold startup retries only unavailable receipts and coalesces concurrent callers', async () => {
    const f = rehearsal();
    f.root.answer = step=>ack(step, f.open.length===1?'unavailable':null);
    const first = f.api.showBar(), second = f.api.showBar();
    await f.advance(500);
    assert.deepEqual(await Promise.all([first,second]),[true,true]);
    assert.equal(f.open.length,2);
    assert.notEqual(f.open[0].stepId,f.open[1].stepId);
    assert.deepEqual(f.controls,['close:run']);
    assert.equal(f.timers.size,0);
});

test('a stuck visit cannot reclaim a later practice or block start beyond its deadline', async () => {
    const f = rehearsal(), late = pending();
    f.root.answer = () => late.promise;
    const first = f.intro();
    f.buttons.get('start')();
    await f.advance(1800);
    await first;
    f.root.answer = step=>ack(step);
    await f.api.practice('send',{action:'send'});
    const before = f.controls.slice();
    late.resolve(ack(f.open[0]));
    await f.advance(4000);
    assert.deepEqual(f.controls,before);
    assert.equal(f.open.length,2);
    assert.equal(f.timers.size,0);
});

test('cancellation, replaced identity, and wrong receipts retire the pending visit', async () => {
    for (const reason of ['abort','identity','stale','foreign-action']) {
        const f = rehearsal(), got = pending();
        f.root.answer = () => got.promise;
        const result = f.api.showBar();
        if (reason==='abort') f.abort.abort();
        if (reason==='identity') f.root.nekoWindowRole.pinnedUid='other';
        const reply = ack(f.open[0]);
        if (reason==='stale') reply.stepId = 'other';
        if (reason==='foreign-action') reply.action = 'send';
        got.resolve(reply);
        assert.equal(await result,false);
        await f.advance(2000);
        assert.deepEqual(f.controls,['close:run']);
        assert.equal(f.open.length,1);
        assert.equal(f.timers.size,0);
    }
});

test('old timers or late panel releases cannot start another view after a switch', async () => {
    const f = rehearsal();
    f.root.answer = step=>ack(step,'unavailable');
    const retry = f.api.showBar();
    await flush();
    f.root.nekoWindowRole.pinnedUid='other';
    await f.advance(250);
    assert.equal(await retry,false);
    assert.equal(f.open.length,1);
    const g = rehearsal(), gate = pending();
    await g.api.closeChat();
    g.root.release = () => gate.promise;
    const show = g.api.showBar();
    g.abort.abort();
    gate.resolve();
    assert.equal(await show,false);
    await flush();
    assert.equal(g.open.length,0);
});

test('an older utterance cannot clear or overwrite the next delivery of the same line', async () => {
    const f = rehearsal(), plays=[];
    f.run.performance.play = ({onTime})=>{
        const wait=pending();
        plays.push({...wait,onTime});
        return wait.promise;
    };
    const first = f.api.say(101);
    const second = f.api.say(101);
    plays[0].onTime(.9);
    plays[0].resolve();
    await first;
    assert.deepEqual(f.cues,['hi','hi']);
    plays[1].onTime(.9);
    plays[1].resolve();
    await second;
    assert.deepEqual(f.cues,['hi','hi','next','']);
});

test('a branch follows the last completed delivery and ignores painted, superseded or aborted lines', async () => {
    const f = rehearsal(7), plays=[];
    for (const key of ['1-711','1-712','1-713']) f.run.bank[key] = f.run.bank['1-101'];
    f.run.performance.play = ()=>{ const p=pending(); plays.push(p); return p.promise; };
    const first = f.api.say(711);
    assert.equal(f.run.lastLine,undefined);
    plays[0].resolve();
    await first;
    assert.equal(f.run.lastLine,'1-711');
    const old = f.api.say(712);
    assert.equal(f.run.lastLine,'1-711');
    const latest = f.api.say(713);
    plays[2].resolve();
    await latest;
    plays[1].resolve();
    await old;
    assert.equal(f.run.lastLine,'1-713');
    const cancelled = f.api.say(712);
    f.abort.abort();
    plays[3].resolve();
    await assert.rejects(cancelled,{name:'AbortError'});
    assert.equal(f.run.lastLine,'1-713');
});

test('optional desktop helpers are lazy, versioned and retry only missing assets', async () => {
    const source = readFileSync(join(__dirname,'../../static/tutorial/yui15/runtime.js'),'utf8');
    const loads = [], root = {addEventListener(){}};
    root.top = root;
    const document = {
        currentScript:{src:'/static/tutorial/yui15/runtime.js?v=test'},
        createElement:()=>({remove(){}}),
        head:{appendChild(node) {
            loads.push(node.src);
            queueMicrotask(() => loads.length === 2 && node.src.includes('after-bridge') ? node.onerror() : node.onload());
        }},
    };
    vm.runInNewContext(source,{window:root,document,location:{href:'https://example.invalid/'},
        URL,setTimeout,clearTimeout});
    assert.deepEqual(loads,[]);
    await root.NekoYui15.prepareAfterChat();
    const bridge = '/static/tutorial/yui15/after-bridge.js?v=test';
    const controller = '/static/tutorial/yui15/after-chat.js?v=test';
    assert.deepEqual(loads,[bridge,controller]);
    await root.NekoYui15.prepareAfterChat();
    assert.deepEqual(loads,[bridge,controller,bridge]);
});

test('runtime carries the tutorial mute through the tray and only exposes needed ending keys', async () => {
    const runtime = readFileSync(join(__dirname,'../../static/tutorial/yui15/runtime.js'),'utf8');
    const lines = {};
    for (const key of ['1-101','1-712','1-713','2-1302','2-1303','2-1402']) lines[key] = {cues:[[0,'line']]};
    const document = {
        currentScript:{src:'/static/tutorial/yui15/runtime.js'}, documentElement:{lang:'en'},
        createElement:()=>({}),head:{appendChild:node=>node.onload()},
    };
    let state;
    const root = {
        addEventListener(){}, t:key=>key, crypto:{randomUUID:()=> 'run'},
        Yui15View:{create(run) {
            state = run;
            return {layer:{dataset:{}},paint(){},point(){},sub(){},action(k,fn) { queueMicrotask(fn); }};
        }},
        Yui15Performance:{create:()=>({setMuted(){},play:async()=>{},dispose(){}})},
    };
    root.top = root;
    const ctx = vm.createContext({window:root,document,location:{href:'https://lesson.invalid/'},
        fetch:async url=>({ok:true,json:async()=>url.includes('/dialogue/') ? lines : {title:'test'}}),
        URL,AbortController,DOMException,setInterval,clearInterval,setTimeout,clearTimeout});
    script.runInContext(ctx);
    vm.runInContext(runtime,ctx);
    assert.equal(root.NekoYui15.muted,false);
    for (const [day,id,ending,replay=false] of [
        [1,101],[7,712,'1-712'],[7,713,'1-713'],[13,1302,'2-1302'],[13,1303,'2-1303'],
        [7,712,null,true],[13,1303,null,true],[14,1402],
    ]) {
        root.Yui15Lessons[day] = async t=>{
            if (day === 1) state.muted = true;
            assert.equal(root.NekoYui15.muted,true);
            await t.say(id);
        };
        const result = await root.NekoYui15.run(day,{replay});
        assert.deepEqual({...result},ending ? {status:'completed',lastLine:ending} : {status:'completed'});
        assert.equal(root.NekoYui15.active,false);
        assert.equal(root.NekoYui15.muted,true);
    }
});
