'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');

const script = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/yui15/after-bridge.js'), 'utf8'));
const closeEvent = 'neko:yui15-after-close';
const data = (n = 1) => ({
    id:'yui-after-' + String(n).padStart(24,'0'), day:9, line:'By the window?',
    replies:['Half each.', '(Draws a boat.)'], mode:'open'
});
const flush = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise, resolve};
};

// Keep both renderer clocks in step while controlling IPC order separately.
function fixture(t, mode = 'compact', web = false) {
    let now = 10000, serial = 0;
    const tasks = new Map(), traffic = [], hold = new Set();
    const snapshot = {surfaceMode:mode, compactPresentation:mode === 'compact' ? 'expanded' : 'hidden',
        visible:true, suppressions:mode === 'full' ? ['full-selected'] : [], hostSession:'host', epoch:1};
    const schedule = (fn, ms, repeat = false) => {
        tasks.set(++serial, {at:now + ms, fn, repeat:repeat ? ms : 0});
        return serial;
    };
    async function advance(ms) {
        const until = now + ms;
        await flush();
        while (tasks.size) {
            const [id, task] = [...tasks].sort((a,b) => a[1].at - b[1].at)[0];
            if (task.at > until) break;
            now = task.at;
            if (task.repeat) task.at += task.repeat;
            else tasks.delete(id);
            task.fn();
            await flush();
        }
        now = until;
    }
    function page(path, role, rendererId, surface) {
        const dom = new JSDOM('<body><div id="react-chat-window-overlay"><div id="react-chat-window-root">' +
            (surface === 'compact' ? '<div class="compact-chat-surface-frame"></div>' : '<textarea class="composer-input"></textarea>') +
            '</div></div></body>', {url:'http://localhost'+path,runScripts:'outside-only'});
        t.after(() => dom.window.close());
        const w = dom.window;
        w.Date.now = () => now;
        w.setTimeout = (fn, ms) => schedule(fn,ms);
        w.setInterval = (fn, ms) => schedule(fn,ms,true);
        w.clearTimeout = w.clearInterval = id => tasks.delete(id);
        const side = {w, role, rendererId, surface, uid:'fixture', epoch:1, listeners:new Set(),
            shown:[], removed:[], events:[], opened:0,
            emit:(event,detail) => w.dispatchEvent(new w.CustomEvent(event,{detail})),
            start:() => script.runInContext(dom.getInternalVMContext())};
        if (!web) {
            if (role === 'pet') w.__NEKO_IS_ELECTRON_PET__ = true;
            else {
                w.document.body.className = 'neko-electron-runtime';
                w.document.body.dataset.chatHostKind = surface;
            }
        }
        w.appState = {};
        w.appChatAvatarState = {getIdentity:()=>({uid:side.uid,identityEpoch:side.epoch})};
        w.reactChatWindowHost = {getChatSurfaceMode:()=>side.surface, openWindow:()=>{side.opened++;}};
        w.nekoChatSurfaceProtocol = {getLatestSnapshot:()=>snapshot,dispatchCommand:async cmd => {
            assert.deepEqual(structuredClone(cmd), {kind:'get-snapshot'});
            return {accepted:true,snapshot:structuredClone(snapshot)};
        }};
        w.NekoChatWindow = {afterChat:{
            show: value => {side.shown.push(structuredClone(value));return side.show?.(value) ?? true;},
            close: id => side.removed.push(id),
        }};
        w.addEventListener(closeEvent,e=>side.events.push(structuredClone(e.detail)));
        return side;
    }
    const pet = page('/', 'pet', 8, mode);
    const compact = page('/chat', 'compact-chat', 11, 'compact');
    const full = page('/chat_full', 'full-chat', 12, 'full');
    const chat = mode === 'full' ? full : compact;
    const deliver = (side, envelope, patch={}, meta={}) => {
        const copy = structuredClone(envelope);
        Object.assign(copy.payload, patch);
        for (const listener of [...side.listeners]) listener({...copy,...meta});
    };
    if (!web) for (const side of [pet,compact,full]) {
        side.w.nekoCrossWindowBus = {
            subscribe(topic,cb) {
                assert.equal(topic,'interpage');
                side.listeners.add(cb);
                return () => side.listeners.delete(cb);
            },
            publish(topic,payload,{targetScope}) {
                assert.equal(topic,'interpage');
                assert.equal(targetScope, side === pet ? 'chat' : 'pet');
                const envelope = {senderRole:side.role,senderId:side.rendererId,payload:structuredClone(payload)};
                traffic.push(envelope);
                if (!hold.has(payload.kind)) queueMicrotask(() => {
                    for (const target of side === pet ? [compact,full] : [pet]) deliver(target,envelope);
                });
                return {ok:true};
            },
        };
    }
    for (const side of web ? [pet] : [pet,compact,full]) {
        side.start();
        side.w.document.dispatchEvent(new side.w.Event('DOMContentLoaded'));
    }
    const api = pet.w.Yui15AfterBridge;
    const packets = kind => traffic.filter(e=>e.payload.kind===kind);
    return {pet,compact,full,chat,snapshot,api,advance,traffic,hold,packets,deliver,last:k=>packets(k).at(-1)};
}

