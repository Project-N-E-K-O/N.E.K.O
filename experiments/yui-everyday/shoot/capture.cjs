'use strict';
// node shoot/capture.cjs probe zh-CN a     (800x450 JPEG keyframes only)
// node shoot/capture.cjs record es daily   (silent 1600x900, 30 fps)
// node shoot/capture.cjs probe zh-CN meet  (real keyboard entry in chat)
const assert=require('node:assert/strict');
const {films}=require('../gallery/program.cjs');
const rainTiming=require('../theater/rain-timing.js');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { spawn, execFileSync } = require('node:child_process');
const { once } = require('node:events');
const { pipeline } = require('node:stream/promises');

const audioRoot=require('../paths.cjs').home;
const input = path.join(audioRoot,'release','stage.html');
const renders = path.join(audioRoot,'renders');
const languages = ['zh-CN','zh-TW','en','ja','ko','es','pt','ru'];
const takes = Object.keys(films);
const width = 1600, height = 900, fps = 30;
const coverTime = 2.35, coverClick = Math.ceil(coverTime*fps);
const moveFrames = 24, dwell = 3, tail = Math.round(2.5*fps);
const dragDwell = 2;
const enterDelay = Math.round(.6*fps);
const segmenter = new Intl.Segmenter(undefined,{granularity:'grapheme'});
const intent = step => step?.want || step?.wanted || '';
const finished = step => step.done && !intent(step) && !step.hit;
const filmKey = take => take==='a'||take==='b' ? '15'+take : take;
const csp = [
  "default-src 'none'", "script-src 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' blob: data: file:",
  "style-src 'unsafe-inline' blob: data:", 'img-src blob: data:', 'font-src blob: data:',
  'media-src blob: data:', 'connect-src blob: data: file:', 'frame-src blob: data: about:',
  'worker-src blob: data:', "object-src 'none'", "form-action 'none'"
].join('; ');
const valid = p => p && Number.isFinite(p.x) && Number.isFinite(p.y)
  && p.x >= 0 && p.x < width && p.y >= 0 && p.y < height;
const distance = (a,b) => Math.hypot(a.x - b.x, a.y - b.y);
const limit = (n,max) => Math.max(0, Math.min(max - 1, n));
const title = s => s.replace(/[^\p{Letter}\p{Number}._-]/gu, '-').slice(0,48);
const write = (dir, name, data) => fs.writeFileSync(path.join(dir,name), JSON.stringify(data, null, 2)+'\n');

function ease(from, hit, elapsed) {
  if (elapsed >= moveFrames) return {...hit};
  const u = elapsed / moveFrames, k = u*u*(3-2*u);
  const dx = hit.x - from.x, dy = hit.y - from.y;
  const bend = Math.min(.066, 30 / (Math.hypot(dx,dy) || 1))*4*k*(1-k);
  return { x: limit(from.x + dx*k + dy*bend, width),
    y: limit(from.y + dy*k - dx*bend, height) };
}

async function beginCenter(page) {
  const box = await page.locator('#begin').boundingBox({timeout:3000});
  if (!box || !box.width || !box.height) throw Error('Missing visible #begin');
  const point = { x:box.x+box.width/2, y:box.y+box.height/2 };
  if (!valid(point)) throw Error('#begin is outside the stage');
  return point;
}

