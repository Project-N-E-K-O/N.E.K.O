'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../static/tutorial/yui15/sofa.js'), 'utf8');
const legacy = fs.readFileSync(path.resolve(__dirname, '../../experiments/yui-everyday/art/seat.js'), 'utf8');

// A command recorder, with no network, timers, persistent storage or document body.
// Count raster layers separately from the public canvas.
function environment(offscreen = true) {
    const canvases = [], stamps = [];
    function noop() {}
    class Path { ellipse() {} }
    class Matrix { scale() { return this; } }
    class Canvas {
        constructor(width, height) {
            this.width = width;
            this.height = height;
            this.style = {};
            this.ops = [];
            this.attributes = {};
            this.context = {
                canvas:this, globalAlpha:1, globalCompositeOperation:'source-over',
                resetTransform:noop, translate:noop, rotate:noop, scale:noop, save:noop, restore:noop,
                beginPath:noop, moveTo:noop, lineTo:noop, stroke:noop, fill:noop, strokeText:noop,
                setLineDash:noop, clip:noop, rect:noop,
                createLinearGradient:()=>({addColorStop:noop}),
                createRadialGradient:()=>({addColorStop:noop}),
                createPattern:()=>({setTransform:noop}),
                clearRect:()=>this.ops.push('clear'),
                drawImage:img=>this.ops.push(img),
                fillRect:()=>{
                    if (this.context.globalCompositeOperation==='destination-in') this.ops.push(this.context.globalAlpha);
                },
                fillText:str=>stamps.push(str),
                measureText:str=>({
                    width:Array.from(str).length*28, actualBoundingBoxLeft:0, actualBoundingBoxRight:28,
                    actualBoundingBoxAscent:27, actualBoundingBoxDescent:5
                })
            };
            canvases.push(this);
        }
        setAttribute(key, value) { this.attributes[key] = value; }
        getContext(kind) { assert.equal(kind, '2d'); return this.context; }
    }
    const window = {devicePixelRatio:2};
    const globals = {
        window, Path2D:Path, DOMMatrix:Matrix, OffscreenCanvas:offscreen ? Canvas : undefined,
        document:{createElement(name) { assert.equal(name,'canvas'); return new Canvas(300,150); }}
    };
    vm.runInNewContext(source, globals);
    return { api:window.Yui15Sofa, globals, canvases, stamps };
}

test('seat centres and the contact line are measured in the same local CSS pixels', () => {
    const {api} = environment();
    for (const dimensions of [{}, {width:343}, {height:144}, {width:780,height:285}, {width:380,height:600}]) {
        const left = api.layout({...dimensions, side:'left', sit:1});
        const right = api.layout({...dimensions, side:'right', sit:1});
        assert.equal(left.width, right.width);
        assert.equal(left.seatX + right.seatX, left.width);
        assert.equal(left.freeX, right.seatX);
        assert.equal(left.contact.y1, right.contact.y2);
        assert.equal(left.contact.y2, left.seatY);
        assert(left.contact.x1 > 0 && left.contact.x2 < left.width/2);
        assert(right.contact.x1 > left.width/2 && right.contact.x2 < left.width);
        assert(left.seatY > left.freeY);
    }
    const settled = api.layout({width:700,side:'left',sit:1});
    assert.deepEqual([settled.seatX,settled.seatY,settled.freeX,settled.freeY],[241,245,459,232]);
});

test('only the occupied half takes the weight, and the spring rewinds exactly', () => {
    const {api} = environment();
    const pose = cushion => api.layout({cushion,sit:1});
    assert.deepEqual(pose(0), pose(1));
    assert.deepEqual(pose(-1), pose(0));
    assert.deepEqual(pose(2), pose(1));
    assert(pose(.23).seatY > pose(0).seatY + 8);
    assert(pose(.54).seatY < pose(0).seatY);
    assert(pose(.845).seatY > pose(0).seatY);
    assert(Math.abs(pose(.23).freeY - pose(0).freeY) < 2);
    assert.equal(api.layout({sit:0}).freeY,pose(0).freeY);
});

test('the lifted seam follows the occupied side and repaints only for changed poses', () => {
    const {api} = environment();
    for (const side of ['left', 'right']) {
        const layer = api.create({part:'front'});
        const pose = bump => layer.draw({side,sit:1,width:700,bump});
        const flat = {...pose(0)};
        const raised = {...pose(1)};
        assert.equal(raised.seamY, flat.seamY - 47);
        assert.equal(raised.seamX, 350 + (side === 'left' ? 9 : -9));
        assert.ok(raised.seatY < flat.seatY);
        assert.equal(raised.freeY, flat.freeY);
        const count = layer.canvas.ops.length;
        pose(1);
        assert.equal(layer.canvas.ops.length, count);
        assert.deepEqual({...pose(0)}, flat);
        assert.ok(layer.canvas.ops.length > count);
        layer.destroy();
    }
});

test('tag bounds follow the cloth during its reveal and vanish with an empty name', () => {
    const {api} = environment();
    for (const word of ['', '   ', '\u202e\u0000', undefined]) assert.equal(api.layout({tag:1,word}).tagRect,null);
    assert.equal(api.layout({tag:0,word:'Window'}).tagRect,null);
    const reusable = api.layout({tag:1,word:'Window'});
    const prior = reusable.tagRect;
    assert.equal(api.layout({tag:.8,word:'Window'},reusable),reusable);
    assert.equal(reusable.tagRect,prior);
    assert.deepEqual(api.layout({},reusable),api.layout({}));
    for (const tag of [.02,.4,.7,1]) {
        const {width,height,tagRect} = api.layout({width:571,height:510,tag,word:'储物角'});
        assert(Math.abs(tagRect.x*2 + tagRect.width-width) < .001);
        assert(tagRect.x>0 && tagRect.y>0 && tagRect.y+tagRect.height < height);
        assert(tagRect.width>200 && tagRect.height>30);
    }
});