const mountEvent = 'neko:yui15-story-mounted';
const story = (n = 1, day = 2, branch = 'default') => ({
    ...data(n), day, probeOnly:true,
    sessionId:'icebreaker-yui15-' + day + '-' + branch + '-' + String(n).padStart(32,'0')
});

test('a story probe requires a matching day and a valid opaque story id', async t => {
    const {api,pet,traffic} = fixture(t,'compact',true);
    const payload = story();
    for (const patch of [{sessionId:undefined},{sessionId:''},{sessionId:'icebreaker-day1-candy-X'},
        {sessionId:payload.sessionId.toUpperCase()}, {sessionId:payload.sessionId+'0'},
        {sessionId:payload.sessionId.replace('-default-', '-custom-')}, {day:1},
        {probeOnly:'true'}, {probeOnly:false}, {probeOnly:undefined}]) {
        assert.equal(await api.offer({...payload,...patch}), false);
    }
    assert.deepEqual(pet.shown,[]);
    for (const [i,[day,branch]] of [[1,'ear'],[1,'cushion'],[1,'other'],[2,'default'],[7,'photo'],
        [7,'declined'],[13,'one'],[13,'both'],[15,'A'],[15,'B']].entries()) {
        const offer = story(i+1,day,branch);
        assert.equal(await api.offer({...offer, text:'private', draft:'private'}),true);
        assert.deepEqual(pet.shown.at(-1),offer);
        api.close(offer.id);
    }
    assert.equal(traffic.length,0);
});

for (const web of [true,false]) for (const mode of ['compact','full']) {
    test((web ? 'web ' : 'desktop ') + mode + ' keeps a silent story live through three real mount receipts', async t => {
        const f = fixture(t,mode,web);
        const {api,pet,chat,traffic} = f;
        const host = web ? pet : chat;
        const payload = story(), {id,sessionId} = payload;
        const active = {getActiveSession:()=>({sessionId})};
        for (const page of [pet,host]) {
            page.w.newUserIcebreaker = active;
            page.w.appState.speakerMuted = true;
        }
        assert.equal(await api.offer(payload),true);
        assert.deepEqual(host.shown,[payload]);
        assert.equal(await api.mounted(id,'AAA'),false);
        assert.equal(await api.mounted(story(2).id,'root'),false);
        for (const storyNode of ['root','A','AB']) {
            let done;
            const result = api.mounted(id,storyNode).then(ok => {done = ok;});
            await flush();
            assert.equal(done,undefined,'a probe is not a mounted prompt');
            assert.equal(await api.mounted(id,storyNode),false);
            const detail = {sessionId,storyNode,turn:storyNode === 'root' ? 1 : storyNode.length+1,ok:true,text:'private story response'};
            host.emit(mountEvent,{...detail,ok:1});
            host.emit(mountEvent,{...detail,sessionId:story(2).sessionId});
            host.emit(mountEvent,{...detail,storyNode:'BB'});
            await flush();
            assert.equal(done,undefined);
            host.emit(mountEvent,detail);
            await result;
            assert.equal(done,true);
            const field = host.w.document.getElementById('react-chat-window-root');
            for (const event of ['compositionstart','beforeinput','input','compositionend']) {
                field.dispatchEvent(new host.w.Event(event,{bubbles:true}));
            }
            host.emit('neko:icebreaker-free-text-submitted',detail);
            host.emit('react-chat-window:submit',detail);
            host.emit('neko:user-content-sent',detail);
            await f.advance(5000);
            assert.equal(host.removed.length,0);
            assert.equal(host.w.appState.speakerMuted,true);
        }
        api.close(id);
        await flush();
        assert.deepEqual(host.removed,[id]);
        host.emit(mountEvent,{sessionId,storyNode:'AB',turn:3,ok:true});
        assert.equal(f.packets('mounted').length,web ? 0 : 3);
        assert.equal(pet.listeners.size,0);
        assert.equal(pet.opened + chat.opened,0);
        assert.doesNotMatch(JSON.stringify(traffic),/private story response/);
    });
}