async function prepare(page, source, lang, take, issues) {
  const file = pathToFileURL(source).href+'?lang='+lang;
  const film = filmKey(take);
  const companions = new Map(['voices','forms'].map(folder=>{
    const asset = path.join(path.dirname(source),folder,lang+'.js');
    return [pathToFileURL(asset).href,asset];
  }));
  let served = false;
  page.on('pageerror', e => issues.push('Page error: '+e.message.slice(0,180)));
  page.on('console', m => {
    if (m.type()==='error' && /Content Security Policy|violates.*directive/i.test(m.text())) {
      issues.push('CSP rejected a resource');
    }
  });
  await page.route('**/*', async route => {
    const req = route.request(), url = req.url().split('#')[0];
    if (!served && url === file && req.isNavigationRequest()) {
      served = true;
      return route.fulfill({path:source, contentType:'text/html; charset=utf-8',
        headers:{'Content-Security-Policy':csp}});
    }
    const companion = companions.get(url.split('?')[0]);
    if (companion && req.method()==='GET' && !req.isNavigationRequest()) {
      if (!fs.existsSync(companion)) {
        issues.push('Missing '+companion);
        return route.abort('failed');
      }
      return route.fulfill({path:companion,contentType:'text/javascript; charset=utf-8',
        headers:{'Access-Control-Allow-Origin':'*'}});
    }
    if (/^(?:blob:|data:|about:)/.test(url)) return route.continue();
    issues.push('Request blocked: '+req.resourceType());
    return route.abort('blockedbyclient');
  });
  await page.goto(file + '#film=' + film);
  if (!served) throw Error('Document did not pass through the offline policy');
  await page.evaluate(async()=>{
    const api = window.candy;
    if (!api || !api.ready || typeof api.tick!=='function' || typeof api.state!=='function') {
      throw Error('Expected candy.ready, tick(t), state()');
    }
    await api.ready;
    await document.fonts.ready;
    if (!Array.isArray(api.log)) throw Error('Expected candy.log array');
  });
  if (issues.length) throw Error(issues[0]);
}

