'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '../..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const load = file => JSON.parse(read('static/tutorial/yui15/' + file + '.json'));
const langs = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'es', 'pt', 'ru'];
const custom = '/api/characters/master/avatar/image?v=' + 'a'.repeat(32);
const preset = '/static/assets/user-avatars/cartoon-boy.webp';
const dom = html => new JSDOM(html, {url:'http://localhost/', runScripts:'outside-only'});

// Exercise the real line renderer with the template's actual DOM. The isolated
// route has no row-transition, role library, storage, network or chat adapters.
function practice(lang) {
    const {window:w} = dom(read('templates/memory_browser.html'));
    const d = w.document;
    d.documentElement.setAttribute('data-yui15-practice','');
    w.NekoIcons = { create: () => d.createElement('i') };
    w.fetch = w.BroadcastChannel = () => assert.fail('No memory API or subscriptions');
    w.eval(read('static/js/memory_browser/recent-practice.js'));
    w.eval(read('static/js/memory_browser.js'));
    const copy = load('lessons/07/' + lang);
    const {before,after} = copy.labels;
    const progress = w.mountRecentPractice({before,after,lang,strings:copy.editor,hint:copy.steps.edit[1]});
    const item = s => d.querySelector(s);
    item('#memory-tab-recent').click();
    assert.equal(progress().opened,true);
    assert.equal(item('.chat-bubble').textContent,before);
    assert.equal(item('.delete-btn'),null);
    function edit(value) {
        item('.edit-btn').click();
        const input = item('textarea');
        assert.equal(input.value,before);
        input.value = value;
        input.dispatchEvent(new w.Event('input'));
        return item('[data-recent-focus$=":done"]');
    }
    assert.ok(edit('...').disabled);
    item('[data-recent-focus$=":cancel"]').click();
    edit(after).click();
    assert.equal(item('.chat-bubble').textContent,after);
    assert.equal(progress().saved,false);
    item('#discard-memory-btn').click();
    assert.equal(item('.chat-bubble').textContent,before);
    edit(after).click();
    item('#save-memory-btn').click();
    assert.deepEqual(Object.keys(progress()).sort(), ['opened','saved']);
    assert.equal(progress().saved,true);
    w.close();
}

async function run(day, opts = {}) {
    const {window:w} = dom('');
    const {document:d} = w;
    const lang = opts.lang || 'zh-CN';
    const key = '0' + day;
    const copy = load('lessons/' + key + '/' + lang);
    const lines = load('dialogue/' + lang);
    const said = [], visits = [], notes = [], images = [], downloads = [], choices = [], names = [];
    const signal = new w.AbortController();
    const url = opts.url === undefined ? custom : opts.url;
    let props = 0, opened = false, saved = false, chat = false;
    w.Yui15Lessons = {};
    w.appUserAvatar = {getUrl() { return url; }};
    w.Image = class {
        set src(src) {
            images.push(src); this.url = src;
            this.naturalHeight = this.naturalWidth = 210;
            if (opts.denied) this.onerror(); else this.onload();
        }
        getAttribute() { return this.url; }
        removeAttribute() {}
    };
    w.Path2D = class {};
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, {
        get: (_,k) => k === 'createLinearGradient' ? () => ({addColorStop() {}}) : () => {}
    });
    w.HTMLCanvasElement.prototype.toDataURL = () => 'data:image/png;base64,AA==';
    w.HTMLAnchorElement.prototype.click = function () { downloads.push(this.download); };
    w.eval(read('static/tutorial/yui15/lessons/' + key + '.js'));
    const line = id => lines[(day === 7 ? '1-' : '2-') + id]?.text;
    const check = name => assert.equal(copy.steps[name]?.length, 2, name);
    const t = {
        copy, lang, signal:signal.signal, line,
        label(name) { assert.ok(copy.labels[name]); return copy.labels[name]; },
        async say(id) {
            assert.ok(line(id), 'missing voice ' + id);
            said.push(id);
            if (opts.interrupt === id) signal.abort();
        },
        prop(el) {
            props++;
            d.body.append(el);
            if (el.tagName === 'IFRAME') {
                assert.equal(el.getAttribute('src'), '/memory_browser?yui15_practice=1');
                if (!opts.unavailable) el.contentWindow.mountRecentPractice = input => {
                    assert.equal(input.before,copy.labels.before);
                    assert.equal(input.after,copy.labels.after);
                    return () => ({ opened,saved });
                };
            }
            return () => {
                if (el.tagName === 'FIGURE') names.push(el.lastChild.textContent);
                el.remove();
                --props;
            };
        },
        find: selector => selector === '#neko-settings-window' &&
            (opts.alreadyOpen || (opts.panel && visits.length)) ? {} : null,
        waitFor: async f => f(),
        async act(name, target, options = {}) {
            assert.equal(chat,false,'the original editor must be reachable');
            check(name);
            if (name === opts.skip) return false;
            if (name === 'memory') assert.equal(options.block,true);
            if (name === 'recent' || name === 'edit') {
                assert.equal(target.tagName, 'IFRAME');
                assert.equal(options.until(),false);
                assert.equal(options.guard(),false);
                if (name === 'recent') opened = true; else saved = true;
                return options.until();
            }
            return true;
        },
        async choice(name, ids) {
            check(name);
            choices.push(name);
            for (const id of ids) assert.ok(copy.labels[id]);
            return opts[name] || ids[ids.length - 1];
        },
        async practice(name, data) {
            check(name); chat = true;
            if (data.action === 'view') {
                assert.equal(data.messages[0].text,copy.labels.before);
                return {ok:true};
            }
            assert.equal(data.action,'choice');
            if (opts.noChat) return null;
            assert.ok(data.choices.some(item => item.id === opts.answer));
            return {ok:true,choiceId:opts.answer};
        },
        async closeChat() { chat = false; },
        async note(name) { check(name); notes.push(name); },
        async settings(star, settings) {
            assert.equal(chat,false,'return the name choice before opening Settings');
            check(star); check(settings);
            return star !== opts.skip && settings !== opts.skip;
        },
        async relay(name, route, options) {
            assert.equal(chat,false,'the profile handoff must leave the composer closed');
            check(name); visits.push([route,options.target]);
            assert.deepEqual(Object.keys(options).filter(k => k !== 'timeout'), ['target']);
            return name !== opts.skip;
        }
    };
    try { await w.Yui15Lessons[day](t); }
    finally { w.close(); }
    assert.equal(props,0);
    assert.equal(chat,false);
    return { said, visits, notes, images, downloads, choices, names };
}

