'use strict';
// NEKO_YUI_DIR points to the folder containing yui-lolita.model3.json.
// node runtime-proof/movie/localize.cjs [--check] [zh-CN en ...]
// Every locale uses a real host pass, localized chat events, and its own
// recorded voice envelopes. Only the playback review text is composited.
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const {spawn,execFileSync}=require('node:child_process');
const {once}=require('node:events');
const {pipeline}=require('node:stream/promises');
const {chromium}=require('playwright');
const {release,model}=require('../../paths.cjs');
process.env.NEKO_YUI_DIR=model;
const {open,opts}=require('../proof.cjs');
const {bankOf,inspect}=require('../../shoot/mix.cjs');
const {soundtrack}=require('../../score.cjs');
const labels=require('./labels.cjs');
const fps=30,count=855,samples=count*1600,click=20,wheel=792;
const steps=[0,5.48,12.45,18.36,24.58,count/fps];
const clamp=x=>Math.max(0,Math.min(1,x));
const smooth=x=>clamp(x)**2*(3-2*clamp(x));
function pointer(n) {
  if(n<48){
    const u=smooth((n-2)/16)-smooth((n-25)/18)*.82;
    return {x:Math.round(580+354*u),y:Math.round(499-197*u-30*Math.sin(Math.PI*u)),
      alpha:smooth(n/5)*(1-smooth((n-29)/14)),beat:(n-click)/12,wheel:false};
  }
  const u=smooth((n-767)/21)-smooth((n-801)/19);
  return {x:Math.round(870+284*u),y:Math.round(698-143*u-26*Math.sin(Math.PI*u)),
    alpha:smooth((n-766)/8)*(1-smooth((n-803)/13)),beat:(n-wheel)/15,wheel:true};
}
function voices(bank) {
  return [[207,8],[390,4],[570,5]].map(([n,id])=>{
    const {frames,fps:rate,text,duration}=bank[id];
    const env=frames.map(v=>Array.isArray(v)?v[0]:v);
    const loud=env.filter(v=>v>.01).sort((a,b)=>a-b);
    const ref=Math.max(.065,Math.min(.255,loud[Math.floor(loud.length*.93)]||.155));
    assert(rate===60&&loud.length>1&&env.every(Number.isFinite));
    return {n,id,text,duration,at:n/fps,env,ref};
  });
}
function mouth(line,n,last) {
  let goal=0;
  if(line){
    const i=2*(n-line.n), peak=Math.max(line.env[i]||0,(line.env[i-1]||0)*.8);
    goal=.86*clamp((peak-.004)/line.ref)**.68;
  }
  return last+(goal-last)*(1-Math.exp(-1/fps/(goal>last?.018:.037)));
}