// Resolve the actual visible composer in the chat iframe. Other preloaded
// frames can contain the same textarea in a hidden or locked React surface.
async function composer(page,point) {
  for (const frame of page.frames()) {
    if(frame===page.mainFrame() || frame.isDetached()) continue;
    const fields=frame.locator('textarea.composer-input:visible');
    for(const field of await fields.all()){
      const box=await field.boundingBox({timeout:900});
      if(!box || point.x<box.x-2 || point.y<box.y-2 || point.x>box.x+box.width+2 || point.y>box.y+box.height+2)continue;
      if(await field.evaluate(el=>!el.disabled&&!el.readOnly&&!el.closest('[inert]')&&!el.ownerDocument.defaultView.frameElement?.inert)){
        return field;
      }
    }
  }
  throw Error('No editable chat composer at the type target');
}
async function readEntry(page,typing) {
  const field=typing.field;
  const read=()=>field.evaluate(el=>({
    active:el.ownerDocument.hasFocus() && el.ownerDocument.activeElement===el,
    end:el.selectionStart===el.value.length && el.selectionEnd===el.value.length,
    value:el.value
  }),undefined,{timeout:1200});
  let status=await read();
  if(!status.active) {
    // Recover a lost focus with another native click. Do not assign .value
    // directly or bypass React's input, composition and Enter handlers.
    await field.click({timeout:1400});
    status=await read();
    if(!status.active)throw Error('Cannot focus chat input');
  }
  if(!status.end)await page.keyboard.press('Control+End');
  return status.value;
}
async function advanceTyping(page,typing,n,tags) {
  const value=await readEntry(page,typing);
  if (value===typing.sample || (value.trim()&&!typing.sample.startsWith(value))) {
    // A prefilled or independently edited message must not be duplicated.
    if (typing.enterAt==null || typing.readyValue!==value) {
      typing.readyValue=value;
      typing.enterAt=n+enterDelay;
      tags.push('typed');
    }
    if(n>=typing.enterAt) {
      await page.keyboard.press('Enter');
      tags.push('enter');
      return 'enter';
    }
    typing.next=typing.enterAt;
    return 'hold';
  }
  if (!typing.sample.trim())throw Error('Expected state.sample or a prefilled input');
  if (!typing.sample.startsWith(value))await page.keyboard.press('Control+a');
  const remaining=typing.sample.startsWith(value)?typing.sample.slice(value.length):typing.sample;
  const letter=segmenter.segment(remaining)[Symbol.iterator]().next().value.segment;
  await page.keyboard.insertText(letter);
  const updated=await typing.field.inputValue({timeout:1000});
  if(updated===value)throw Error('React did not accept keyboard input');
  typing.count++;
  typing.enterAt=null;
  if(updated===typing.sample){
    tags.push('typed');
    typing.readyValue=updated;
    typing.enterAt=n+enterDelay;
    typing.next=typing.enterAt;
  }else{
    if(typing.count===1||typing.count%6===0)tags.push('typing');
    typing.next=n+[4,3,5,4][(typing.count-1)%4];
  }
  return 'type';
}
async function* frames(page, dir, probe, book) {
  const session = await page.context().newCDPSession(page);
  let mouse = {x:120, y:788}, plan = null, locked = false, lastClick = -1;
  let prior, start = 0, final = null, seq = 0, began = false, drag = null, typing=null;
  const stills = path.join(dir,'frames');
  fs.mkdirSync(stills,{recursive:true});
  await page.mouse.move(mouse.x,mouse.y);
  for (let n=0;n<180*fps;n++) {
    // Mouse motion precedes the tick so the page's rendered pointer matches
    // its visible target. The physical click follows tick, stamped at n/fps.
    const t=n/fps;
    if (drag && n<=drag.arrive) {
      // Exactly 24 trusted pointer moves with the left button held. Keep the
      // original endpoint even if dragging hides or changes the live target.
      mouse = ease(drag.origin,drag.target,n-drag.start);
      await page.mouse.move(mouse.x,mouse.y);
    } else if (plan && n<=plan.arrive) {
      const point=ease(plan.origin,plan.target,n-plan.start);
      if (distance(point,mouse)>.15 || n===plan.arrive) {
        mouse=point;
        await page.mouse.move(mouse.x,mouse.y);
      }
    }
    // 2.350 s lies halfway between frames 70 and 71. Stamp the real
    // click at that instant, then render the regular frame at 71/30.
    const starting = !began && n===coverClick;
    if(starting){
      if(!plan || plan.arrive+dwell!==n) throw Error('Unarmed cover click');
      await page.evaluate(async time=>{await window.candy.tick(time)},coverTime);
      const live=await beginCenter(page);
      if(distance(mouse,live)>4) throw Error('Cover moved while aiming');
      await page.mouse.down();
      await page.mouse.up();
      began=true;locked=true;lastClick=n;plan=null;
      console.log(n,coverTime.toFixed(3),'clicked cover',Math.round(mouse.x),Math.round(mouse.y));
    }
    const step=await page.evaluate(async t=>{
      const api=window.candy;
      await api.tick(t);
      return api.state();
    },t);
    if (!step || typeof step.name!=='string' || !Number.isFinite(step.age) ||
        (!drag && step.hit!=null && (!valid(step.hit) ||
          (step.hit.dragTo!=null && !valid(step.hit.dragTo))))) throw Error('Invalid candy.state at frame '+n);
    if (book.issues.length) throw Error(book.issues[0]);
    if (!began && step.name!=='cover') throw Error('Expected cover until t=2.35, got '+step.name);
    const entering=!prior||prior.name!==step.name||step.age<prior.age-.05;
    const tags=starting?['click']:[];
    if (entering) {
      seq++; start=n; plan=null; locked=false;
      tags.push('in');
      console.log(n,t.toFixed(3),step.name);
    }
    if (n-start===12 || n-start===45 || (n>start&&((n-start)%90)===0) ||
        [1504,1506,1507,1508,1510,1511,1603,2,6,12,15].includes(step.id) && (n-start)%10===0) tags.push('view');
    if (lastClick>=0 && n===lastClick+4) tags.push('after');
    if(intent(step)!==intent(prior)){
      locked=false;
      if(!starting)plan=null;
    }
    if (typing && intent(step) && intent(step)!=='type') typing=null;
    if (!finished(step)) final=null;
    if (finished(step) && final==null && !drag && !typing) {
      final=n+tail-1;
      plan=null;tags.push('done');
    }
    let click=starting, dragPhase=null, keyPhase=null;
    if(typing){
      if(n>=typing.next){
        keyPhase=await advanceTyping(page,typing,n,tags);
        if(keyPhase==='enter'){
          console.log(n,t.toFixed(3),'Enter',step.name);
          lastClick=n;locked=true;typing=null;
        }
      }
    } else if (drag) {
      if (n===drag.arrive+dragDwell) {
        await page.mouse.up();
        lastClick=n;
        locked=seq===drag.seq && !!step.hit;
        drag=null;
        dragPhase='release';
        tags.push('release');
        console.log(n,t.toFixed(3),'released',step.name,Math.round(mouse.x),Math.round(mouse.y));
      } else {
        dragPhase=n<=drag.arrive?'move':'hold';
        if (n===drag.arrive) tags.push('drop-aim');
        if (n===drag.arrive-moveFrames/2) tags.push('drag-mid');
      }
    } else if (final==null) {
      const isCover=step.name==='cover';
      let hit=isCover ? null : step.hit;
      if (isCover && !began && n===coverClick-moveFrames-dwell) {
        hit=await beginCenter(page);
      } else if (isCover && plan) hit=plan.target;
      if (!hit) {
        // A new appearance arms a new interaction, even if its name repeats.
        plan=null;
        if (!isCover) locked=false;
      } else if (!locked) {
        if (!plan) {
          plan={start:n,origin:mouse,target:{x:hit.x,y:hit.y},arrive:n+moveFrames};
          tags.push('target');
        } else if (n<plan.arrive-1 && distance(plan.target,hit)>3) {
          // Ignore idle animation jitter. Follow meaningful motion smoothly,
          // then freeze for three frames so the aim reads as deliberate.
          plan.target={x:plan.target.x+.4*(hit.x-plan.target.x),y:plan.target.y+.4*(hit.y-plan.target.y)};
        }
        if (n===plan.arrive) tags.push('aim');
        if (n===plan.arrive+dwell) {
          if (isCover) throw Error('Unexpected cover clock '+n);
          // Trusted native mouse events, no DOM click() or synthetic routing.
          if (hit.dragTo) {
            if (distance(mouse,hit)>.15) {
              mouse={x:hit.x,y:hit.y};
              await page.mouse.move(mouse.x,mouse.y);
            }
            drag={seq,start:n,origin:mouse,target:{x:hit.dragTo.x,y:hit.dragTo.y},arrive:n+moveFrames};
            await page.mouse.down();
            dragPhase='start';
            tags.push('drag-start');
            console.log(n,t.toFixed(3),'drag',step.name,Math.round(mouse.x),Math.round(mouse.y),'to',drag.target.x,drag.target.y);
          } else {
            await page.mouse.down();
            await page.mouse.up();
            click=true;locked=true;lastClick=n;
            if(intent(step)==='type'){
              const field=await composer(page,hit);
              const sample=typeof step.sample==='string'?step.sample:'';
              typing={field,sample,next:n+4,count:0,enterAt:null};
              tags.push('focus');
            }
            tags.push('click');
            console.log(n,t.toFixed(3),'clicked',step.name,Math.round(mouse.x),Math.round(mouse.y));
          }
          plan=null;
        }
      }
      if (locked && n-lastClick>8*fps) throw Error('Hit did not clear after click in '+step.name);
    }
    const entry={...step, frame:n, t, mouse, click, dragPhase, down:!!drag};
    if(keyPhase)entry.keyPhase=keyPhase;
    if (click) entry.clickAt=starting?coverTime:t;
    if(n===final)tags.push('end');
    if (tags.length) {
      const shot=await session.send('Page.captureScreenshot',{
        format:'jpeg',quality:88,fromSurface:true,captureBeyondViewport:false,
        clip:{x:0,y:0,width,height,scale:.5}
      });
      const stem=[String(seq).padStart(2,'0'),title(step.name),String(n).padStart(5,'0'),...tags].join('-')+'.jpg';
      fs.writeFileSync(path.join(stills,stem),Buffer.from(shot.data,'base64'));
      entry.still='frames/'+stem;
    }
    if (!probe) {
      const shot = await session.send('Page.captureScreenshot',{
        format:'png',fromSurface:true,captureBeyondViewport:false,optimizeForSpeed:true
      });
      yield Buffer.from(shot.data,'base64');
    }
    book.states.push(entry);
    prior=step;
    if (n===final) return;
    if (!probe && n%180===0)console.log('frame',n);
  }
  throw Error('Capture ran past 180 seconds at '+prior?.name);
}

