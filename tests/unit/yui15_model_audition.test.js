'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const source = name => fs.readFileSync(path.resolve(__dirname, '../../static/tutorial/yui15', name + '.js'), 'utf8');

function manager(t, width = 1920, height = 1080) {
    const {window:w} = new JSDOM('<aside id="sidebar" class="mm-sidebar"><div id="expression-select-wrapper">' +
        '<button id="expression-select-btn"></button></div><button id="play-expression-btn"></button>' +
        '<button id="save-position-btn"></button></aside><canvas></canvas><article></article>', {
        runScripts:'outside-only', pretendToBeVisual:true, url:'http://localhost/model_manager'
    });
    t.after(() => w.close());
    w.innerWidth = width;
    w.innerHeight = height;
    const find = selector => w.document.querySelector(selector);
    const view = find('canvas');
    find('#sidebar').getBoundingClientRect = () => ({right:266,width:252});
    view.getBoundingClientRect = () => ({left:0,top:0,width:w.innerWidth,height:w.innerHeight});
    const stage = { x:0, y:0, scale:{ x:1, y:1, set(x,y) {this.x=x; this.y=y;} },
        position:{ set(x,y) {stage.x=x; stage.y=y;} } };
    const model = Object.freeze({x:width*.85, y:height*.36, scale:Object.freeze({x:1,y:1}), parent:stage,
        getBounds:()=>({height:height*.75*stage.scale.y})});
    const head = () => [stage.x + model.x*stage.scale.x, stage.y + model.y*stage.scale.y];
    w.live2dManager = { currentModel:model, pixi_app:{stage,view,renderer:{screen:{width,height}}},
        getModelScreenBounds:model.getBounds, getHeadScreenAnchor:()=>({x:head()[0], y:head()[1]}),
        saveUserPreferences() { assert.fail('must not save'); } };
    w.eval(source('actor-frame'));
    w.eval(source('model-audition'));
    const visit = new w.AbortController();
    const frame = w.Yui15ModelAudition.create(visit.signal);
    const card = find('article');
    const draw = (target = {top:298,bottom:340,right:260}) => frame.draw(card,target);
    function restored() {
        assert.deepEqual([stage.x,stage.y,stage.scale.x,stage.scale.y], [0,0,1,1]);
    }
    return {w,find,view,stage,model,head,visit,card,draw,restored};
}

test('the expression guide stays beside the sidebar while eyes remain in the work area', t => {
    for (const [width,height] of [[1920,1080],[1360,790],[1024,768],[800,600]]) {
        const f = manager(t,width,height);
        f.restored();
        assert.equal(f.draw(),true);
        const [x,y] = f.head();
        assert.ok(x >= width*.45 && x < width*.75 && y > height*.3 && y < height*.42);
        assert.ok(f.stage.scale.x >= 1.5);
        const {left,top,width:cardWidth} = f.card.style;
        assert.ok(parseInt(left) > 266);
        assert.ok(parseInt(left)+parseInt(cardWidth) < x-50 || parseInt(top)>y+80);
        f.find('#expression-select-btn').click();
        f.find('#play-expression-btn').click();
        assert.equal(f.draw({top:6,bottom:40,right:width-12}),true);
        assert.deepEqual(f.head(),[x,y]);
        assert.equal(f.card.style.left,left);
        f.visit.abort();
        f.restored();
        assert.equal(f.draw(),false);
    }
});

test('native edit, manual drag, wheel, dismissal and navigation retire the shot before the next operation', t => {
    for (const [node,type] of [['canvas','pointerdown'],['canvas','wheel'],['#save-position-btn','click'],
        ['body','pagehide'],['body','neko-character-switch-settled']]) {
        const f = manager(t);
        f.draw();
        const target = node === 'body' ? f.w : f.find(node);
        let nativeScale;
        target.addEventListener(type,()=>{ nativeScale = f.stage.scale.x; },{once:true});
        target.dispatchEvent(new f.w.Event(type,{bubbles:true}));
        assert.equal(nativeScale,1, type);
        f.restored();
        assert.equal(f.draw(),false);
    }
    const f = manager(t);
    f.draw();
    f.w.live2dManager.currentModel = {...f.model};
    assert.equal(f.draw(),false);
    f.restored();
});