for (const web of [true,false]) for (const mode of ['compact','full']) {
    test((web ? 'web ' : 'desktop ') + mode + ' forwards only the mounted story turn on a real edit signal', async t => {
        const f = fixture(t,mode,web);
        const {api,pet,chat,traffic} = f;
        const host = web ? pet : chat;
        const offer = story(), {sessionId,id} = offer;
        const events = [];
        pet.w.addEventListener('neko:yui15-story-activity', e => events.push(structuredClone(e.detail)));
        const edit = (patch={}) => host.emit('neko:yui15-story-edit',
            {sessionId, storyNode:'root', storyTurn:1, text:'private typed words', ...patch});
        assert.equal(await api.offer(offer),true);
        edit();
        const first = api.mounted(id,'root',undefined,1);
        await flush();
        edit();
        assert.deepEqual(events,[]);
        host.emit(mountEvent,{sessionId,storyNode:'root',turn:1,ok:true});
        assert.equal(await first,true);
        edit();
        await flush();
        assert.deepEqual(events,[{sessionId,storyNode:'root',storyTurn:1}]);
        for (const patch of [{sessionId:'different'}, {storyNode:'B'}, {storyTurn:0}, {storyTurn:'1'}]) edit(patch);
        host.w.document.getElementById('react-chat-window-overlay').hidden = true;
        edit();
        host.w.document.getElementById('react-chat-window-overlay').hidden = false;
        const again = api.mounted(id,'root',undefined,2);
        await flush();
        edit({storyTurn:2});
        edit();
        await flush();
        assert.equal(events.length,1);
        host.emit(mountEvent,{sessionId,storyNode:'root',turn:2,ok:true});
        assert.equal(await again,true);
        edit();
        edit({storyTurn:2});
        await flush();
        assert.deepEqual(events,[{sessionId,storyNode:'root',storyTurn:1},{sessionId,storyNode:'root',storyTurn:2}]);
        api.close(id);
        await flush();
        edit({storyTurn:2});
        await flush();
        assert.equal(events.length,2);
        assert.equal(f.packets('activity').length,web ? 0 : 2);
        assert.doesNotMatch(JSON.stringify(traffic),/private typed words/);
    });
}

test('a delayed or unbound activity packet cannot extend a different visit or a repeated question', async t => {
    const f = fixture(t,'full');
    const {api,pet,chat} = f;
    const offer = story(), {id,sessionId} = offer;
    const events = [];
    pet.w.addEventListener('neko:yui15-story-activity', e => events.push(structuredClone(e.detail)));
    assert.equal(await api.offer(offer),true);
    const mounted = async turn => {
        const result = api.mounted(id,'A',undefined,turn);
        await flush();
        chat.emit(mountEvent,{sessionId,storyNode:'A',turn,ok:true});
        assert.equal(await result,true);
    };
    await mounted(1);
    f.hold.add('activity');
    const edit = {sessionId,storyNode:'A',storyTurn:1};
    pet.emit('neko:yui15-story-edit',edit);
    f.compact.emit('neko:yui15-story-edit',edit);
    assert.equal(f.packets('activity').length,0);
    chat.emit('neko:yui15-story-edit',edit);
    const packet = f.last('activity');
    for (const meta of [{senderId:42},{senderRole:'compact-chat'}]) f.deliver(pet,packet,{},meta);
    for (const patch of [{ticket:'stale'},{uid:'other'},{sessionId:story(2).sessionId},
        {id:data(2).id},{storyNode:'AB'},{storyTurn:2}]) f.deliver(pet,packet,patch);
    assert.deepEqual(events,[]);
    f.deliver(pet,packet,{text:'not for the pet'});
    assert.deepEqual(events,[edit]);
    await mounted(2);
    f.deliver(pet,packet);
    assert.equal(events.length,1);
    api.close(id);
});

test('only the selected bound host can report a story mount, including a negative receipt', async t => {
    const f = fixture(t,'full');
    const {api,chat,compact,pet} = f;
    const payload = story(), {id,sessionId} = payload;
    assert.equal(await api.offer(payload),true);
    f.hold.add('mounted');
    let done;
    const result = api.mounted(id,'root').then(ok => { done = ok; });
    const report = {sessionId,storyNode:'root',turn:1,ok:true};
    compact.emit(mountEvent,report);
    pet.emit(mountEvent,report);
    assert.equal(f.packets('mounted').length,0);
    chat.emit(mountEvent,report);
    await flush();
    const packet = f.last('mounted');
    f.deliver(pet,packet,{}, {senderId:10000});
    f.deliver(pet,packet,{}, {senderRole:'compact-chat'});
    for (const patch of [{id:data(2).id},{ticket:'wrong'},{uid:'wrong'},{storyNode:'A'},
        {sessionId:story(2).sessionId},{ok:'true'}]) f.deliver(pet,packet,patch);
    await flush();
    assert.equal(done,undefined);
    f.deliver(pet,packet);
    await result;
    assert.equal(done,true);
    const next = api.mounted(id,'A');
    f.deliver(pet,packet);
    chat.emit(mountEvent,{...report,storyNode:'A',turn:2,ok:false});
    await flush();
    f.deliver(pet,f.last('mounted'));
    assert.equal(await next,false);
    api.close(id);
    await flush();
    assert.equal(pet.listeners.size,0);
});

