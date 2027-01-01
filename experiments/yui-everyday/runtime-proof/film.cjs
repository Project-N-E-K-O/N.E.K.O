'use strict';
// node film.cjs check (read only)   |   node film.cjs probe   |   node film.cjs record
// Only the user-selected zoom changes the model. Everything else is driven
// via the host click path, chat websocket events and audio-derived lip signal.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {spawn,execFileSync}=require('node:child_process');
const {once}=require('node:events');
const {pipeline}=require('node:stream/promises');
const {chromium}=require('playwright');
const {open,opts,checkModel}=require('./proof.cjs');
const {loadBanks}=require('./inputs.cjs');
const root=__dirname, fps=30, nframes=855, click=20, wheel=792;
const cards=[
  {at:6,source:'encore',id:905,gesture:'aside'},
  {at:13,source:'closer',id:1303,gesture:'listen'},
  {at:19,source:'closer',id:1204,gesture:'closer',direction:'（凑近你）'},
  {at:25,source:'encore',id:905,gesture:'interrupt'}
];
const clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x));
const smooth=x=>clamp(x)**2*(3-2*clamp(x));
const write=(name,data)=>fs.writeFileSync(path.join(root,name+'.json'),JSON.stringify(data,null,2)+'\n');
function lines() {
  const bs=loadBanks();
  return cards.map(c=>{
    const {duration,text,frames,fps:rate}=bs[c.source][c.id];
    const env=frames.map(f=>typeof f==='number'?f:f?.[0]||0);
    const rates=env.filter(v=>v>.01).sort((a,b)=>a-b);
    const rms=clamp(rates[Math.floor(rates.length*.93)]||.155,.065,.255);
    return {...c,duration,text,env,rms,rate:rate||60};
  });
}
function mouthFor(line,t,prev) {
  let target=0;
  if(line){
    const {env,rms,rate}=line;
    const q=(t-line.at)*rate,i=Math.floor(q);
    const a=env[i]||0,b=env[i+1]??a;
    let v=a+(b-a)*(q-i);
    for(let j=Math.max(i-3,Math.floor(q-rate/fps)+1);j<i;j++)v=Math.max(v,(env[j]||0)*.8);
    target=.86*clamp((v-.004)/rms)**.68;
  }
  return prev+(target-prev)*(1-Math.exp(-1/fps/(target>prev?.018:.037)));
}
function setup() {
  // Disable only the production post-wheel debounce that saves user settings.
  // setupWheelZoom, hit testing and the change to scale are the actual manager.
  const {manager,model}=proof;
  manager._debouncedSnapCheck=()=>{};
  manager.setupWheelZoom(model);
  document.documentElement.style.height='100%';
  document.documentElement.style.background='radial-gradient(ellipse at 70% 38%,#fffaf6 5%,#faf5f2 37%,#e7f3fc 100%)';
  document.body.style.background='transparent';
  const overlay=document.createElement('canvas');
  overlay.width=1600;overlay.height=900;
  Object.assign(overlay.style,{position:'absolute',inset:'0',pointerEvents:'none',zIndex:2});
  document.body.append(overlay);
  const ctx=overlay.getContext('2d');
  const arrow=new Path2D('M1 1 L2 28 L9 21 L15 33 L21 30 L15 18 L25 18 Z');
  window.indicate=({x,y,alpha,beat,wheel})=>{
    ctx.clearRect(0,0,1600,900);
    if(alpha<=0)return;
    ctx.save();ctx.globalAlpha=alpha;ctx.translate(x,y);
    if(beat>=0&&beat<1){
      ctx.save();ctx.globalAlpha=alpha*(1-beat);
      ctx.strokeStyle='#218bc6';ctx.lineWidth=4;
      ctx.beginPath();ctx.arc(0,0,7+35*beat,0,2*Math.PI);ctx.stroke();
      if(wheel){
        ctx.beginPath();ctx.lineCap='round';ctx.lineJoin='round';
        const dy=-14+beat*28;
        ctx.moveTo(-20,dy);ctx.lineTo(-20,dy+19);
        ctx.moveTo(-27,dy+12);ctx.lineTo(-20,dy+19);ctx.lineTo(-13,dy+12);ctx.stroke();
      }
      ctx.restore();
    }
    ctx.scale(1.06,1.06);ctx.lineJoin='round';ctx.lineWidth=3;
    ctx.shadowColor='#10294165';ctx.shadowBlur=5;ctx.shadowOffsetY=2;
    ctx.strokeStyle='white';ctx.fillStyle='#1d324d';ctx.stroke(arrow);ctx.fill(arrow);
    ctx.restore();
  };
  window.interactions=[];
  for(const k of ['pointerdown','pointerup','wheel'])appView().addEventListener(k,e=>{
    interactions.push({type:e.type,x:e.clientX,y:e.clientY,trusted:e.isTrusted});
  },{capture:true});
  function appView(){return proof.app.view;}
}
function pointer(n){
  if(n<48){
    const u=smooth((n-2)/16)-smooth((n-25)/18)*.82;
    return {x:Math.round(580+354*u),y:Math.round(499-197*u-30*Math.sin(Math.PI*u)),
      alpha:smooth(n/5)*(1-smooth((n-29)/14)),beat:(n-click)/12,wheel:false};
  }
  const u=smooth((n-767)/21)-smooth((n-801)/19);
  return {x:Math.round(870+284*u),y:Math.round(698-143*u-26*Math.sin(Math.PI*u)),
    alpha:smooth((n-766)/8)*(1-smooth((n-803)/13)),beat:(n-wheel)/15,wheel:true};
}
async function* capture(p,record,shots,lineset){
  const {page}=p,cdp=await page.context().newCDPSession(page);
  write('timing',{fps,nframes,duration:nframes/fps,click:click/fps,wheel:wheel/fps,
    lines:lineset.map(({env,rms,rate,...x})=>x)});
  await page.evaluate(setup);
  const stills=new Set([0,20,39,58,77,130,225,293,427,455,508,611,640,684,788,792,816,854]);
  let last=null,mouth=0,pointerOn=false;
  for(let n=0;n<nframes;n++){
    const t=n/fps,line=lineset.find(x=>x.at<=t&&t<x.at+x.duration);
    const cursor=pointer(n);
    if(cursor.alpha>0){
      await page.mouse.move(cursor.x,cursor.y);
      if(n===click)await p.click(cursor.x,cursor.y);
      if(n===wheel){
        await page.mouse.wheel(0,100);
        await page.waitForFunction(()=>proof.model.scale.x!==proof.original[2],undefined,{timeout:2500});
      }
    }
    if(cursor.alpha>0||pointerOn)await page.evaluate(d=>indicate(d),cursor);
    pointerOn=cursor.alpha>0;
    if(last!==line){
      if(last)await p.emit('speech-end',{turnId:last.gesture});
      if(line){
        const turnId=line.gesture,text=(line.direction||'')+line.text;
        await p.emit('turn-start',{turnId});
        await p.emit('text-delta',{turnId,text,origin:'chat',isNewMessage:true,ttsEnabled:true,uiEnabled:true});
        await p.emit('speech-start',{turnId});
        await p.emit('turn-end',{turnId});
      }
      last=line;
    }
    mouth=mouthFor(line,t,mouth);
    const state=await p.tick(t,mouth);
    const expected=p.initial.original.slice();
    if(n>=wheel)expected[2]=expected[3]=expected[2]/1.08;
    assert.deepEqual(state.saved,expected,'Unexpected saved pose at '+n);
    const s={n,t,gesture:line?.gesture??null,mouth,eyes:state.eyes,held:state.held,view:state.view,
      scale:state.saved[2],centerX:state.centerX,rightGap:state.rightGap,boundsX:state.boundsX};
    shots.push(s);
    if(record||stills.has(n)){
      const raw=await cdp.send('Page.captureScreenshot',{format:'png',fromSurface:true,optimizeForSpeed:true});
      const bytes=Buffer.from(raw.data,'base64');
      if(stills.has(n)){
        fs.writeFileSync(path.join(root,'f'+n+'.png'),bytes);
        console.log(n,state.face,state.view.scale.toFixed(3),Math.round(state.view.dx),state.saved[2].toFixed(4));
      }
      if(record)yield bytes;
    }
  }
  const events=await page.evaluate(()=>({inputs:interactions,assistant:events}));
  write('events',events);write('states',shots);
  assert.ok(events.inputs.every(e=>e.trusted));
  assert.equal(events.inputs.filter(e=>e.type==='wheel').length,1);
  assert.ok(shots[58].view.scale>1.04,'tap');
  const margin=Math.min(...shots.filter(s=>s.rightGap!==null).map(s=>s.rightGap));
  console.log('Outward slides at',shots[225].centerX,shots[788].centerX,'minimum right margin',margin);
  assert.ok(Number.isFinite(margin)&&margin>=5,'right edge visible');
  assert.ok(shots[225].view.dx>100&&Math.abs(shots[225].centerX-1154)<25,'first outward aside');
  assert.ok(shots[427].view.scale>1.04,'listening');
  assert.ok(shots[611].view.scale>1.04,'closer');
  assert.ok(shots[788].view.dx>100&&Math.abs(shots[788].centerX-1154)<25,'second outward aside');
  assert.ok(shots.slice(wheel).every(s=>s.view.scale===1&&s.view.dx===0),'wheel did not interrupt');
  assert.deepEqual(p.errors,[]);assert.deepEqual(p.requests,[]);
}
async function encode(source){
  const file=path.join(root,'master.tmp.mp4');
  const proc=spawn('ffmpeg',['-hide_banner','-v','error','-nostdin','-y','-f','image2pipe',
    '-framerate','30','-c:v','png','-i','pipe:0','-an','-vf','scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p',
    '-c:v','libx264','-crf','14','-preset','veryfast','-threads','6','-pix_fmt','yuv420p',
    '-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
    '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',file],
    {stdio:['pipe','ignore','inherit'],windowsHide:true});
  const done=once(proc,'close');
  try {
    await pipeline(source,proc.stdin);const [code]=await done;assert.equal(code,0);
  }catch(e){if(proc.exitCode===null)proc.kill();throw e;}
  const {streams}=JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',file],{encoding:'utf8',windowsHide:true}));
  assert.equal(streams.length,1);
  const [v]=streams;
  assert.deepEqual([v.width,v.height,v.r_frame_rate,v.codec_name,Number(v.nb_frames)],[1600,900,'30/1','h264',nframes]);
  fs.renameSync(file,path.join(root,'motion.mp4'));
}
(async()=>{
  if(![undefined,'check','--check','probe','record'].includes(process.argv[2]))
    throw Error('Usage: node film.cjs [check|probe|record]');
  const lineset=lines();
  if(['check','--check'].includes(process.argv[2])){
    checkModel();
    for(const {id,at,duration} of lineset)console.log('OK',id,at,duration);
    return;
  }
  const record=process.argv[2]==='record';
  const browser=await chromium.launch(opts);
  try{
    const p=await open(browser,{seed:Number(process.env.FILM_SEED)||42});
    assert.ok(p.initial.held&&p.initial.daily&&p.initial.projection);
    const shots=[];
    const source=capture(p,record,shots,lineset);
    if(record)await encode(source); else for await(const unused of source)void unused;
    console.log('OK',record?'master':'probe',shots.length,'frames',shots.length/fps,'seconds');
    await p.close();
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