function setup({lang,copy,cues,steps}) {
  const {app,manager,model}=proof;
  manager._debouncedSnapCheck=()=>{};
  manager.setupWheelZoom(model);
  document.documentElement.lang=lang;
  const make=()=>{
    const c=document.createElement('canvas');
    c.width=1600;c.height=900;
    return c;
  };
  const backdrop=make(), screen=make();
  const bg=backdrop.getContext('2d');
  bg.translate(1120,342);bg.scale(1584,789);
  const fade=bg.createRadialGradient(0,0,0,0,0,1);
  fade.addColorStop(.05,'#fffaf6');fade.addColorStop(.37,'#faf5f2');fade.addColorStop(1,'#e7f3fc');
  bg.fillStyle=fade;bg.fillRect(-1,-1,2,2);
  const ctx=screen.getContext('2d',{alpha:false,willReadFrequently:true});
  const east=['zh-CN','zh-TW','ja','ko'].includes(lang);
  const family=({'zh-CN':'Noto Sans SC','zh-TW':'Noto Sans TC',ja:'Noto Sans JP',ko:'Malgun Gothic'})[lang]||'Segoe UI';
  const ease=x=>.5-.5*Math.cos(Math.PI*Math.max(0,Math.min(1,x)));
  const opacity=(t,a,b,d)=>ease((t-a)/d)*ease((b-t)/d);
  function write(text,y,size,weight,color,width,lines) {
    const parts=text.split(east&&lang!=='ko'?'':' ');
    const space=east&&lang!=='ko'?'':' ';
    for(let px=size;px>=17;px--){
      ctx.font=weight+' '+px+'px "'+family+'", sans-serif';
      const rows=[];
      let row='';
      for(const part of parts){
        const s=row?row+space+part:part;
        if(row&&ctx.measureText(s).width>width){rows.push(row);row=part;}
        else row=s;
      }
      rows.push(row);
      if(rows.length>lines||rows.some(r=>ctx.measureText(r).width>width))continue;
      ctx.fillStyle=color;
      rows.forEach((s,i)=>ctx.fillText(s,102,y+i*px*1.28));
      return y+(rows.length-1)*px*1.28;
    }
    throw Error('Overlong review label '+lang);
  }
  function annotate(t) {
    const idx=steps.findIndex((v,i)=>i<5&&t>=v&&t<steps[i+1]);
    ctx.globalAlpha=opacity(t,steps[idx],steps[idx+1],.19);
    write('0'+(idx+1),370,24,650,'#397c98',44,1);
    for(let k=0;k<5;k++){
      ctx.fillStyle=k===idx?'#328caa':k<idx?'#86b7c6':'#c1d4dc';
      ctx.beginPath();ctx.roundRect(147+k*26,359,20,4,2);ctx.fill();
    }
    const last=write(copy.titles[idx],440,44,640,'#233852',428,2);
    for(const line of cues){
      const alpha=opacity(t,line.at-.08,line.at+line.duration+.54,.15);
      if(alpha<=0)continue;
      ctx.globalAlpha=alpha;
      write(copy.quotes[0]+line.text+copy.quotes[1],last+54,27,450,'#44657b',430,2);
    }
    ctx.globalAlpha=opacity(t,.06,28.5,.24);
    write(copy.note,803,20,440,'#526f83',518,2);
    ctx.globalAlpha=1;
  }
  const arrow=new Path2D('M1 1 L2 28 L9 21 L15 33 L21 30 L15 18 L25 18 Z');
  function cursor({x,y,alpha,beat,wheel}) {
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
  }
  window.inputs=[];
  for(const k of ['pointerdown','pointerup','wheel'])app.view.addEventListener(k,e=>{
    inputs.push({type:e.type,x:e.clientX,y:e.clientY,trusted:e.isTrusted});
  },{capture:true});
  window.imageAt=({t,v,p,record})=>{
    const s=proof.tick(t,v);
    if(record){
      ctx.drawImage(backdrop,0,0);
      ctx.drawImage(app.view,0,0);
      annotate(t);cursor(p);
      s.jpeg=screen.toDataURL('image/jpeg',.985).split(',')[1];
    }else if(Math.round(t*30)%15===0)annotate(t);
    return s;
  };
}

