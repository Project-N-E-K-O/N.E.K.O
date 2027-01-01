'use strict';
// node check-dub.cjs [--stress|--dubbed] [lang ...]
// Stress uses the shortest and longest available take lengths, never the files as release voices.
const fs=require('node:fs'),path=require('node:path');
const {pathToFileURL}=require('node:url');
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const {home}=require('../yui-everyday/paths.cjs');
const {out,languages}=require('./build-core.cjs');
const args=process.argv.slice(2);
const stress=args.includes('--stress'),dubbed=args.includes('--dubbed');
assert(!stress||!dubbed);
const selected=args.filter(s=>!s.startsWith('--'));
const langs=selected.length?selected:stress?['ko']:languages;
assert(langs.every(s=>languages.includes(s)));
const dir=path.join(home,'qa-dub-clock');
fs.mkdirSync(dir,{recursive:true});
const scenes=[1,3,5,7,10,14];
const rounds=stress?['short','long']:[dubbed?'dubbed':'current'];
const takeIds=[101,102,103,104,105,106,108,112,302,303,304,305,306,307,308,309,501,502,503,504,505,506,507,508,702,703,704,705,706,707,709,710,711,712,714,715,716];
function lengths(lang,round){
  if(!stress)return {};
  assert.notEqual(lang,'zh-CN');
  const times={};
  for(const id of takeIds){
    const candidates=[];
    for(let index=0;index<6;index++){
      const f=path.join(home,'dub','takes',lang,id+'-'+index+'.wav');
      if(!fs.existsSync(f))continue;
      const wave=fs.readFileSync(f),off=wave.indexOf('data',36);
      assert(off>0&&wave.readUInt32LE(24)===48000&&wave.readUInt16LE(34)===16);
      const pcm=new Int16Array(wave.buffer,wave.byteOffset+off+8,wave.readUInt32LE(off+4)/2);
      let first=-1,last=-1;
      for(let i=0;i<pcm.length;i+=240){
        const end=Math.min(i+240,pcm.length);
        let power=0;
        for(let j=i;j<end;++j)power+=(pcm[j]/32768)**2;
        if(power>(end-i)*.0014**2){if(first<0)first=i;last=end}
      }
      if(last>0)candidates.push((Math.min(pcm.length,last+5760)-Math.max(0,first-2400))/48000);
    }
    assert(candidates.length,id+' takes missing');
    times[id]=round==='short'?Math.min(...candidates):Math.max(...candidates);
  }
  return times;
}
async function attach({times,needDubs,lang,takeIds,verify}){
  await window.week.ready;
  const fail=m=>{throw Error(m)};
  if(document.documentElement.lang!==lang||window.weekLang!==lang)fail('wrong language');
  const checkIds=takeIds.filter(id=>!voiceBank[id]||!voiceBank[id].text);
  if(checkIds.length)fail('missing voice '+checkIds);
  const changed=takeIds.filter(id=>voiceBank[id].dubbed);
  if(needDubs&&lang!=='zh-CN'&&changed.length!==takeIds.length)fail('missing dubs '+takeIds.filter(id=>!voiceBank[id].dubbed));
  if(lang==='zh-CN'&&changed.length)fail('unexpected Chinese redub');
  if(verify){
    const audio=new OfflineAudioContext(1,48000,48000);
    for(const id of takeIds){
      const clip=voiceBank[id];
      const bytes=Uint8Array.from(atob(clip.src.split(',')[1]),c=>c.charCodeAt(0));
      const decoded=await audio.decodeAudioData(bytes.buffer);
      if(Math.abs(decoded.duration-clip.duration)>.04)fail('audio length '+id);
      if(Math.abs(clip.frames.length/clip.fps-clip.duration)>.025)fail('lip length '+id);
    }
  }
  for(const [id,duration] of Object.entries(times))Object.assign(voiceBank[id],{dubbed:true,duration});
  const action=WeekAct.action;
  const seen={};
  WeekAct.action=function(p,step,s,t,a,cat){
    const pose=action.apply(this,arguments);
    const row=seen[step.id]||={};
    row.end=t;
    if(step.id==='count'&&s.option==='A'&&pose.photoLook==='together')row.ready??=t;
    if(step.id==='count'&&s.option==='B'&&pose.action==='cover')row.ready??=t;
    if(step.id==='spark'&&pose.star>.95){row.first??=t;row.last=t}
    if(step.id==='revert'&&pose.star<.01)row.reset=true;
    if(step.id==='left'&&pose.x<910){row.first??=t;row.last=t}
    if(step.id==='chase'&&pose.h>2250)row.first??=t;
    return pose;
  };
  let active=null;
  window.auditTick=async t=>{
    const state=await week.tick(t);
    const caption=document.getElementById('caption');
    const say=week.log.findLast(([at,kind])=>kind==='say');
    if(active&&t<active.end-.001&&caption.hidden)fail('caption cut '+active.id);
    if(say&&!caption.hidden){
      const clip=voiceBank[say[2]];
      if(active&&active.id!==say[2]&&t<active.end-.001)fail('voice interrupted '+active.id);
      active={end:say[0]+clip.duration,id:say[2]};
      if(caption.textContent!==clip.text)fail('wrong subtitle '+say[2]);
      const b=caption.getBoundingClientRect();
      if(b.x<-1||b.right>1601||b.top<0||b.bottom>901||!b.width||caption.scrollHeight>caption.clientHeight+2)fail('subtitle overflow '+say[2]);
    }
    return state;
  };
  window.auditReport=()=>{
    const cues=week.log.filter(x=>x[1]==='say');
    const byId=Object.fromEntries(cues.map(([when,,id])=>[id,when]));
    if(week.log.some(x=>x[1]==='stop'))fail('voice stop');
    for(let i=0;i<cues.length;i++){
      const [t,,id]=cues[i];
      if((cues[i+1]?.[0]??Infinity)<t+voiceBank[id].duration-.001)fail('cue order '+id);
    }
    if(byId[105]!=null){
      const bonk=week.log.find(([,k,id])=>k==='beat'&&id==='bonk')?.[0];
      if(!(seen.chase.first<bonk&&bonk>byId[105]+voiceBank[105].duration-.001))fail('chase or bonk');
    }
    if(byId[302]!=null&&!(seen.left.last>byId[302]+voiceBank[302].duration*.55))fail('left gesture too early');
    if(byId[505]!=null){
      if(!(seen.spark.first<=byId[505]&&seen.spark.last-seen.spark.first>4.35&&seen.revert.reset))fail('star preview');
      if(byId[505]+voiceBank[505].duration>seen.spark.last+.1)fail('505 finishes after star preview');
    }
    if(seen.hush&&byId[307]!=null)fail('silent branch voiced');
    const result={voices:cues.map(x=>x[2]),dubbed:changed.length};
    if(byId[710]!=null){
      const snaps=week.log.filter(([,type,n])=>type==='sfx'&&n==='snap');
      if(snaps.length!==1)fail('shutter count '+snaps.length);
      const t=snaps[0][0],clip=voiceBank[710];
      const ideal=clip.dubbed?Math.max(.4,clip.duration-.12):2.10;
      if(!(seen.count.ready<t&&Math.abs(t-byId[710]-ideal)<.071))fail('shutter pose or time');
      if(!(byId[711]!=null||byId[714]!=null))fail('missing result');
      Object.assign(result,{count:clip.duration,poseAt:seen.count.ready-byId[710],snapAt:t-byId[710]});
    }
    return result;
  };
}
async function route(page,lang,round,scene,times){
  await page.goto('about:blank');
  await page.goto(pathToFileURL(path.join(out,lang+'-week1.html')).href+'#film='+scene,{timeout:45000});
  await page.evaluate(attach,{times,needDubs:dubbed,lang,takeIds,verify:scene===1});
  let previous='',cursor=0,attempt=0,start=0;
  for(let j=0;j<950;j++){
    cursor+=previous==='count'?.05:['spark','left','chase','revert'].includes(previous)?.12:.42;
    const s=await page.evaluate(t=>auditTick(t),cursor);
    if(previous!==s.step){attempt=0;start=cursor;previous=s.step}
    if(s.done){
      assert.equal(s.step,'done');
      assert.equal(s.branch,scene>7?'B':'A');
      const result=await page.evaluate(()=>auditReport());
      if(scene===10)assert.deepEqual(result.voices,[306]);
      if(scene===7||scene===14)assert(result.snapAt>0);
      console.log(lang,round,scene,result.voices.length,result.snapAt?.toFixed(3)||'');
      return {lang,round,scene,...result};
    }
    if(cursor-start>27)throw Error('stalled '+lang+' '+scene+' '+s.step);
    if(s.accepted||!s.key||s.mode==='hold'||!Number.isFinite(s.x)||Date.now()-attempt<250){await page.waitForTimeout(5);continue}
    if(s.age<(s.step==='play'?s.delay:.5))continue;
    await page.mouse.move(s.x,s.y);attempt=Date.now();
    if(s.mode==='click'){
      await page.waitForTimeout(70);
      const n=await page.evaluate(()=>week.state());
      if(n.key===s.key&&!n.accepted)await page.mouse.click(n.x,n.y,{delay:25});
    }else if(s.mode==='wheel'){
      for(let k=0;k<5;k++){await page.mouse.wheel(0,100);await page.waitForTimeout(35)}
    }
  }
  throw Error('step limit');
}
(async()=>{
  const browser=await chromium.launch({headless:true,args:['--enable-gpu','--use-angle=d3d11','--ignore-gpu-blocklist','--disable-background-networking','--enable-unsafe-swiftshader']});
  const queue=langs.flatMap(lang=>rounds.map(round=>({lang,round})));
  try{
    await Promise.all(Array.from({length:Math.min(2,queue.length)},async()=>{
      while(queue.length){
        const {lang,round}=queue.shift();
        const page=await browser.newPage({offline:true,serviceWorkers:'block',viewport:{width:1600,height:900}});
        const report={lang,round,network:0,errors:[],routes:[]};
        page.on('request',r=>{if(/^https?:/.test(r.url()))report.network++});
        page.on('pageerror',e=>report.errors.push(e.message.slice(0,160)));
        try{
          const times=lengths(lang,round);
          for(const scene of scenes)report.routes.push(await route(page,lang,round,scene,times));
          assert.equal(report.network,0);assert.deepEqual(report.errors,[]);
        }catch(e){
          report.errors.push(e.message.slice(0,300));console.error(lang,round,e.message.slice(0,300));process.exitCode=1;
        }finally{
          fs.writeFileSync(path.join(dir,lang+'-'+round+'.json'),JSON.stringify(report,null,2));
          await page.close();
        }
      }
    }));
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