test('mount waits stop on cancellation, timeout, host loss, ordinary submit and identity or session change', async t => {
    for (const why of ['close','offer-abort','wait-abort','timeout','pagehide','submit','identity','session','voice','hidden']) {
        const f = fixture(t);
        const {api,pet,chat} = f;
        const payload = story(), {id,sessionId} = payload;
        const owner = new pet.w.AbortController(), waiter = new pet.w.AbortController();
        assert.equal(await api.offer(payload,owner.signal),true);
        const result = api.mounted(id,'root',waiter.signal);
        switch (why) {
            case 'close': api.close(id); break;
            case 'offer-abort': owner.abort(); break;
            case 'wait-abort': waiter.abort(); break;
            case 'timeout': await f.advance(3100); break;
            case 'pagehide': chat.emit('pagehide'); break;
            case 'submit': chat.emit('react-chat-window:submit',{requestId:'ordinary',text:'private'}); break;
            case 'identity': chat.epoch++; chat.emit('chat-avatar-display-updated'); break;
            case 'session': pet.w.newUserIcebreaker = {getActiveSession:()=>({sessionId:story(2).sessionId})}; break;
            case 'voice': chat.w.appState.voiceChatActive = true; break;
            case 'hidden': f.snapshot.visible = false; break;
        }
        chat.emit(mountEvent,{sessionId,storyNode:'root',turn:1,ok:true});
        assert.equal(await result,false,why);
        api.close(id);
        await flush();
        assert.equal(pet.listeners.size,0,why);
        assert.equal(await api.mounted(id,'root'),false,why);
        assert.doesNotMatch(JSON.stringify(f.traffic),/private/);
    }
});

test('late subscriptions and cancelled receipts cannot validate a new wait', async t => {
    const f = fixture(t);
    const {api,pet,chat} = f;
    const payload = story(), {id,sessionId} = payload;
    assert.equal(await api.offer(payload),true);
    f.hold.add('watch');
    const cancel = new pet.w.AbortController();
    const first = api.mounted(id,'root',cancel.signal);
    const stale = f.last('watch');
    cancel.abort();
    assert.equal(await first,false);
    await flush();
    f.deliver(chat,stale);
    chat.emit(mountEvent,{sessionId,storyNode:'root',turn:1,ok:true});
    assert.equal(f.packets('mounted').length,0);
    await f.advance(10);
    const next = api.mounted(id,'root');
    f.deliver(chat,f.last('watch'));
    assert.equal(f.packets('mounted').length,0);
    chat.emit(mountEvent,{sessionId,storyNode:'root',turn:2,ok:true});
    assert.equal(await next,true);

    let done;
    const again = api.mounted(id,'root').then(ok=>{done=ok;});
    f.deliver(chat,f.last('watch'));
    f.deliver(pet,f.last('mounted'));
    await flush();
    assert.equal(done,undefined);
    chat.emit(mountEvent,{sessionId,storyNode:'root',turn:3,ok:false});
    await again;
    assert.equal(done,false);
    api.close(id);
});

test('ordinary submits still retire a current story and a rejected publication releases its wait', async t => {
    for (const web of [true,false]) {
        const f = fixture(t,'compact',web);
        const {api,pet,chat} = f;
        const host = web ? pet : chat;
        const payload = story(), {id,sessionId} = payload;
        host.w.newUserIcebreaker = {getActiveSession:()=>({sessionId})};
        assert.equal(await api.offer(payload),true);
        const root = api.mounted(id,'root');
        host.emit(mountEvent,{sessionId,storyNode:'root',turn:1,ok:true});
        assert.equal(await root,true);
        const wait = api.mounted(id,'B');
        host.emit('react-chat-window:submit',{requestId:'real',text:'private'});
        assert.equal(await wait,false);
        await flush();
        assert.deepEqual(host.removed,[id]);
        assert.equal(pet.listeners.size,0);
        assert.doesNotMatch(JSON.stringify(f.traffic),/private/);
    }
    const {api,pet} = fixture(t);
    const payload = story();
    assert.equal(await api.offer(payload),true);
    const bus = pet.w.nekoCrossWindowBus;
    const original = bus.publish;
    bus.publish = () => ({ok:false});
    assert.equal(await api.mounted(payload.id,'root'),false);
    bus.publish = original;
    api.close(payload.id);
    assert.equal(pet.listeners.size,0);
});

