'use strict';
// node experiments/yui-everyday/runtime-proof/verify.cjs
// Browser-level proof through real host events. No calls to face.poke,
// NekoEveryday.update, the camera, or the expression sampler from this test.
const {open,opts}=require('./proof.cjs');
const {chromium}=require('playwright');
const assert=require('node:assert/strict'),path=require('node:path');
(async()=>{
  const browser=await chromium.launch(opts);
  try{
    const p=await open(browser,{seed:42});
    const {page}=p;
    assert.ok(p.initial.held && p.initial.daily && p.initial.projection);
    const snap=name=>page.screenshot({path:path.join(__dirname,name+'.png')});
    let frame=0, minGap=Infinity;
    async function advance(n,amp=0) {
      let last;
      for(let i=0;i<n;i++){
        last=await p.tick(++frame/30,amp);
        assert.deepEqual(last.saved,p.initial.original);
        if(last.rightGap!==null)minGap=Math.min(minGap,last.rightGap);
      }
      return last;
    }
    const resting=s=>assert.deepEqual(s.view,{scale:1,dx:0,dy:0});
    async function observe(name,s){
      console.log(name,frame,s.face,s.view);
      await snap(name);
    }
    async function line(turnId,text,origin='chat') {
      await p.emit('turn-start',{turnId});
      await p.emit('text-delta',{turnId,text,origin,isNewMessage:true,ttsEnabled:true,uiEnabled:true});
      await p.emit('speech-start',{turnId});
      await p.emit('turn-end',{turnId});
      const s=await advance(36,.25);
      await observe(turnId+'-peak',s);
      return s;
    }
    await page.evaluate(()=>{
      window.hits=[];
      proof.model.on('pointertap',e=>hits.push(e.data.originalEvent.isTrusted));
    });
    await advance(3);await snap('ready');
    for(const [action,label] of [[p.click,'click'],[p.tap,'tap']]) {
      await action(1015,345);
      resting(await advance(7)); // the built-in fallback waits 300 ms
      const peak=await advance(29);
      assert.ok(peak.view.scale>1.04);
      await observe(label+'-peak',peak);
      await observe(label+'-smile',await advance(28));
      resting(await advance(55));
      await snap(label+'-release');
      // A second touch has a 16 s cooldown, independent of chat gestures.
      await advance(label==='click'?382:51);
    }
    assert.deepEqual(await page.evaluate(()=>hits),[true,true]);
    const aside=await line('aside','我往边上挪挪。');
    assert.ok(aside.view.dx>100 && aside.view.scale===1);
    assert.ok(Math.abs(aside.centerX-1154)<25,'Outward slide depends on the current hair and sleeve bounds');
    await p.emit('speech-end',{turnId:'aside'});
    resting(await advance(126));
    console.log('Rightmost slide',aside.centerX,'minimum visible right margin',minGap);
    assert.ok(Number.isFinite(minGap)&&minGap>=5);
    const heard=await line('heard','我听着呢。');
    assert.ok(heard.view.scale>1.03 && heard.face==='speaking');
    await p.emit('speech-end',{turnId:'heard'});
    await observe('heard-smile',await advance(25));
    resting(await advance(101));
    const close=await line('close','（凑近你）我在看你呀。');
    assert.ok(close.view.scale>1.04);
    await p.emit('speech-cancel',{turnId:'close'});
    resting(await advance(1));
    await snap('cancel');
    await advance(162);
    resting(await line('mirror','我往旁边挪挪。','mirror'));
    await p.emit('speech-end',{turnId:'mirror'});
    resting(await line('ordinary','阳台那盆小薄荷又长了两片新叶子。'));
    await p.emit('speech-end',{turnId:'ordinary'});
    assert.deepEqual(p.errors,[]);assert.deepEqual(p.requests,[]);
    console.log('Passed',frame,'frames. No off-host requests. Position and scale unchanged.',p.initial.original);
    await p.close();
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