// The stage direction is a synthetic assistant utterance, not #8.
// The localized response is delivered only after she has cleared the centre.
async function* run(host,lang,takes,record) {
  const {page}=host, copy=labels[lang];
  const cues=takes.map(({env,ref,...cue})=>cue);
  await page.evaluate(setup,{lang,copy,cues,steps});
  const turns=[
    {start:180,turnId:'aside',text:copy.aside,end:207+Math.ceil(30*takes[0].duration)},
    {start:390,turnId:'listen',text:takes[1].text,end:390+Math.ceil(30*takes[1].duration)},
    {start:570,turnId:'close',text:copy.lean+takes[2].text,end:570+Math.ceil(30*takes[2].duration)},
    {start:750,turnId:'wheel',text:copy.aside,end:789}
  ];
  const delta=(turnId,text,isNewMessage)=>host.emit('text-delta',
    {turnId,text,origin:'chat',isNewMessage,ttsEnabled:true,uiEnabled:true});
  let last=0,edge=Infinity;
  const shots=[];
  for(let n=0;n<count;n++){
    const t=n/fps,p=pointer(n);
    if(p.alpha>0){
      await page.mouse.move(p.x,p.y);
      if(n===click)await host.click(p.x,p.y);
      if(n===wheel){
        await page.mouse.wheel(0,100);
        await page.waitForFunction(()=>proof.model.scale.x!==proof.original[2],null,{timeout:3500});
      }
    }
    for(const {start,turnId,text,end} of turns){
      if(n===start){
        await host.emit('turn-start',{turnId});
        await delta(turnId,text,true);
        await host.emit('speech-start',{turnId});
        if(turnId!=='aside')await host.emit('turn-end',{turnId});
      }
      if(n===end)await host.emit('speech-end',{turnId});
    }
    if(n===207){
      await delta('aside',takes[0].text,false);
      await host.emit('turn-end',{turnId:'aside'});
    }
    const line=takes.find(l=>n>=l.n&&t<l.at+l.duration);
    last=mouth(line,n,last);
    const v=last;
    const s=await page.evaluate(args=>imageAt(args),{t,v,p,record});
    const expected=host.initial.original.slice();
    if(n>=wheel)expected[2]=expected[3]=expected[2]/1.08;
    assert.deepEqual(s.saved,expected,lang+' pose changed at '+n);
    if(s.rightGap!=null)edge=Math.min(edge,s.rightGap);
    shots.push(s.view);
    if(record)yield Buffer.from(s.jpeg,'base64');
  }
  const inputs=await page.evaluate(()=>window.inputs);
  assert.deepEqual(inputs.map(e=>[e.type,e.trusted,e.x,e.y]),[
    ['pointerdown',true,934,302],['pointerup',true,934,302],['wheel',true,1154,555]]);
  assert.deepEqual(host.errors,[]);assert.deepEqual(host.requests,[]);
  const report=[58,207,225,427,611,788,792].map(i=>[i,+shots[i].scale.toFixed(3),Math.round(shots[i].dx)]);
  console.log(lang,'travel',JSON.stringify(report),'edge',edge);
  assert(shots[58].scale>1.04,'Missing click approach');
  assert(shots[207].dx>95&&shots[225].dx>95&&edge>=5&&Number.isFinite(edge),'Missing outward slide');
  assert(shots[427].scale>1.03,'Missing listening gesture');
  assert(shots[611].scale>1.04,'Missing closer gesture');
  assert(shots[788].dx>95,'Missing second slide');
  assert(shots.slice(wheel).every(s=>s.scale===1&&s.dx===0),'Wheel failed to take over');
}
async function recordVideo(source,target) {
  const proc=spawn('ffmpeg',['-nostdin','-v','error','-y','-f','image2pipe','-framerate','30',
    '-c:v','mjpeg','-threads','2','-i','pipe:0','-an',
    '-vf','scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p',
    '-c:v','libx264','-crf','14','-preset','veryfast','-threads','4','-pix_fmt','yuv420p',
    '-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709',
    '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',target],
    {stdio:['pipe','ignore','inherit'],windowsHide:true});
  const closed=once(proc,'close');
  try { await pipeline(source,proc.stdin);const [code]=await closed;assert.equal(code,0); }
  catch(err){if(proc.exitCode===null)proc.kill();await closed.catch(()=>{});throw err;}
}
function finish(lang,takes,bank,mute,ready) {
  const mix=path.join(release,'clips',lang+'-live.mp4');
  const events=[[click/fps,'sfx','tap'],...takes.map(l=>[l.at,'say',l.id]),
    [19.04,'lean','in'],[19+takes[2].duration-.02,'lean','pulse'],[21.12,'lean','release'],
    [wheel/fps,'sfx','tick']].sort((a,b)=>a[0]-b[0]);
  const {out,music}=soundtrack(7,samples,events,bank);
  for(let j=0;j<out.length;j++)out[j]-=.24*music[j];
  execFileSync('ffmpeg',['-nostdin','-v','error','-y','-i',mute,
    '-f','f32le','-ar','48000','-ac','2','-i','pipe:0',
    '-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-b:a','224k',
    '-af','alimiter=limit=0.61:attack=4:release=60:level=false:latency=true',
    '-video_track_timescale','48000','-movie_timescale','48000','-movflags','+faststart',ready],
    {input:Buffer.from(out.buffer,out.byteOffset,out.byteLength),windowsHide:true});
  const {frames,n,a}=inspect(ready);
  assert.equal(frames,count);assert.equal(n,samples);
  assert(a.codec_name==='aac'&&a.start_pts===0&&a.channels===2&&a.time_base==='1/48000'&&a.duration_ts===samples);
  fs.mkdirSync(path.dirname(mix),{recursive:true});
  fs.renameSync(ready,mix);
  console.log(lang,'OK',count,'frames',samples,'samples');
}
async function make(browser,lang,record){
  assert(Object.hasOwn(labels,lang),'Unknown language');
  const bank=bankOf(lang),takes=voices(bank);
  const host=await open(browser,{seed:42,resolution:record?1:.5});
  const tmp=path.join(__dirname,lang+'-'+process.pid),mute=tmp+'-host.mp4',ready=tmp+'-mix.mp4';
  try{
    assert(host.initial.held&&host.initial.daily&&host.initial.projection);
    const source=run(host,lang,takes,record);
    if(!record){for await(const unused of source)void unused;return;}
    await recordVideo(source,mute);
    finish(lang,takes,bank,mute,ready);
  }finally{
    await host.close();
    for(const file of [mute,ready])fs.rmSync(file,{force:true});
  }
}
async function main(args){
  const record=!args.includes('--check'),names=args.filter(a=>a!=='--check');
  const browser=await chromium.launch(opts);
  try{for(const lang of names.length?names:Object.keys(labels))await make(browser,lang,record);}
  finally{await browser.close();}
}
if(require.main===module)main(process.argv.slice(2)).catch(err=>{console.error(err);process.exitCode=1;});
