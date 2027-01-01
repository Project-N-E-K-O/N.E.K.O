'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { JSDOM } = require('jsdom');
const source = fs.readFileSync(path.resolve(__dirname, '../../static/tutorial/yui15/relay.js'), 'utf8');

// Exercise the production relay across two independent window contexts.
// JSDOM has no native pointer. Deliver the capture callbacks directly so
// synthetic DOM clicks still cannot pass the relay's trusted-input check.
function fixture(t) {
    const peers = new Set(), messages = [];
    class Bus {
        constructor() { peers.add(this); }
        postMessage(message) {
            messages.push(message);
            for (const peer of peers) if (peer !== this) queueMicrotask(() => {
                if (peers.has(peer)) peer.onmessage?.({data:structuredClone(message)});
            });
        }
        close() { peers.delete(this); }
    }

    function page(route, html) {
        const {window:w} = new JSDOM(html, {runScripts:'outside-only', pretendToBeVisual:true,
            url:'http://localhost' + route});
        const close = w.close.bind(w);
        t.after(close);
        const observed = [];
        const listen = w.addEventListener.bind(w);
        w.addEventListener = (type, fn, options) => {
            if (options?.capture) observed.push({type, fn, signal:options.signal});
            return listen(type, fn, options);
        };
        w.BroadcastChannel = Bus;
        w.requestAnimationFrame = () => 1;
        w.HTMLElement.prototype.checkVisibility = () => true;
        w.HTMLElement.prototype.getClientRects = () => [{}];
        w.performance.getEntriesByType = () => [{type:'navigate'}];
        let exits = 0;
        w.close = () => { exits++; w.dispatchEvent(new w.Event('pagehide')); };
        w.eval(source);
        return {
            w, exits:()=>exits,
            input(type, selector) {
                const target = w.document.querySelector(selector);
                assert.ok(target, selector);
                for (const listener of observed.slice()) {
                    if (listener.type === type && !listener.signal?.aborted) listener.fn({type, isTrusted:true, target});
                }
            }
        };
    }
    const home = page('/', '<div id="neko-settings-window"><button class="nk-set__card">' +
        '<span data-i18n="avatarMenu.settings.character.card"></span></button></div>');
    const run = new home.w.AbortController();
    t.after(()=>run.abort());
    async function navigate({reused=false, day10=true} = {}) {
        const clicked = home.w.NekoYui15Relay.wait({page:'settings', target:'card',
            cardVisit:day10, runSignal:run.signal});
        home.input('click', '.nk-set__card');
        assert.equal(await clicked, true);
        const child = page('/character_card_manager', '<div id="catgirl-panel-wrapper" data-catgirl-name="actor">' +
            '<button data-i18n="character.editCardFace"></button><input></div>');
        Object.defineProperty(child.w.performance, 'timeOrigin', {value:reused ? 1 : Date.now()+1});
        const opening = home.w.NekoYui15Relay.wait({page:'character', target:'maker', runSignal:run.signal});
        // A first visit collects offers for 150ms before picking the client.
        for (let i=0; i<50 && !messages.some(m=>m.kind==='show'); i++) {
            await new Promise(resolve=>setTimeout(resolve,10));
        }
        assert.ok(messages.some(m=>m.kind==='show'));
        child.input('click','button');
        assert.equal(await opening,true);
        return child;
    }
    return {navigate, messages, run, back:()=>home.w.NekoYui15Relay.returnFromCard(run.signal)};
}

test('10 releases the new manager on pagehide before a deferred profile guide can resume', async t => {
    const f = fixture(t);
    const child = await f.navigate();
    let resumed = false;
    child.w.addEventListener('neko:click-guide-window-inspection', () => { resumed = true; });
    assert.equal(await f.back(), true);
    assert.notEqual(await f.back(), true);
    assert.equal(child.exits(),1);
    assert.equal(f.messages.filter(m=>m.kind==='card-returned').length,1);
    f.run.abort();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(resumed,false);
});

for (const condition of ['reused', 'edited', 'new draft', 'modal', 'navigation', 'other visit', 'cancelled']) {
    test('10 leaves a manager with ' + condition + ' intact', async t => {
        const f = fixture(t);
        const child = await f.navigate({reused:condition==='reused', day10:condition!=='other visit'});
        if (condition==='edited') child.input('input','input');
        if (condition==='new draft') child.w.hasUnsavedNewCatgirlDraft = () => true;
        if (condition==='modal') child.w.document.body.insertAdjacentHTML('beforeend','<dialog open></dialog>');
        if (condition==='navigation') child.w.history.pushState({},'', '/elsewhere');
        if (condition==='cancelled') f.run.abort();
        assert.notEqual(await f.back(), true);
        f.run.abort();
        await new Promise(resolve=>setImmediate(resolve));
        assert.equal(child.exits(),0);
        assert.equal(child.w.document.documentElement.hasAttribute('data-neko-click-guide-inspection'),false);
    });
}