async function encode(source, tmp) {
  const proc=spawn('ffmpeg',[
    '-hide_banner','-v','error','-nostdin','-y','-f','image2pipe','-framerate',String(fps),
    '-c:v','png','-i','pipe:0','-an','-vf','scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p',
    '-c:v','libx264','-crf','14','-preset','veryfast','-threads','6','-pix_fmt','yuv420p',
    '-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
    '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',tmp
  ],{stdio:['pipe','ignore','inherit'],windowsHide:true});
  const closed=once(proc,'close');
  try {
    const [[code]]=await Promise.all([closed,pipeline(source,proc.stdin)]);
    if (code!==0) throw Error('Video encode failed with exit code '+code);
  } catch(e) {
    if (proc.pid && proc.exitCode===null) proc.kill();
    await closed.catch(()=>{});throw e;
  }
}

function verify(tmp, count) {
  const info=JSON.parse(execFileSync('ffprobe',[
    '-v','error','-show_entries','stream=codec_name,width,height,r_frame_rate,nb_frames,pix_fmt,color_space,time_base',
    '-of','json',tmp
  ],{encoding:'utf8',windowsHide:true}));
  const [v]=info.streams;
  if (info.streams.length!==1 || v?.codec_name!=='h264' || v.width!==width || v.height!==height ||
      v.r_frame_rate!=='30/1' || +v.nb_frames!==count || v.pix_fmt!=='yuv420p' ||
      v.time_base!=='1/48000' || v.color_space!=='bt709') {
    throw Error('Unexpected stream '+JSON.stringify(info.streams));
  }
}

