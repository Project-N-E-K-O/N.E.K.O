'use strict';
const path=require('node:path');
const fs=require('node:fs');
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const {root,readJSON,cached,targetLufs}=require('./encode.cjs');
const {languages,ids,locale,picks,oldBank,combine,align,validate,destination}=require('./build.cjs');

(async()=>{
 const browser=await chromium.launch({headless:true,args:['--disable-background-networking','--mute-audio']});
 try {
  const prior=oldBank(),failures=[],report={};
  const page=await browser.newPage({offline:true,serviceWorkers:'block'});
  page.on('request',()=>failures.push('unexpected request'));
  page.on('pageerror',()=>failures.push('script error'));
  await page.evaluate(()=>{window.decoder=new OfflineAudioContext(1,48000,48000);});
  for(const lang of languages){
    const source=locale(lang);
    const picksFor=picks(lang);
    const file=path.join(destination,lang+'.js');
    const code=fs.readFileSync(file,'utf8');
    const dataset=JSON.parse(code.slice(code.indexOf(']={')+2).trim().slice(0,-1));
    const {bank,ui,name}=dataset;
    assert.deepEqual(Object.keys(bank),ids,lang+' incomplete bank');
    assert.equal(name,source.name);
    assert.deepEqual(ui,source.ui,lang+' ui is stale');
    let count=0,aligned=0,spanStarts=0,retained=0,endingLufs;
    const rows={};
    for(const id of ids){
      const clip=bank[id], tag=lang+'/'+id;
      validate(clip,tag);
      const parts=source.voice[id].split('|').map(s=>s.trim());
      assert.equal(clip.text,combine(lang,parts));
      assert.deepEqual(clip.cues.map(c=>c[1]),parts);
      assert.equal(clip.cues[0][0],0);
      if(id==='1511') {
        assert.equal(clip.cues.length,2,tag+' needs two phrases');
        assert.equal(clip.mood,'shy',tag+' missing blush');
      }
      assert(!clip.text.includes('|'));
      if (lang==='zh-CN' && prior[id]) {
        const ref=prior[id];
        assert(ref.src===clip.src && ref.text===clip.text && ref.duration===clip.duration && ref.fps===clip.fps &&
               JSON.stringify(ref.frames)===JSON.stringify(clip.frames),tag+' reference has changed');
        if (id==='3') assert.equal(clip.cues[1][0],43/60);
        retained++;
      } else {
        const stem=path.join(root,'takes',lang,id+'-'+picksFor[id]);
        const take=readJSON(stem+'.json');
        const out=cached(stem+'.wav',id);
        assert(out.clip.src===clip.src,tag+' does not use its selected take');
        if(id==='1511'){
          endingLufs=out.measure.outputLufs;
          assert(Math.abs(endingLufs-targetLufs(id))<1,tag+' wrong level after encoding');
        }
        assert.deepEqual(clip.cues,align(take,parts,lang,id,out.measure.lead));
        const timing=take.spans.wordStartTimeSeconds;
        for(const [j,[time]] of clip.cues.entries()){
          if(!j)continue;
          assert(timing.some(start=>Math.abs(start-out.measure.lead-time)<.000011),tag+' unaligned cue');
          spanStarts++;
        }
      }
      rows[id]=clip.cues.map(([start],i)=>{
        const end=clip.cues[i+1]?.[0]??clip.duration;
        assert(end-start>.10,tag+' fleeting cue');
        const speech=clip.frames.slice(Math.floor(start*60),Math.ceil(end*60));
        assert(speech.some(([env])=>env>.008),tag+' subtitle spans only silence');
        return +start.toFixed(4);
      });
      aligned+=clip.cues.length-1;
      count+=clip.cues.length;
    }
    assert(spanStarts>0 && aligned>0);
    // Verify that the same assembled bytes load in an offline browser.
    await page.addScriptTag({content:code});
    const decoded=await page.evaluate(async lang=>{
      const bank=window.YuiTakes[lang].bank;
      let maxMs=0,maxRms=0,maxPeak=0,duration=0,clips=0;
      for(const [id,line] of Object.entries(bank)){
        const data=Uint8Array.from(atob(line.src.split(',')[1]),c=>c.charCodeAt(0));
        const audio=await window.decoder.decodeAudioData(data.buffer);
        if(audio.numberOfChannels!==1||audio.sampleRate!==48000)throw Error('Unexpected audio format '+lang+'/'+id);
        const pcm=audio.getChannelData(0);
        let diff=0,peak=0;
        for(let i=0;i<line.frames.length;i++){
          const [r,f]=line.frames[i];
          if(!(r>=0 && r<1 && (f===0 || f>=120 && f<=600))) throw Error('Bad envelope '+lang+'/'+id);
          const start=i*800,end=Math.min(start+800,pcm.length);
          let sq=0;
          for(let j=start;j<end;j++){sq+=pcm[j]*pcm[j];peak=Math.max(peak,Math.abs(pcm[j]));}
          diff+=Math.abs(Math.sqrt(sq/Math.max(end-start,1))-r);
        }
        if(!(peak>.05 && peak<1)) throw Error('Silent or clipped line '+lang+'/'+id);
        maxMs=Math.max(maxMs,Math.abs(audio.duration-line.duration)*1000);
        maxRms=Math.max(maxRms,diff/line.frames.length);maxPeak=Math.max(maxPeak,peak);
        clips++;duration+=audio.duration;
      }
      return {clips,seconds:+duration.toFixed(4),maxMs:+maxMs.toFixed(5),maxRms:+maxRms.toFixed(6),peak:+maxPeak.toFixed(5)};
    },lang);
    assert(decoded.clips===ids.length && decoded.maxMs<1 && decoded.maxRms<.0001,lang+' decoded timing or energy mismatch '+JSON.stringify(decoded));
    report[lang]={...decoded,segments:count,aligned,spanStarts,retained,endingLufs,starts:rows};
    console.log(lang,decoded.clips+' clips',count+' cues',aligned+' timed',decoded.maxMs+'ms max delta',decoded.maxRms+' RMS error');
  }
  assert.equal(await page.evaluate(()=>Object.keys(window.YuiTakes).length),8);
  assert.deepEqual(failures,[]);
  fs.writeFileSync(path.join(__dirname,'voice-audit.json'),JSON.stringify(report,null,2)+'\n');
 }finally{await browser.close();}
})().catch(e=>{console.error(e.message.slice(0,300));process.exitCode=1;});