test('a reopened node accepts only its own renderer turn even if the watch arrives late', async t => {
    for (const web of [true,false]) {
        const f = fixture(t,'compact',web);
        const {api,pet,chat} = f;
        const target = web ? pet : chat;
        const payload = story(), {id,sessionId} = payload;
        const root = {sessionId,storyNode:'root',ok:true};
        assert.equal(await api.offer(payload),true);
        for (const bad of [0,-1,1.5,null,'1',Number.MAX_SAFE_INTEGER+1]) {
            assert.equal(await api.mounted(id,'root',undefined,bad),false);
        }
        const first = api.mounted(id,'root',undefined,1);
        target.emit(mountEvent,{...root,turn:1});
        assert.equal(await first,true);
        const old = f.last('mounted');
        assert.equal(await api.mounted(id,'root',undefined,1),false);
        f.hold.add('watch');
        const reopened = api.mounted(id,'root',undefined,2);
        await f.advance(16);
        target.emit(mountEvent,{...root,turn:2});
        target.emit(mountEvent,{...root,turn:2,ok:false});
        target.emit(mountEvent,{...root,turn:1,ok:false});
        target.emit(mountEvent,{...root,storyNode:'A',turn:2,ok:false});
        if (!web) f.deliver(chat,f.last('watch'));
        await f.advance(3100);
        assert.equal(await reopened,true);
        if (!web) assert.equal(f.last('mounted').payload.turn,2);
        let result;
        const third = api.mounted(id,'root',undefined,3).then(ok=>{result=ok;});
        if (!web) {
            f.deliver(chat,f.last('watch'));
            f.deliver(pet,old);
        }
        for (const turn of [undefined,1,2,0,'3',3.1,null]) target.emit(mountEvent,{...root,turn});
        await flush();
        assert.equal(result,undefined);
        target.emit(mountEvent,{...root,turn:3,ok:false});
        await third;
        assert.equal(result,false);
        api.close(id);
    }
});

test('the web uses the mounted capsule or full chat and keeps local close events local', async t => {
    for (const mode of ['compact','full']) {
        const {pet,api,traffic} = fixture(t,mode,true);
        const payload = {...data(),line:'',mode:'fold'};
        assert.equal(await api.offer({...payload,draft:'private'}), true);
        assert.deepEqual(pet.shown,[payload]);
        assert.equal(pet.opened,0);
        assert.equal(pet.w.document.activeElement,pet.w.document.body);
        pet.emit(closeEvent,{id:payload.id,reason:'edit'});
        api.close(payload.id);
        assert.deepEqual(pet.events,[{id:payload.id,reason:'edit'}]);
        assert.deepEqual(pet.removed,[]);
        assert.deepEqual(traffic,[]);
    }
});

test('a real submission blocks the pre-send gap and the pending response in either composer', async t => {
    for (const web of [true, false]) for (const mode of ['compact','full']) {
        const f = fixture(t,mode,web);
        const host = web ? f.pet : f.chat;
        const detail = {requestId:'local-user-id',text:'private composer body'};
        host.emit('react-chat-window:submit',detail);
        await f.advance(850);
        assert.equal(await f.api.offer(data()),false);
        host.emit('neko:user-content-sent',detail);
        host.w.appState.pendingTextTurnSubmitAt = host.w.Date.now();
        await f.advance(500);
        assert.equal(await f.api.offer(data(2)),false);
        assert.equal(host.shown.length,0);
        assert.doesNotMatch(JSON.stringify(f.traffic),/private composer body|local-user-id/);
        host.w.appState.pendingTextTurnSubmitAt = 0;
        assert.equal(await f.api.offer(data(3)),true);
        f.api.close(data(3).id);
    }
});

test('a busy previous surface can veto a probe across compact/full switching, never a confirmed offer', async t => {
    for (const mode of ['compact','full']) {
        const f = fixture(t,mode);
        const old = mode === 'full' ? f.compact : f.full;
        old.w.appState.pendingTextTurnSubmitAt = old.w.Date.now();
        assert.equal(await f.api.offer(data()),false);
        await flush();
        const busy = f.last('submitting');
        assert.deepEqual(busy.payload,{action:'yui15_after_chat',kind:'submitting',id:data().id,uid:old.uid});
        assert.equal(f.chat.shown.length,0);
        old.w.appState.pendingTextTurnSubmitAt = 0;
        assert.equal(await f.api.offer(data(2)),true);
        f.deliver(f.pet,busy);
        f.deliver(f.pet,busy,{id:data(2).id});
        assert.deepEqual(f.pet.events,[]);
        assert.deepEqual(f.chat.removed,[]);
        f.api.close(data(2).id);
        await flush();
        old.uid = 'another-character';
        old.w.appState.pendingTextTurnSubmitAt = old.w.Date.now();
        assert.equal(await f.api.offer(data(3)),true);
        f.api.close(data(3).id);
    }
});

test('a single desktop renderer proceeds at once and a missing peer never stalls the selected chat', async t => {
    for (const shell of ['single','legacy','unloaded','failed-ack']) {
        const f = fixture(t);
        f.hold.add('idle');
        const bus = f.pet.w.nekoCrossWindowBus, publish = bus.publish;
        bus.publish = (topic,payload,options) => {
            const sent = publish(topic,payload,options);
            if (payload.kind !== 'probe' || shell === 'legacy') return sent;
            const deliveredRoles = shell==='single' ? ['compact-chat'] : ['compact-chat','full-chat'];
            sent.ack = shell==='failed-ack' ? Promise.reject(new Error('preload gone')) :
                Promise.resolve({ok:true,deliveredRoles});
            return sent;
        };
        const result = f.api.offer(data());
        await flush();
        if (shell !== 'single') {
            await f.advance(124);
            assert.equal(f.chat.shown.length,0,shell);
            await f.advance(1);
        }
        assert.equal(await result,true,shell);
        assert.equal(f.chat.shown.length,1);
        f.api.close(data().id);
        await flush();
        assert.equal(f.pet.listeners.size,0);
    }
});