test('beside labels scale with the spare cushion through reveal, side changes and redraws', () => {
    const {api} = environment();
    const {canvas, draw, destroy} = api.create({part:'front'});
    const shifts = [], scales = [];
    canvas.context.translate = (x,y) => shifts.push([x,y]);
    canvas.context.scale = (x,y) => scales.push([x,y]);
    for (const width of [347,700,1110]) {
        for (const side of ['left','right']) {
            for (const tag of [.15,.5,1]) {
                const opts = {side,width,tag,sit:1,word:'Window'};
                const full = draw(opts).tagRect.width, priorScale = scales.at(-1)[0];
                const count = canvas.ops.length;
                const box = draw({...opts,beside:true});
                const r = box.tagRect;
                assert(canvas.ops.length > count, 'placement alone invalidates the painted frame');
                assert(Math.abs(r.x + r.width/2 - box.freeX) < .001);
                assert(r.y + r.height/2 > box.freeY && r.y + r.height < box.height);
                assert(side === 'left' ? r.x > width/2 : r.x + r.width < width/2);
                assert(r.width > .45*full && r.width < .8*full);
                // Check the cloth's painted transform as well as the reported bounds.
                assert(Math.abs(width/2 + shifts.at(-1)[0]*box.scale - box.freeX) < .001);
                assert(Math.abs(scales.at(-1)[0]/priorScale - r.width/full) < .001);
            }
        }
    }
    destroy();
});

test('static props reuse artwork and transient movement never rebuilds the weave or lettering', () => {
    const {api, canvases, stamps} = environment();
    const {canvas,draw,destroy} = api.create();
    assert.equal(canvas.attributes['aria-hidden'],'true');
    const opts = {width:700,tag:1,word:'猫咪小窝',side:'left'};
    const bounds = draw(opts);
    assert.deepEqual(bounds,api.layout(opts));
    assert.deepEqual([canvas.width,canvas.height,canvas.style.width,canvas.style.height],[1400,840,'700px','420px']);
    assert(stamps.includes(opts.word));
    const calls = canvas.ops.length, layers=canvases.length, labels=stamps.length;
    assert.equal(draw(opts),bounds);
    assert.equal(canvas.ops.length, calls);
    for(let i=0;i<=60;i++) draw({...opts,sit:i/60,cushion:i/60,tag:.2+.8*i/60});
    assert.equal(canvases.length,layers);
    assert.equal(stamps.length,labels);
    draw({...opts,word:'新名字',alpha:.5});
    assert.equal(canvas.ops.at(-1),.5);
    assert(stamps.includes('新名字'));
    assert.deepEqual(draw({...opts,tag:0}),api.layout({...opts,tag:0}));
    draw({...opts,alpha:0});
    assert.equal(canvas.ops.at(-1),'clear');
    draw({...opts,width:342,height:242,dpr:3});
    assert.deepEqual([canvas.width,canvas.height],[1026,726]);
    draw({...opts,width:4096,dpr:4});
    assert(canvas.width <= 3072 && canvas.height <= 2048);
    destroy();
    destroy();
    assert.equal(canvas.width+canvas.height,0);
    assert.equal(draw(opts),null);
});

test('separate layers and the HTML canvas fallback preserve emoji clusters and treat tags literally', () => {
    const {api,stamps} = environment(false);
    const back=api.create({part:'back'}), front=api.create({part:'front'});
    const name='🐈‍⬛'.repeat(14);
    const options={tag:1,word:name+'A',lang:'pt',side:'right'};
    const a=back.draw(options);
    assert.equal(stamps.length,0);
    const b=front.draw(options);
    assert.deepEqual(a,b);
    assert.equal(stamps.filter((_,i)=>i%2===0).join(''),name);
    assert(front.canvas.ops.length<back.canvas.ops.length);
    front.draw({tag:1,word:'<b>🧵</b>'});
    assert(stamps.includes('<b>🧵</b>'));
    back.destroy();
    front.destroy();
});

test('old offline Seat.draw keeps the production source and stage coordinates', () => {
    const {globals} = environment();
    vm.runInNewContext(legacy,globals);
    const translations=[], images=[];
    const ctx={
        translate:(...coords)=>translations.push(coords), scale(){},save(){},restore(){},
        drawImage:(_, ...args)=>images.push(args),globalAlpha:1,
    };
    globals.window.Seat.draw(ctx,{alpha:0});
    assert.equal(images.length,0);
    globals.window.Seat.draw(ctx,{invite:1,focus:1,word:'小窝',tag:1});
    assert.deepEqual(translations,[[436,532]]);
    assert.deepEqual(images,[[-350,-210,700,420]]);
});

test('the resting contact stays anchored with space for the cloth label on wide displays', () => {
    const {api} = environment();
    for (const [w,h] of [[1920,1080], [1280,720], [1720,540], [740,990]]) {
        for (const side of ['left','right']) {
            const x = side === 'left' ? .471 : .529;
            const fit = api.fit(w,h,{side,x,y:.765,span:.735});
            const layout = api.layout({...fit,sit:1,tag:1,word:'Window',beside:true});
            assert(Math.abs(fit.left + layout.seatX - w*x) <= .51);
            assert(Math.abs(fit.top + layout.seatY - h*.765) <= .51);
            assert(fit.left + layout.tagRect.x > 0);
            assert(fit.left + layout.tagRect.x + layout.tagRect.width < w);
            assert(fit.top + layout.tagRect.y + layout.tagRect.height < h);
            if (w/h < 2) assert.equal(fit.width, Math.round(w*.735));
        }
    }
});