test('other avatar types and constrained windows retain the original UI', t => {
    const other = manager(t);
    other.w._modelManagerCurrentAvatarType = 'live3d';
    assert.equal(other.draw(),false);
    other.restored();
    const narrow = manager(t,460,480);
    assert.equal(narrow.draw(),false);
    narrow.restored();
});

test('only the model visit marked by the fifth lesson can start a preview, and a lost visit releases it', async t => {
    const f = manager(t);
    const {w} = f;
    const messages = [];
    let bus, active = 0;
    w.BroadcastChannel = class {
        constructor() { bus = this; }
        postMessage(data) { messages.push(data); }
        close() {}
    };
    w.Yui15ModelAudition = { create(signal) {
        ++active;
        signal.addEventListener('abort',()=>--active);
        return {draw:()=>true};
    } };
    w.eval(source('relay'));
    const visit = '1234-1234', page = 'model';
    const send = data => bus.onmessage({data});
    async function offer(id, audition) {
        send({id, kind:'find', page, visit});
        const {client} = messages.at(-1);
        send({id, kind:'show', client, visit, audition, options:{page, target:'modelSettings'}});
        await new Promise(r=>setImmediate(r));
        return () => send({id, kind:'cancel', client});
    }
    assert.equal(active,0);
    const cancel = await offer('1234-0001',false);
    assert.equal(active,0);
    cancel();
    const skip = await offer('1234-0002',true);
    assert.equal(active,1);
    skip();
    assert.equal(active,0);
    const end = await offer('1234-0003',true);
    assert.equal(active,1);
    send({kind:'release',id:visit});
    assert.equal(active,0);
    end();
    w.dispatchEvent(new w.Event('pagehide'));
});

test('the home relay grants the shot once and only after day five opened model settings', async t => {
    const {window:w} = new JSDOM('', {runScripts:'outside-only',url:'http://localhost/'});
    t.after(()=>w.close());
    let ok = true, shot;
    w.NekoYui15 = {day:5};
    w.BroadcastChannel = class {
        postMessage(message) {
            const {id,kind} = message, client = '1234-4321';
            const reply = data => queueMicrotask(()=>this.onmessage({data:{client,id,...data}}));
            if (kind === 'find') reply({kind:'offer',owned:true});
            if (kind === 'show') {
                shot = !!message.audition;
                reply({kind:'result',ok});
            }
        }
        close() {}
    };
    w.eval(source('relay'));
    const visit = new w.AbortController();
    const request = (page,target) => w.NekoYui15Relay.wait({page,target,runSignal:visit.signal});
    const check = async expected => {
        await request('model','modelSettings');
        assert.equal(shot,expected);
    };
    await check(false);
    ok = false;
    await request('settings','model');
    ok = true;
    await check(false);
    w.NekoYui15.day = 4;
    await request('settings','model');
    await check(false);
    w.NekoYui15.day = 5;
    await request('settings','model');
    await check(true);
    await check(false);
    visit.abort();
});

test('wide wardrobe keeps the cat button and the expression list clear while the actor loads', t => {
    for (const [width,height] of [[1920,1080],[1200,760],[850,520]]) {
        const f = manager(t, width, height);
        const doc = f.w.document;
        doc.body.insertAdjacentHTML('afterbegin',
            '<div class="salon-tools"><button data-view="settings"></button></div><nav class="holo-rail"></nav>');
        const right = width * .64;
        const side = f.find('#sidebar');
        side.classList.add('mode-live2d');
        side.getBoundingClientRect = () => ({left:right, right:width-60, width:width-60-right});
        f.find('.salon-tools').getBoundingClientRect = () => ({left:right-66,right:right-12,width:54});
        f.find('.holo-rail').getBoundingClientRect = () => ({right:width*.085});
        const cat = {left:right-66,right:right-12,top:146,bottom:202};
        const expression = f.find('#expression-select-btn');
        expression.disabled = true;
        assert.equal(f.draw(cat),true);
        f.restored();
        assert.ok(parseInt(f.card.style.top) > height*.4);
        f.find('.salon-tools button').click();
        expression.disabled = false;
        const target = {left:right+10,right:width-65,top:260,bottom:305};
        assert.equal(f.draw(target),true);
        const x = parseInt(f.card.style.left), y = parseInt(f.card.style.top);
        const [faceX,faceY] = f.head();
        assert.ok(x>width*.085 && x+parseInt(f.card.style.width)<cat.left);
        assert.ok(faceX > width*.2 && faceX < width*.43);
        assert.ok(faceY < y-height*.17 || faceX < x-height*.155);
        assert.ok(f.stage.scale.x>1.5);
        f.find('#play-expression-btn').click();
        assert.equal(f.draw({left:12,right:85,top:10,bottom:45}),true);
        assert.deepEqual(f.head(), [faceX,faceY]);
        assert.equal(parseInt(f.card.style.left),x);
        f.visit.abort();
        f.restored();
    }
});