test('a delayed pending response from the old page wins before any text is offered', async t => {
    const f = fixture(t);
    f.hold.add('submitting');
    f.full.emit('react-chat-window:submit',{requestId:'slow-input',text:'private'});
    const result = f.api.offer(data());
    await f.advance(100);
    const busy = f.last('submitting');
    assert.equal(f.packets('ready').length,1);
    assert.equal(f.packets('offer').length,0);
    f.deliver(f.pet,busy);
    assert.equal(await result,false);
    await f.advance(2000);
    assert.equal(f.packets('offer').length,0);
    assert.deepEqual(f.chat.shown,[]);
    assert.equal(f.pet.listeners.size,0);
    assert.doesNotMatch(JSON.stringify(f.traffic),/slow-input|private/);
});

test('ordinary text already sent without a submit event blocks until reply or expiry, not forever', async t => {
    const f = fixture(t,'full');
    f.chat.emit('neko:user-content-sent',{requestId:'child-only',text:'private'});
    f.chat.w.appState.pendingTextTurnSubmitAt = f.chat.w.Date.now();
    await f.advance(350);
    assert.equal(await f.api.offer(data()),false);
    await f.advance(15000);
    assert.equal(await f.api.offer(data(2)),true);
    f.chat.emit('react-chat-window:submit',{requestId:'immediate'});
    await flush();
    assert.deepEqual(f.pet.events,[{id:data(2).id,reason:'edit'}]);
    assert.doesNotMatch(JSON.stringify(f.traffic),/private|immediate|child-only/);
});

test('a slow text start cannot invite an offer but a completed or abandoned submit is not sticky', async t => {
    const f = fixture(t);
    const {chat,api} = f;
    chat.w.appButtons = {_textSessionStartPromise:deferred().promise};
    chat.emit('react-chat-window:submit',{requestId:'slow'});
    await f.advance(16000);
    assert.equal(await api.offer(data()),false);
    chat.w.appButtons._textSessionStartPromise = null;
    assert.equal(await api.offer(data(2)),true);
    api.close(data(2).id);
    await flush();
    // sendTextPayload may dispatch synchronously before dispatchHostEvent('submit').
    chat.emit('neko:user-content-sent',{requestId:'fast'});
    chat.w.appState.pendingTextTurnSubmitAt = chat.w.Date.now();
    chat.emit('react-chat-window:submit',{requestId:'fast'});
    await flush();
    chat.w.appState.pendingTextTurnSubmitAt = 0;
    assert.equal(await api.offer(data(3)),true);
    api.close(data(3).id);
    await flush();
    chat.emit('react-chat-window:submit',{requestId:'old'});
    chat.emit('react-chat-window:submit',{requestId:'later'});
    chat.emit('neko:user-content-sent',{requestId:'old'});
    await flush();
    assert.equal(await api.offer(data(4)),false);
    chat.epoch++;
    assert.equal(await api.offer(data(5)),true);
    api.close(data(5).id);
});

test('practice submits and the candy prompt cannot suppress the next ordinary offer', async t => {
    const f = fixture(t);
    const root = f.chat.w.document.getElementById('react-chat-window-root');
    for (const day of [7,12]) {
        root.setAttribute('data-yui15-practice','');
        f.chat.emit('react-chat-window:submit',{requestId:'practice-' + day});
        root.removeAttribute('data-yui15-practice');
        assert.equal(await f.api.offer({...data(day),day}),true);
        f.api.close(data(day).id);
        await flush();
    }
    f.chat.w.newUserIcebreaker = {getActiveSession:()=>({})};
    f.chat.emit('react-chat-window:submit',{requestId:'candy'});
    f.chat.emit('neko:icebreaker-free-text-submitted',{text:'private candy draft'});
    f.chat.w.newUserIcebreaker = null;
    assert.equal(await f.api.offer({...data(),day:1}),true);
    assert.equal(f.packets('submitting').length,0);
    assert.equal(JSON.stringify(f.traffic).includes('private candy draft'),false);
    f.api.close(data().id);
});

