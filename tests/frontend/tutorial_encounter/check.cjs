'use strict';
// node tests/frontend/tutorial_encounter/check.cjs [a|b ...]
// Only begin and finish use an ephemeral loopback port.
// The composed frame originates in the production React input, chat-host,
// app-chat-adapter and app-buttons. We intercept its socket.send only. The
// browser's exact JSON and four ASGI headers go to the test service via stdin.
// No connection establishment, WS framing, live provider or response playback.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {spawn}=require('node:child_process');
const readline=require('node:readline');
const os=require('node:os');
const root=path.resolve(__dirname,'../../..');
const {chromium}=require('playwright');
const {success}=require('../tutorial_encounter_host.browser.cjs');
const words=['我喜欢雨停后的空气。','晚饭做什么好呢'];
const http=require('node:http');
const python=process.env.QA_PYTHON;
const sandbox=fs.mkdtempSync(path.join(os.tmpdir(),'neko-tutorial-'));
console.log('Test directory',sandbox);
// Both browser harnesses can use a staged release without copying voice assets.
process.env.YUI_STAGE_DIR=process.env.YUI_STAGE_DIR
  ?path.resolve(process.env.YUI_STAGE_DIR):path.join(root,'static/tutorial/encounter');
assert(fs.existsSync(path.join(process.env.YUI_STAGE_DIR,'stage.html')), 'Install the tutorial stage assets before running the bridge test');
const timeout=60000;
function service(provider,apiOrigin){
  const interpreter=python?['--no-project','--python',python]:['--no-sync'];
  const env={...process.env,PYTHONUTF8:'1',QA_ORIGIN:apiOrigin,QA_PROVIDER:provider,
    QA_SANDBOX:sandbox,TEMP:sandbox,TMP:sandbox,TMPDIR:sandbox};
  delete env.PYTHONOPTIMIZE;
  const p=spawn('uv',['run','--offline',...interpreter,'python','-u','-B',path.join(__dirname,'fixture.py')],{
    cwd:root,windowsHide:true,env
  });
  p.stderr.on('data',buf=>{if(process.env.BRIDGE_DEBUG)process.stderr.write(buf)});
  let seq=0;
  const pending=new Map();
  function wait(id){
    return new Promise((resolve,reject)=>{
      const abort=setTimeout(()=>{pending.delete(id);reject(Error('Timeout waiting for '+id))},timeout);
      pending.set(id,{resolve:v=>{clearTimeout(abort);resolve(v)},reject:e=>{clearTimeout(abort);reject(e)}});
    });
  }
  const ready=wait('ready');
  const exit=new Promise(resolve=>p.once('close',status=>{
    for(const record of pending.values())record.reject(Error('Service exited'));
    pending.clear();resolve(status);
  }));
  p.on('error',err=>{for(const record of pending.values())record.reject(err)});
  readline.createInterface({input:p.stdout}).on('line',line=>{
    if(!line.startsWith('BRIDGE:'))return;
    const packet=JSON.parse(line.slice(7)),record=pending.get(packet.id);
    pending.delete(packet.id);
    if(!record)return;
    if(packet.data.error)record.reject(Error('Fixture rejected command '+packet.id+': '+packet.data.error));
    else record.resolve(packet.data);
  });
  const call=async(action,data={},headers={})=>{
    const id=++seq;
    const res=wait(id);
    p.stdin.write(JSON.stringify({id,action,data,headers})+'\n');
    return res;
  };
  return {ready,call,async close(){p.stdin.end();assert.equal(await exit,0)}};
}