test('the wardrobe relay points to model settings and skips just that step on a visible picker', t => {
    const {w,find} = manager(t,1200,760);
    const panel = find('#sidebar'), button = find('#expression-select-btn');
    panel.classList.add('mode-live2d');
    panel.insertAdjacentHTML('afterbegin','<div class="salon-heading"><button data-view="settings"></button></div>');
    panel.insertAdjacentHTML('beforebegin','<div class="salon-tools"><button data-view="settings"></button></div>');
    let request, frame, target;
    const sent = [];
    w.BroadcastChannel = class {
        constructor() { request = data => this.onmessage({data}); }
        postMessage(data) { sent.push(data); }
        close() {}
    };
    w.requestAnimationFrame = fn => { frame = fn; return 1; };
    w.cancelAnimationFrame = () => { frame = null; };
    w.NekoClickGuide = {createHighlight:()=>({update(r,unused,el) { target = el; }})};
    for (const node of [button,...w.document.querySelectorAll('[data-view=settings]')]) {
        node.getClientRects = () => node.hidden ? [] : [node.getBoundingClientRect()];
        node.checkVisibility = () => !node.hidden;
        node.getBoundingClientRect = () => ({left:702,right:748,top:142,bottom:188,width:46,height:46});
        node.scrollIntoView = () => {};
    }
    w.eval(source('relay'));
    const page = 'model', visit = '4321-0000';
    function begin(id) {
        request({kind:'find', id, page, visit});
        const {client} = sent.at(-1);
        request({kind:'show',id,client,visit,options:{page,target:'modelSettings'}});
        frame();
        return () => request({kind:'cancel',id,client});
    }
    button.hidden = true;
    const cancel = begin('4321-0001');
    assert.equal(target,find('.salon-tools button'));
    find('.salon-tools button').click();
    button.hidden = false;
    frame();
    assert.ok(!sent.some(m=>m.kind==='result'), 'scripted activation cannot finish a prompted step');
    cancel();
    assert.equal(sent.at(-1).ok,false);
    begin('4321-0002');
    assert.equal(sent.at(-1).ok,true);
    assert.ok(!find('[data-yui15-relay]'));
    w.dispatchEvent(new w.Event('pagehide'));
});

test('closing returns the left-side wardrobe crop, including a desktop-sized renderer', t => {
    const f = manager(t,1200,760);
    const doc = f.w.document, app = f.w.live2dManager.pixi_app;
    doc.body.insertAdjacentHTML('afterbegin','<div class="salon-tools"></div><nav class="holo-rail"></nav>');
    f.find('#sidebar').getBoundingClientRect = () => ({left:768,right:1140,width:372});
    f.find('.salon-tools').getBoundingClientRect = () => ({left:702,right:748,width:46});
    f.find('.holo-rail').getBoundingClientRect = () => ({right:102});
    app.renderer.screen = {width:1920,height:1080};
    f.view.getBoundingClientRect = () => ({left:0,top:0,width:1920,height:1080});
    f.stage.scale.set(1.16,1.16);
    f.stage.position.set(-762, -113);
    const placement = () => [f.stage.x,f.stage.y,f.stage.scale.x,f.stage.scale.y];
    const saved = placement();
    assert.equal(f.draw({left:702,right:748,top:142,bottom:188}),true);
    const [x,y] = f.head();
    assert.ok(x >= 270 && x < 410 && y > 190 && y < 290);
    assert.ok(f.stage.scale.x > saved[2]);
    assert.ok(parseInt(f.card.style.left) > x + 124);
    f.visit.abort();
    assert.deepEqual(placement(),saved);
});