for (const lang of langs) {
    test(lang + ' • isolated original recent editor, cancel, discard, save', () => practice(lang));
    test(lang + ' • voice, copy, both poses and both example signatures', async () => {
        for (const day of ['07','08']) {
            const copy = load('lessons/' + day + '/' + lang);
            const ref = load('lessons/' + day + '/zh-CN');
            for (const key of Object.keys(ref)) {
                if (typeof ref[key] === 'object') assert.deepEqual(Object.keys(copy[key]),Object.keys(ref[key]));
            }
            assert.doesNotMatch(JSON.stringify(copy),/undefined|主人|搭档|老师/);
            for (const tuple of Object.values(copy.steps)) assert.ok(tuple.length === 2 && tuple.every(s => s.trim()));
        }
        const photo = await run(7,{lang,answer:'heart',count:'shoot',photo:'save'});
        assert.deepEqual(photo.said,[716,702,703,704,705,706,707,715,710,711,712]);
        assert.deepEqual(photo.images,[custom,'/static/assets/ui/yui-lean.png']);
        assert.deepEqual(photo.downloads,[load('lessons/07/' + lang).labels.download]);
        const fierce = await run(7,{lang,answer:'fierce',count:'shoot',url:preset});
        assert.deepEqual(fierce.said.slice(-4),[709,710,714,712]);
        assert.deepEqual(fierce.downloads,[]);
        const name = await run(8,{lang,answer:'one',visit:'open'});
        assert.deepEqual(name.names,[load('lessons/08/' + lang).labels.sample]);
        assert.deepEqual(name.said,[801,802,804]);
        assert.deepEqual(name.visits,[['settings','character'],['settings','card'],['character','profile'],['character','nickname'],['character','close']]);
        const blank = await run(8,{lang,answer:'two',visit:'open'});
        assert.deepEqual(blank.names,['']);
        assert.deepEqual(blank.said,[801,803,805]);
        assert.ok(!blank.visits.some(([,key]) => key === 'nickname'));
        assert.deepEqual([...name.images,...blank.images],[]);
    });
}

test('skips and unavailable exercise cannot confirm a memory edit or read an avatar', async () => {
    for (const setup of [{skip:'quick'},{skip:'memory'},{skip:'recent'},{skip:'edit'},{unavailable:true},{noChat:true,skip:'edit'}]) {
        const result = await run(7,{...setup,answer:'skip'});
        assert.deepEqual(result.said,[716,702,703,704,707,713]);
        assert.deepEqual(result.images,[]);
        assert.deepEqual(result.notes,['compare']);
    }
});

test('no unselected, external or missing image, automatic export or camera fallback', async () => {
    for (const setup of [{url:''},{url:null},{url:'https://invalid.example/a.png'},{url:'/static/private.png'},{denied:true}]) {
        const result = await run(7,{...setup,answer:'heart',count:'shoot',photo:'save'});
        assert.deepEqual(result.notes,['noAvatar']);
        assert.deepEqual(result.images,setup.denied ? [custom] : []);
        assert.deepEqual(result.downloads,[]);
        assert.equal(result.said.at(-1),713);
    }
    const skip = await run(7,{answer:'heart',count:'skip'});
    assert.equal(skip.said.at(-1),713);
    assert.ok(!skip.said.includes(710));
    const stop = await run(7,{answer:'heart',count:'shoot',interrupt:710});
    assert.equal(stop.said.at(-1),710);
    assert.deepEqual(stop.downloads,[]);
});

test('independent card, missing nickname and unavailable profile', async () => {
    const solo = await run(8,{noChat:true,visit:'later'});
    assert.deepEqual(solo.said,[801]);
    assert.deepEqual(solo.names,['']);
    assert.deepEqual(solo.visits,[]);
    const missing = await run(8,{answer:'one',visit:'open',skip:'nickname'});
    assert.deepEqual(missing.notes,['missing']);
    const skipped = await run(8,{answer:'two',visit:'open',skip:'character'});
    assert.deepEqual(skipped.notes,['route']);
    assert.equal(skipped.visits.length,1);
    const panel = await run(8,{answer:'one',visit:'open',panel:true});
    assert.deepEqual(panel.visits.at(-1),['settings','close']);
    const existing = await run(8,{answer:'one',visit:'open',alreadyOpen:true});
    assert.deepEqual(existing.visits.at(-1),['character','close']);
});