test('submitting while the offer or React visibility is in flight retires that ID', async t => {
    for (const stage of ['offer','render']) {
        const f = fixture(t);
        const gate = deferred();
        if (stage === 'offer') f.hold.add('offer');
        f.chat.show = () => gate.promise;
        const result = f.api.offer(data());
        await flush();
        f.chat.emit('react-chat-window:submit',{requestId:'ordinary',text:'private input'});
        assert.equal(await result,false);
        f.deliver(f.chat,f.last('offer'));
        gate.resolve(true);
        await flush();
        assert.equal(f.packets('visible').length,0);
        assert.equal(f.chat.shown.length,stage==='offer' ? 0 : 1);
        assert.equal(f.pet.listeners.size,0);
        assert.equal(JSON.stringify(f.traffic).includes('private input'),false);
    }
});

test('invalid IDs, modes and draft-shaped values never reach React', async t => {
    const {pet,api} = fixture(t,'compact',true);
    for (const patch of [{id:'old'}, {day:0}, {day:16}, {day:3.5}, {mode:'hidden'},
        {line:{}}, {line:'x'.repeat(513)}, {replies:['one']}, {replies:['a',' ']}, {replies:new Array(2)}]) {
        assert.equal(await api.offer({...data(),...patch}), false);
    }
    assert.deepEqual(pet.shown,[]);
});

for (const mode of ['compact','full']) {
    test('only the selected ' + mode + ' host can acknowledge visibility and return the close reason', async t => {
        const f = fixture(t,mode);
        const {pet,chat,api,traffic,compact,full} = f;
        const other = chat === compact ? full : compact;
        for (const [i,reason] of ['edit','picked','dismissed','busy','hidden'].entries()) {
            const value = {...data(i+1), mode:i % 2 ? 'open' : 'one'};
            const shown = deferred();
            chat.show = () => shown.promise;
            let result;
            api.offer({...value, editor:'private-typed-content'}).then(ok=>result=ok);
            await flush();
            assert.equal(result,undefined);
            assert.deepEqual(chat.shown.at(-1), value);
            assert.deepEqual(other.shown,[]);
            shown.resolve(true);
            await flush();
            assert.equal(result,true);
            await f.advance(5000);
            assert.deepEqual(chat.removed,[]);
            chat.emit(closeEvent,{id:value.id,reason,draft:'private-typed-content'});
            await flush();
            assert.deepEqual(pet.events.at(-1),{id:value.id,reason});
            assert.equal(pet.events.length,i+1);
        }
        assert.equal(JSON.stringify(traffic).includes('private-typed-content'),false);
        assert.equal(f.packets('offer').length,5);
        assert.equal(pet.listeners.size,0);
        assert.equal(pet.opened+compact.opened+full.opened,0);
    });
}

test('user-closed, minimized, suppressed, leased and read-only surfaces are not opened', async t => {
    for (const patch of [{visible:false},{suppressions:['full-selected']},{compactPresentation:'minimized-self-ball'},
        {compactPresentation:'minimized-external-ball'},{suppressions:['user-closed']},
        {ownerLease:{owner:'game'}},{activeGameRoute:{active:true}}]) {
        const f = fixture(t);
        Object.assign(f.snapshot, patch);
        assert.equal(await f.api.offer(data()),false);
        assert.deepEqual(f.traffic,[]);
        assert.equal(f.chat.opened,0);
    }
    const f = fixture(t,'compact',true);
    f.pet.w.document.getElementById('react-chat-window-overlay').hidden = true;
    assert.equal(await f.api.offer(data()),false);
    f.pet.w.document.getElementById('react-chat-window-overlay').hidden = false;
    f.pet.w.nekoTerminalControl = {isReadonly:()=>true};
    assert.equal(await f.api.offer(data(2)),false);
    assert.deepEqual(f.pet.shown,[]);
});

test('wrong owner, identity, ticket and late duplicate packets cannot paint or close another offer', async t => {
    const f = fixture(t);
    for (const cmd of ['offer','visible']) f.hold.add(cmd);
    const result = f.api.offer(data());
    await flush();
    const offer = f.last('offer');
    f.deliver(f.chat,offer,{}, {senderId:99});
    f.deliver(f.chat,offer,{}, {senderRole:'full-chat'});
    for (const patch of [{id:data(2).id},{ticket:'wrong'},{uid:'other'},{mode:'wrong'}]) f.deliver(f.chat,offer,patch);
    assert.equal(f.chat.shown.length,0);
    f.deliver(f.chat,offer);
    f.deliver(f.chat,offer);
    await flush();
    const shown = f.last('visible');
    f.deliver(f.pet,shown,{}, {senderId:99});
    f.deliver(f.pet,shown,{kind:'closed',reason:'picked',ticket:'wrong'});
    assert.deepEqual(f.pet.events,[]);
    f.deliver(f.pet,shown);
    assert.equal(await result,true);
    f.deliver(f.chat,offer,{kind:'close',ticket:'wrong'});
    f.deliver(f.pet,shown,{kind:'closed',reason:'not-a-reason'});
    assert.deepEqual(f.chat.removed,[]);
    f.api.close(data().id);
    f.api.close(data().id);
    await flush();
    f.deliver(f.chat,f.last('probe'));
    f.deliver(f.chat,offer);
    assert.equal(f.chat.shown.length,1);
    assert.deepEqual(f.chat.removed,[data().id]);
    assert.deepEqual(f.pet.events,[]);
});