async function prepare(page) {
  page.setDefaultTimeout(9000);
  if(process.env.BRIDGE_DEBUG)page.on('console',e=>{
    if(['error','warning'].includes(e.type()))console.warn('browser',e.type(),e.text().slice(0,145));
  });
  await page.evaluate(()=>{
    // Exercise the real app-shell bindings, optimistic message and serialiser.
    // No connection is established. Retain complete outgoing frames in memory.
    const registry=window.__NEKO_APP_SHELL__;
    appState.isTextSessionActive=true;
    window.resetProactiveChatBackoff=()=>{};
    appState.proactiveChatEnabled=false;
    window.master_display_name='合成访客';
    window.master_name='合成访客';
    window.getCurrentTimeString=()=>'10:00';
    registry.initDomain('app-chat-text-utils');
    registry.initDomain('app-chat-adapter');
    registry.initDomain('app-buttons');
    appButtons.init();
  });
}
async function submit(page, text, expected) {
  const edit=page.locator('#react-chat-window-root textarea.composer-input').first();
  await edit.waitFor({state:'visible'});
  assert.equal(await edit.inputValue(),'');
  await edit.click();
  await page.keyboard.insertText(text);
  assert.equal(await edit.inputValue(),text);
  await page.keyboard.press('Enter');
  await page.waitForFunction(n=>sentFrames.length>=n,expected);
  await page.waitForTimeout(160);
  const frames=await page.evaluate(()=>sentFrames);
  assert.equal(frames.length,expected,'Expected exactly one WS frame per Enter');
  const packet=frames.at(-1);
  assert.equal(packet.action,'stream_data');
  assert.equal(packet.input_type,'text');
  assert.equal(packet.source,'react-chat-window');
  assert.ok(packet.request_id && frames.slice(0,-1).every(f=>f.request_id!==packet.request_id));
  assert.equal(packet.data,text);
  assert.equal(await edit.inputValue(),'');
  assert.ok(await page.evaluate(s=>reactChatWindowHost.getState().messages.some(
    m=>m.role==='user' && m.status==='sent' && m.blocks.some(b=>b.text===s)),text),'Missing optimistic React bubble');
  return packet;
}
async function run(browser,scenario){
  const choice=scenario;
  const desktop=choice==='b',provider=desktop?'gemini':'openai';
  const server=http.createServer();
  await new Promise((resolve,reject)=>server.once('error',reject).listen(0,'127.0.0.1',resolve));
  const apiOrigin='http://127.0.0.1:'+server.address().port;
  const py=service(provider,apiOrigin);
  const context=await browser.newContext({viewport:{width:1360,height:790},serviceWorkers:'block',permissions:[]},apiOrigin);
  const counts=[],posts=[],cuesPerRequest=[];
  let mediaGapMs;
  try{
    const identity=await py.ready;
    assert.equal(identity.lanlan_name,'小满');
    assert.equal(identity.provider,provider);
    console.log(scenario,'fixture ready');
    const check=async (n,label,result=null)=>{
      const view=result||await py.call('inspect');
      assert.equal(view.calls,n);
      assert.equal(view.requests.length,n);
      assert.equal(view.lanlan_name,identity.lanlan_name);
      assert.equal(view.memory_writes,0);
      assert.equal(view.tutorial_progress_writes,0);
      assert.ok(view.history.every(line=>!line.includes('教程小剧场')));
      counts.push([label,n]);console.log(scenario,label,n);
      return view;
    };
    const bridge={identity,prepare,
      async request(action,data,headers){
        assert.equal(headers.origin,apiOrigin);
        assert.equal(headers['sec-fetch-site'],'same-origin');
        assert.equal(headers['content-type'],'application/json');
        assert.ok(headers['x-csrf-token']===identity.csrf);
        assert.equal(data.character_uid,identity.character_uid);
        assert.equal(data.lanlan_name,identity.lanlan_name);
        const expectedFields=['character_uid','lanlan_name','pid','tid'];
        if(action==='finish')expectedFields.push('choice','completed','ticket');
        assert.deepEqual(Object.keys(data).sort(),expectedFields.sort());
        if(action==='finish')assert.equal(data.choice,choice);
        posts.push(action);
        const response=await py.call(action,data,headers);
        assert.ok(response.ok,'Rejected app route '+action+' '+(response.reason||''));
        if(action==='begin')bridge.ticket=response.ticket;
        if(action==='finish')assert.equal(response.status,'pending');
        await check(0,action);
        return response;
      },
      async beforeReturn(page,gapMs){
        assert.ok(Number.isFinite(gapMs));
        mediaGapMs=gapMs;
        assert.deepEqual(posts,['begin']);
        if(page)assert.equal(await page.evaluate(()=>sentFrames.length),0);
        await check(0,'line-1511-ended');
      },
      async verify(page,actual,send=submit){
        assert.equal(actual,choice);
        assert.deepEqual(posts,['begin','finish']);
        if(page)assert.equal(await page.evaluate(()=>sentFrames.length),0);
        await check(0,'composer-open');
        for(const [i,text] of words.entries()){
          const frame=await send(page,text,i+1);
          assert.deepEqual(Object.keys(frame).sort(),['action','data','input_type','request_id','source']);
          const result=await check(i+1,'message-'+(i+1),await py.call('text',frame));
          const request=result.requests[i];
          assert.equal(request.filter(line=>line===text).length,1);
          // Gemini config.system_instruction sits outside contents. The
          // fixture reads each provider's actual settings for each turn.
          assert.deepEqual(result.systems,Array(i+1).fill('你叫小满。'));
          assert.ok(result.history.includes('你叫小满。'));
          if(provider==='openai')assert.ok(request.includes('你叫小满。'));
          assert.ok(!result.history.join('').includes('教程小剧场'));
          const references=request.filter(line=>line.includes('教程小剧场'));
          assert.equal(references.length,i===0?1:0);
          cuesPerRequest.push(references.length);
          if(!i){
            const cue=references[0];
            assert.equal(request.indexOf(cue),request.indexOf(text)+1);
            for(const marker of ['林悠怡','车站','学雨声','剧本'])
              assert.ok(cue.includes(marker),marker);
            const lines=[...cue.matchAll(/「([^」]+)」/g)].map(match=>match[1]);
            assert.equal(lines.length,2);
            assert.ok(lines[0].includes('我就是想跟你再待一会儿'));
            assert.equal(lines[1],'刚才那句，是剧本里的。');
            // Check the authored stage facts only. The model's response is free-form.
            assert.ok(cue.includes('」这句出自剧本。她红着脸，停了两秒多，又说「'+lines[1]+'」演出已结束。'));
            assert.ok(cue.includes('保持原身份')&&cue.includes('别当成现实经历'));
            assert.equal(cue.includes('猫耳朵'),choice==='a');
            assert.equal(cue.includes('打雷'),choice==='b');
            assert.ok(!cue.includes('月台尽头'));
          }
        }
        const done=await check(2,'done',await py.call('done'));
        assert.equal(done.choice,choice);
        // Missing history would also remove the cue. Check that the ordinary
        // user/assistant pair survived, in order, in both views.
        const between=lines=>{
          const start=lines.indexOf(words[0]),end=lines.indexOf(words[1]);
          assert.ok(start>=0 && end===start+2);
          return lines[start+1];
        };
        const firstReply=between(done.history);
        assert.ok(firstReply);
        assert.equal(between(done.requests[1]),firstReply);
        if(page)assert.equal(await page.evaluate(()=>sentFrames.length),2);
      }
    };
    server.on('request',async(req,res)=>{
      try{
        if(browser.serve && await browser.serve(req,res,bridge))return;
        const match=/^\/api\/icebreaker\/tutorial-theater\/(begin|finish)$/.exec(req.url);
        assert.ok(match && req.method==='POST' && req.headers.host===server.address().address+':'+server.address().port);
        assert.ok(req.headers.origin===apiOrigin && req.headers['x-csrf-token']===identity.csrf);
        const parts=[];
        for await(const chunk of req)parts.push(chunk);
        const data=JSON.parse(Buffer.concat(parts).toString('utf8'));
        const names=['origin','content-type','x-csrf-token','sec-fetch-site'];
        const headers=Object.fromEntries(names.map(k=>[k,req.headers[k]]));
        const result=await bridge.request(match[1],data,headers);
        res.writeHead(200,{'content-type':'application/json','cache-control':'no-store'});
        res.end(JSON.stringify(result));
      }catch(e){
        console.error('Rejected loopback test command',e.name);
        res.writeHead(400,{'content-type':'application/json'});res.end('{"ok":false}');
      }
    });
    if(browser.runDesktop) await browser.runDesktop(bridge);
    else await success(context,'zh-CN',desktop,true,bridge);
    const result={choice,provider,mode:desktop?'compact + pet':'web',counts,posts,actualReact:true,
      outbound:'production stream_data',transport:'browser HTTP on loopback + Python ASGI + in-memory mock socket',
      actorSeparated:true,providerIdentityVerified:true,validatedSameOriginHeaders:true,
      lastStoryLine:1511,mediaGapMs,cuesPerRequest,ordinaryHistoryRetained:true,
      liveProvider:false,storedTutorial:false,pass:true};
    fs.writeFileSync(path.join(sandbox,'result-'+scenario+'.json'),JSON.stringify(result,null,2)+'\n');
  }finally{
    await context.close();
    server.closeAllConnections();
    await new Promise(resolve=>server.close(resolve));
    await py.close();
  }
}

module.exports={run,sandbox};
if(require.main===module)(async()=>{
 const available=['a','b'];
 const args=process.argv.slice(2),choices=args.length?args:available;
 assert.ok(choices.every(c=>available.includes(c)));
 const browser=await chromium.launch({channel:'chromium',headless:true,chromiumSandbox:true,args:[
    '--disable-background-networking','--mute-audio']});
 try{for(const choice of choices)await run(browser,choice)}
 finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