function output(mode,lang,take,root=renders){
  if (!['probe','record'].includes(mode)||!languages.includes(lang)||!takes.includes(take))throw Error('Invalid mode, locale or take');
  return path.join(root,lang+'-'+take,mode==='probe'?'probe':'');
}
async function shoot(mode, lang, take, source=input, root=renders) {
  const dir=output(mode,lang,take,root);
  const variant=lang+'-'+take;
  if (!fs.existsSync(source)) throw Error('Build not found: '+source);
  const probe=mode==='probe';
  fs.mkdirSync(dir,{recursive:true});
  const tmp=path.join(dir,'pending-'+process.pid+'.mp4');
  const {chromium}=require('playwright');
  const browser=await chromium.launch({channel:'chromium',headless:true,args:[
    '--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist',
    '--enable-unsafe-swiftshader','--disable-background-networking'
  ]});
  const book={issues:[],states:[]};
  let page;
  try {
    page=await browser.newPage({offline:true,locale:lang,viewport:{width,height},deviceScaleFactor:1,serviceWorkers:'block'});
    await prepare(page,source,lang,take,book.issues);
    const sourceFrames=frames(page,dir,probe,book);
    if (probe) {for await (const unused of sourceFrames)void unused;}
    else await encode(sourceFrames,tmp);
    const log=await page.evaluate(()=>window.candy.log);
    if (!Array.isArray(log))throw Error('candy.log must be an array');
    if (book.issues.length)throw Error(book.issues[0]);
    checkTimeline(book.states);
    checkRoute(take,book.states,log,lang);
    if (!probe) {
      verify(tmp,book.states.length);
      fs.renameSync(tmp,path.join(dir,'motion.mp4'));
    }
    write(dir,'events.json',log);
    write(dir,'states.json',book.states);
    for (const name of ['failure.json','failure.jpg']) {
      const file=path.join(dir,name);
      if (fs.existsSync(file)) fs.unlinkSync(file);
    }
    console.log(mode,variant,book.states.length,'frames', (book.states.length/fps).toFixed(3)+'s,',
      book.states.filter(s=>s.click).length,'clicks,',log.length,'events',dir);
    return {events:log,states:book.states};
  } catch (e) {
    write(dir,'failure.json',book);
    if (page&&!page.isClosed()) {
      await page.screenshot({path:path.join(dir,'failure.jpg'),quality:88,timeout:3000}).catch(()=>{});
    }
    throw e;
  } finally {
    await browser.close();
    // Keep interrupted silent captures for inspection. Only a verified file becomes motion.mp4.
  }
}