test('abort while React is waiting revokes the offer and cannot resurrect it on late success', async t => {
    const f = fixture(t);
    const gate = deferred(), controller = new f.pet.w.AbortController();
    f.chat.show = () => gate.promise;
    const result = f.api.offer(data(),controller.signal);
    await flush();
    controller.abort();
    assert.equal(await result,false);
    await flush();
    assert.deepEqual(f.chat.removed,[data().id]);
    f.chat.show = () => true;
    assert.equal(await f.api.offer(data(2)),true);
    gate.resolve(true);
    await flush();
    assert.equal(f.packets('visible').length,1);
    assert.ok(f.chat.removed.every(id=>id===data().id));
    f.api.close(data(2).id);
});

test('a lost chat or Pet eventually withdraws the other end without sending an editor value', async t => {
    const f = fixture(t);
    assert.equal(await f.api.offer(data()),true);
    for (const kind of ['ping','alive','close','closed']) f.hold.add(kind);
    await f.advance(6500);
    assert.deepEqual(f.chat.removed,[data().id]);
    assert.deepEqual(f.pet.events,[{id:data().id,reason:'hidden'}]);
    assert.equal(f.pet.listeners.size,0);
});

test('wrong UID, a missing host and an unconfirmed React mount all fail by the same deadline', async t => {
    for (const why of ['uid','role','disconnected','pending','rejected','hidden']) {
        const f = fixture(t);
        if (why==='uid') f.chat.uid='different';
        if (why==='role') f.chat.w.nekoWindowRole={pinnedUid:'different'};
        if (why==='disconnected') f.hold.add('ready');
        if (why==='pending') f.chat.show = () => new Promise(()=>{});
        if (why==='rejected') f.chat.show = () => false;
        if (why==='hidden') f.chat.w.document.getElementById('react-chat-window-overlay').hidden=true;
        let result;
        f.api.offer(data()).then(ok=>result=ok);
        await f.advance(1800);
        assert.equal(result,false,why);
        assert.equal(f.pet.listeners.size,0);
        assert.equal(f.chat.opened,0);
        assert.equal(f.chat.shown.length,['pending','rejected'].includes(why)?1:0);
    }
});

test('aborting a confirmed offer withdraws exactly once and cannot dismiss a fresh ID', async t => {
    const f = fixture(t);
    const abort = new f.pet.w.AbortController();
    assert.equal(await f.api.offer(data(),abort.signal),true);
    const old = f.last('visible');
    abort.abort();
    f.api.close(data().id);
    await flush();
    assert.deepEqual(f.chat.removed,[data().id]);
    assert.equal(await f.api.offer(data(2),abort.signal),false);
    assert.equal(await f.api.offer(data(2)),true);
    f.deliver(f.pet,old,{kind:'closed',reason:'edit'});
    f.chat.emit(closeEvent,{id:data().id,reason:'picked'});
    await flush();
    assert.deepEqual(f.pet.events,[]);
    f.chat.emit(closeEvent,{id:data(2).id,reason:'dismissed'});
    await flush();
    assert.deepEqual(f.pet.events,[{id:data(2).id,reason:'dismissed'}]);
});

test('a delayed snapshot cannot target a later identity, and a reloaded page cannot replay the old offer', async t => {
    const f = fixture(t);
    const get = f.pet.w.nekoChatSurfaceProtocol.dispatchCommand;
    const pending = deferred();
    f.pet.w.nekoChatSurfaceProtocol.dispatchCommand = () => pending.promise;
    const result = f.api.offer(data());
    f.pet.epoch++;
    pending.resolve({accepted:true,snapshot:f.snapshot});
    assert.equal(await result,false);
    assert.equal(f.traffic.length,0);
    f.pet.w.nekoChatSurfaceProtocol.dispatchCommand = get;
    assert.equal(await f.api.offer(data(2)),true);
    const offer = f.last('offer');
    f.chat.emit('pagehide');
    await flush();
    assert.deepEqual(f.pet.events,[{id:data(2).id,reason:'hidden'}]);
    assert.equal(f.chat.listeners.size,0);
    f.chat.w.dispatchEvent(new f.chat.w.PageTransitionEvent('pageshow',{persisted:true}));
    assert.equal(f.chat.listeners.size,1);
    f.deliver(f.chat,offer);
    assert.equal(f.chat.shown.length,1);
    assert.equal(await f.api.offer(data(3)),true);
    f.chat.uid='switched';
    f.chat.emit('chat-avatar-display-updated');
    await flush();
    assert.deepEqual(f.chat.removed,[data(2).id,data(3).id]);
    assert.deepEqual(f.pet.events.at(-1),{id:data(3).id,reason:'busy'});
});