function checkTimeline(states) {
  if(!Array.isArray(states) || !states.length || states[coverClick]?.clickAt!==coverTime ||
     !states.every((entry,n)=>entry.frame===n && entry.t===n/fps) ||
     states.length<=tail || !states.slice(-tail).every(finished) || finished(states.at(-tail-1))) {
    throw Error('Incomplete frame timeline or missing 2.5s end card');
  }
}
// Check both raw captures and cached takes before they can be used for a mix.
function checkRoute(take,states,events,lang){
  assert(takes.includes(take),'Unknown recording '+take);
  assert(Array.isArray(events),'No event log');
  const calls=events.filter(e=>e[1]==='say');
  assert.deepEqual(calls.map(e=>e[2]),films[take],take+' dialogue order');
  if(take==='daily')return;
  const clicks=states.filter(s=>s.click).slice(1);
  assert.equal(states.at(-1).answer,take==='a'?'one':'two');
  if(take==='meet'){
    assert.deepEqual(clicks.map(intent),['answer','type']);
    return;
  }
  assert.deepEqual(clicks.map(intent),['answer','guide','enter','story','close']);
  const open=clicks[1].clickAt;
  const invitation=states.filter(s=>s.name==='invitation');
  const start=id=>calls.find(e=>e[2]===id)[0];
  // The stage clears the speaker 150 ms after the clip. Allow an extra
  // frame for the rounded release when checking a cached recording.
  const last=id=>states.findLast(s=>s.voice===id)?.t;
  const gap=start(1511)-last(1510)+.15;
  assert(Math.abs(gap-rainTiming(lang).gap)<=2/fps+.001,'Unexpected pause before 1511');
  assert(invitation.length && invitation.at(-1)===clicks[1] &&
    invitation.every(s=>s.voice===0) && last(1511)<invitation[0].t &&
    invitation[0].t<open && open<start(1512),
    'Expected a silent invitation after 1511 and a click before 1512');
  assert.deepEqual(events.filter(e=>e[1]==='guide'),[[open,'guide','open']]);
  assert.deepEqual(events.filter(e=>e[1]==='beat'&&e[2]==='teach'),[[open,'beat','teach']]);
  assert(!events.some(e=>e[1]==='lean'),'Unexpected proximity cue in '+take);
}

function complete(mode,lang,take) {
  const dir=output(mode,lang,take);
  try {
    if(fs.existsSync(path.join(dir,'failure.json')))return false;
    const read=name=>JSON.parse(fs.readFileSync(path.join(dir,name+'.json'),'utf8'));
    const states=read('states');
    checkTimeline(states);
    checkRoute(take,states,read('events'),lang);
    if(mode==='record')verify(path.join(dir,'motion.mp4'),states.length);
    return states.filter(s=>s.still).every(s=>fs.existsSync(path.join(dir,s.still)));
  } catch {return false}
}
async function main([mode,lang,take,...extra]) {
  if (!['record','probe'].includes(mode)||!languages.includes(lang)||!takes.includes(take)||extra.length) {
    throw Error(`Usage: node shoot/capture.cjs probe|record ${languages.join('|')} ${takes.join('|')}`);
  }
  await shoot(mode,lang,take);
}
if(require.main===module)main(process.argv.slice(2)).catch(e=>{console.error(e);process.exitCode=1;});
module.exports={shoot,ease,complete,output,languages,takes,checkTimeline,checkRoute,filmKey};
