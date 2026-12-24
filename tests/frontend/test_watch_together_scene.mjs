import assert from 'node:assert/strict';
import {run} from '../../static/game/games/watch-together/scene.mjs';

async function waitFor(predicate, diagnostics=()=> '') {
  const deadline=Date.now()+5000;
  while(!predicate()) {
    assert.ok(Date.now()<deadline,`scene did not reach the expected state within 5 seconds: ${diagnostics()}`);
    await new Promise(resolve=>setTimeout(resolve,10));
  }
}

async function fixture(confirm, afterDownload=false, usage=null, discover=null, ui=undefined, options={}) {
  const elements = new Map();
  globalThis.document = {createElement(){return {};},getElementById(id) {
    if (!elements.has(id)) elements.set(id,{value:'',textContent:'',disabled:false,children:[],replaceChildren(){this.children=[];},append(child){this.children.push(child);}});
    return elements.get(id);
  }};
  document.getElementById('url');document.getElementById('topic');
  globalThis.location = {search:usage?'?job=selected':'',href:'http://localhost/watch_together'};
  globalThis.history = {replaceState(){}};
  const prompts = [];
  // Interpolation values are appended, so assertions can see them.
  globalThis.window = {i18n:{t:(key,params)=>params?[key,...Object.values(params)].join(' '):key},confirm:message=>{prompts.push(message);return confirm;}};
  const calls = [];
  let watches = [], record;
  const handlers = {};
  const game = {
    runtime:{state:'idle',configure(){},reset(){this.state='idle';},async end(){},async start(){this.state='running';return {ok:true};}},
    speech:{onState(){}},voice:{onState(){},onTranscript(){}},events:{on(name,fn){handlers[name]=fn;}},
    media:{async mount(options){record=options.onEvent;return {async play(){},dispose(){}};},async request(action,payload) {
      calls.push({action,payload});
      if(action==='character'){if(options.character)throw Error('character down');return options.lookup ?? {lanlan_name:'cat'};}
      if(action==='history'){
        if(options.history>0){options.history--;throw Error('history down');}
        return {analyses:usage?[{job:'selected',version:'v',status:'ready'}]:[],watches};
      }
      if(action==='watches')return {watches};
      if(action==='watch'){watches=[{job:'selected',progress:payload.position || 0,last_watched:'now'}];return {id:'watch-1'};}
      if(action==='load')return {status:'ready',video:'/video',id:'selected',version:'v',bvid:'BV1GJ411x7h7',title:'Cats',usage,events:[]};
      if(action==='discover')return discover ? discover() : {video:null};
      if(action==='prepare') {
        if(afterDownload) {
          if(payload.confirmation_job){game.disposed=true;return {ok:true};}
          return {id:'downloaded'};
        }
        if(!payload.confirmed_duration)return {confirmation_required:true,video:{title:'Long',duration:301,url:'BV1GJ411x7h7'}};
        game.disposed=true;return {id:'prepared'};
      }
      if(action==='preparation' && afterDownload)return {status:'awaiting_confirmation',confirmation_required:true,confirmation_video:{title:'Boundary',duration:300.04}};
      throw Error(action);
    }}
  };
  const boot = run(game,options.name ?? 'cat',ui);
  if(options.duringBoot)await options.duringBoot(game,elements);
  await boot;
  return {game,elements,calls,prompts,handlers,record:event=>record(event)};
}
// The library can render before /character returns. A late reply must not move
// heartbeats away from a route already opened for a different default role.
for (const mode of ['manual', 'automatic', 'explicit', 'lookup-failed', 'closed', 'stopped']) {
  let resolveName, rejectName, finishAvatar;
  const lookup = new Promise((resolve,reject)=>{resolveName=resolve;rejectName=reject;});
  const starts = [];
  const name = mode==='explicit' ? 'Fern' : '';
  const {calls,handlers}=await fixture(false,false,{total_tokens:1},null,undefined,{
    name,lookup,
    async duringBoot(game,elements) {
      const mounting=new Promise(resolve=>{finishAvatar=resolve;});
      game.avatar={mount:()=>mounting};
      game.dispose=()=>{game.disposed=true;};
      game.runtime.start=async ({lanlan_name})=>{
        starts.push(lanlan_name || 'Pine');
        game.runtime.state='running';
        return {ok:true};
      };
      await waitFor(()=>elements.get('history')?.children.length);
      await elements.get('history').children[0].onclick();
      let play;
      if(mode==='automatic' || mode==='stopped') {
        const toggle=elements.get('automatic-enabled');
        toggle.checked=true;toggle.onchange();
        await new Promise(resolve=>setTimeout(resolve,0));
      } else play=elements.get('play').onclick();
      if(mode==='closed')await window.nekoBeforeWindowClose();
      if(mode==='stopped')await elements.get('watch-stop').onclick();
      assert.deepEqual(starts,name ? ['Fern'] : [],mode);
      if(mode==='lookup-failed')rejectName(Error('character down'));
      else resolveName({lanlan_name:'Fern',model_type:'vrm',vrm_path:'/avatar'});
      if(mode!=='closed' && mode!=='stopped') {
        await waitFor(()=>elements.get('play').hidden);
        assert.deepEqual(starts,[mode==='lookup-failed' ? 'Pine' : 'Fern'],mode);
      }
      finishAvatar({});
      await play;
    },
  });
  handlers['runtime-inactive']();
  assert.equal(calls.filter(call=>call.action==='character').length,1,mode);
  if(mode==='closed' || mode==='stopped')assert.deepEqual(starts,[],mode);
  if(mode==='closed')assert.ok(!calls.some(call=>call.action==='watches'),'no refresh after close');
}
console.log('watch-together scene: early Play and automatic start share the role lookup; exit cancels both');

const cancel = await fixture(false);
cancel.elements.get('url').value='BV1GJ411x7h7';
await cancel.elements.get('prepare').onsubmit({preventDefault(){}});
assert.equal(cancel.prompts.length,1);
assert.equal(cancel.calls.filter(call=>call.action==='prepare').length,1);
assert.match(cancel.elements.get('status').textContent,/cancelled/);
const accept = await fixture(true);
accept.elements.get('url').value='BV1GJ411x7h7';
await accept.elements.get('prepare').onsubmit({preventDefault(){}});
assert.equal(accept.calls.filter(call=>call.action==='prepare').length,2);
assert.equal(accept.calls.at(-1).payload.confirmed_duration,301);
const empty = await fixture(false);
empty.elements.get('topic').value='cats';
await empty.elements.get('discover').onsubmit({preventDefault(){}});
assert.equal(empty.calls.at(-1).payload.topic,'cats');
assert.equal(empty.calls.filter(call=>call.action==='prepare').length,0);
assert.match(empty.elements.get('status').textContent,/noCandidates/);
console.log('watch-together scene: cancel, confirm and empty discovery passed');
for (const accepted of [true,false]) {
  const boundary = await fixture(accepted,true);
  boundary.elements.get('url').value='BV1GJ411x7h7';
  await boundary.elements.get('prepare').onsubmit({preventDefault(){}});
  assert.equal(boundary.prompts.length,1);
  assert.match(boundary.prompts[0],/301s/);
  const decision=boundary.calls.at(-1).payload;
  assert.equal(decision.confirmation_job,'downloaded');
  assert.equal(decision.accepted,accepted);
  assert.equal(decision.confirmed_duration,300.04);
}
console.log('watch-together scene: post-download confirmation and cancellation passed');
const legacy = await fixture(false,false,{input_tokens:24652,output_tokens:918,total_tokens:25570});
assert.match(legacy.elements.get('usage').textContent,/24652/);
assert.match(legacy.elements.get('usage').textContent,/25570/);
await legacy.elements.get('discover').onsubmit({preventDefault(){}});
assert.deepEqual(legacy.calls.at(-1).payload,{topic:'Cats',exclude:['BV1GJ411x7h7']});
const missing = await fixture(false,false,{input_tokens:0,calls:[]});
assert.match(missing.elements.get('usage').textContent,/unrecorded/);
console.log('watch-together scene: legacy totals and manual discovery exclusions passed');
const watching = await fixture(false,false,{total_tokens:1});
assert.match(watching.elements.get('watches').textContent,/noWatches/);
await watching.elements.get('play').onclick();
assert.match(watching.elements.get('watches').textContent,/Cats.*0:00/);
watching.record({type:'ended',position:122});
await new Promise(resolve=>setTimeout(resolve,0));
assert.match(watching.elements.get('watches').textContent,/Cats.*2:02/);
watching.handlers['runtime-inactive']();
console.log('watch-together scene: persisted watch start and completion refresh without reload');
const mediaFailure=await fixture(false,false,{total_tokens:1});
let mediaMounts=0,mediaDisposals=0,failureRouteEnds=0;
const mountBeforeFailure=mediaFailure.game.media.mount;
mediaFailure.game.media.mount=async options=>{
  mediaMounts++;
  const controller=await mountBeforeFailure(options);
  return {...controller,dispose(){mediaDisposals++;mediaFailure.elements.get('video').src='';}};
};
mediaFailure.game.runtime.end=async()=>{failureRouteEnds++;mediaFailure.game.runtime.state='ended';};
await mediaFailure.elements.get('play').onclick();
assert.equal(mediaFailure.elements.get('play').hidden,true);
mediaFailure.record({type:'error'});
await waitFor(()=>failureRouteEnds===1 && !mediaFailure.elements.get('play').disabled);
assert.equal(mediaDisposals,1,'asynchronous failure releases the mounted media controller');
assert.equal(mediaFailure.elements.get('video').src,'/video');
assert.equal(mediaFailure.elements.get('play').hidden,false);
assert.equal(mediaFailure.elements.get('video').controls,false);
assert.ok(mediaFailure.calls.some(call=>call.action==='watch' && call.payload.event?.type==='exit'));
await mediaFailure.elements.get('play').onclick();
assert.equal(mediaMounts,2,'manual retry mounts a fresh controller');
assert.equal(mediaFailure.elements.get('play').hidden,true);
mediaFailure.handlers['runtime-inactive']();
console.log('watch-together scene: asynchronous media error releases playback and permits manual retry');
for(const paused of [true,false]) {
  const enabling=await fixture(false,false,{total_tokens:1});
  let enablingPlays=0,enablingMounts=0;
  const enablingRuntimeCalls={start:0,reset:0};
  for(const method of ['start','reset']) {
    const original=enabling.game.runtime[method];
    enabling.game.runtime[method]=function(...args){enablingRuntimeCalls[method]++;return original.apply(this,args);};
  }
  const originalMount=enabling.game.media.mount;
  enabling.game.media.mount=async options=>{
    enablingMounts++;
    const controller=await originalMount(options);
    return {...controller,async play(){enablingPlays++;enabling.elements.get('video').paused=false;}};
  };
  await enabling.elements.get('play').onclick();
  const runtimeAfterPlay={...enablingRuntimeCalls};
  enabling.elements.get('video').paused=paused;
  enabling.elements.get('automatic-enabled').checked=true;
  enabling.elements.get('automatic-enabled').onchange();
  await waitFor(()=>enabling.calls.some(call=>call.action==='discover'));
  assert.equal(enablingPlays,paused?2:1,'enabling automatic resumes only paused playback');
  assert.equal(enablingMounts,1,'resume reuses the mounted media controller');
  assert.deepEqual(enablingRuntimeCalls,runtimeAfterPlay,'enabling automatic preserves the running route without start or reset');
  assert.equal(enabling.elements.get('video').paused,false);
  await enabling.elements.get('watch-stop').onclick();
}
console.log('watch-together scene: enabling automatic resumes paused playback without restarting active playback');
const overlapping=await fixture(false,false,{total_tokens:1});
let finishWatchStart,overlapStarts=0,overlapMounts=0;
const overlapRequest=overlapping.game.media.request;
overlapping.game.media.request=(action,payload)=>{
  if(action==='watch' && payload.action==='start') {
    overlapStarts++;
    return new Promise(resolve=>{finishWatchStart=()=>resolve({id:'shared-watch'});});
  }
  return overlapRequest(action,payload);
};
const overlapMount=overlapping.game.media.mount;
overlapping.game.media.mount=options=>{overlapMounts++;return overlapMount(options);};
const initialPlay=overlapping.elements.get('play').onclick();
await waitFor(()=>finishWatchStart);
overlapping.elements.get('automatic-enabled').checked=true;
overlapping.elements.get('automatic-enabled').onchange();
await new Promise(resolve=>setTimeout(resolve,20));
assert.equal(overlapStarts,1,'automatic shares the pending manual watch start');
finishWatchStart();await initialPlay;
await waitFor(()=>overlapping.calls.some(call=>call.action==='discover'));
assert.equal(overlapMounts,1);
await overlapping.elements.get('watch-stop').onclick();
assert.ok(overlapping.calls.some(call=>call.action==='watch' && call.payload.id==='shared-watch' && call.payload.event?.type==='exit'));
for(const analyses of [[],[{job:'unplayable',status:'incomplete'}]]) {
  const incomplete=await fixture(false);
  let preparationPolls=0;
  const originalRequest=incomplete.game.media.request;
  incomplete.game.media.request=async(action,payload)=>{
    if(action==='prepare')return {id:'unplayable'};
    if(action==='preparation'){preparationPolls++;return {status:'ready',persistence_complete:true};}
    if(action==='history')return {analyses};
    return originalRequest(action,payload);
  };
  await incomplete.elements.get('prepare').onsubmit({preventDefault(){}});
  assert.equal(preparationPolls,1);
  assert.match(incomplete.elements.get('status').textContent,/prepareFailed/);
  assert.equal(incomplete.elements.get('prepare-button').disabled,false);
}
const ownership=await fixture(false,false,{total_tokens:1});
ownership.game.media.mount=async()=>({dispose(){},async play(){throw Object.assign(Error('Another watch scene owns the audio'),{name:'AudioOwnershipError'});}});
ownership.elements.get('automatic-enabled').checked=true;
ownership.elements.get('automatic-enabled').onchange();
await waitFor(()=>!ownership.elements.get('automatic-enabled').checked && !ownership.elements.get('automatic-enabled').disabled);
assert.equal(ownership.calls.some(call=>['discover','prepare'].includes(call.action)),false,'ownership failure must not spend on replacement videos');
assert.equal(ownership.elements.get('video').src,'/video');
assert.equal(ownership.elements.get('play').disabled,false);
console.log('watch-together scene: shared watch start, terminal unplayable result and ownership stop passed');
let finishOldDiscovery, discoveryCount=0;
const retrying=await fixture(false,false,{total_tokens:1},()=>{
  discoveryCount++;
  return discoveryCount===1 ? new Promise(resolve=>{finishOldDiscovery=resolve;}) : {video:null};
});
const prefetch=retrying.elements.get('prefetch-enabled');
prefetch.checked=true;
await retrying.elements.get('play').onclick();
assert.equal(discoveryCount,1);
prefetch.checked=false;prefetch.onchange();
prefetch.checked=true;prefetch.onchange();
assert.equal(discoveryCount,1,'invalidated work still owns queue');
finishOldDiscovery({video:null});
await new Promise(resolve=>setTimeout(resolve,0));
assert.equal(discoveryCount,2,'queue release retries current selection exactly once');
retrying.handlers['runtime-inactive']();
console.log('watch-together scene: queue release retries current playback without duplicate prefetch');

for (const failureStage of ['prepare', 'preparation']) for (const failureCount of [1,2]) {
  let attempts=0;
  const retry=await fixture(false,false,{total_tokens:1},()=>({video:{bvid:attempts>=2?'replacement':'transient',url:'candidate',title:'Candidate'}}));
  const original=retry.game.media.request;
  retry.game.media.request=async(action,payload)=>{
    if(action==='prepare'){
      attempts++;
      if(failureStage==='prepare' && attempts<=failureCount)throw Error('temporary submission failure');
      return {id:'next-job'};
    }
    if(action==='preparation')return {status:failureStage==='preparation' && attempts<=failureCount?'error':'ready'};
    if(action==='history')return {analyses:[{job:'next-job',status:'ready'}]};
    return original(action,payload);
  };
  retry.elements.get('prefetch-enabled').checked=true;
  retry.elements.get('automatic-enabled').checked=false;
  await retry.elements.get('play').onclick();
  await waitFor(()=>retry.elements.get('next-video').disabled===false);
  assert.equal(attempts,failureCount+1,'ordinary lookahead retries without toggling prefetch or enabling automatic playback');
  const searches=retry.calls.filter(call=>call.action==='discover');
  assert.equal(searches[1].payload.exclude.includes('transient'),false,'first failure retains the candidate');
  if(failureCount===2)assert.ok(searches[2].payload.exclude.includes('transient'),'second failure excludes before replacement discovery');
  assert.equal(retry.elements.get('automatic-enabled').checked,false);
  assert.equal(retry.calls.filter(call=>call.action==='load').length,1,'retry never replaces current playback');
  retry.handlers['runtime-inactive']();
}
console.log('watch-together scene: ordinary lookahead retries transient submission and polling failures');
for (const terminal of [{status:'ready'},{status:'awaiting_confirmation',confirmation_required:true,confirmation_video:{title:'Old',duration:350}},{status:'error',error:'Old failure'}]) {
const takeover=await fixture(false,false,{total_tokens:1});
let staleDecision;
const originalRequest=takeover.game.media.request;
let finishForeground;
takeover.game.media.request=async(action,payload)=>{
  if(action==='prepare'){if(payload.confirmation_job)staleDecision=payload;return {id:'foreground'};}
  if(action==='preparation')return new Promise(resolve=>{finishForeground=resolve;});
  const result=await originalRequest(action,payload);
  if(action==='history')result.analyses.push({job:'foreground',version:'v',status:'ready'});
  return result;
};
const preparingForeground=takeover.elements.get('prepare').onsubmit({preventDefault(){}});
await new Promise(resolve=>setTimeout(resolve,0));
await takeover.elements.get('history').children[0].onclick();
await takeover.elements.get('play').onclick();
const loadsBeforeReady=takeover.calls.filter(c=>c.action==='load').length;
finishForeground(terminal);
await preparingForeground;
assert.equal(takeover.calls.filter(c=>c.action==='load').length,loadsBeforeReady,'foreground result cannot replace newer history selection');
assert.match(takeover.elements.get('status').textContent,/playing/);
takeover.handlers['runtime-inactive']();
assert.equal(takeover.prompts.length,0,'stale job cannot display confirmation');
if(terminal.confirmation_required)assert.equal(staleDecision.accepted,false,'release stale confirmation without paid work');
}
console.log('watch-together scene: stale completion, confirmation and failure preserve newer playback');
for (const failOld of [false,true]) {
  const racing=await fixture(false,false,{total_tokens:1});
  const baseRequest=racing.game.media.request;
  const pendingLoads=[];
  racing.game.media.request=(action,payload)=>action==='load' ? new Promise((resolve,reject)=>pendingLoads.push({resolve,reject})) : baseRequest(action,payload);
  const button=racing.elements.get('history').children[0];
  const older=button.onclick();await new Promise(resolve=>setTimeout(resolve,0));
  const newer=button.onclick();await new Promise(resolve=>setTimeout(resolve,0));
  pendingLoads[1].resolve({status:'ready',id:'new',version:'v',title:'New selection',events:[]});await newer;
  if(failOld)pendingLoads[0].reject(Error('old load failed'));
  else pendingLoads[0].resolve({status:'ready',id:'old',version:'v',title:'Old selection',events:[]});
  await older;
  assert.equal(racing.elements.get('title').textContent,'New selection');
  assert.match(racing.elements.get('status').textContent,/ready/);
}
console.log('watch-together scene: superseded load success and failure preserve newest selection');
const shutdown=await fixture(false,false,{total_tokens:1});
await shutdown.elements.get('play').onclick();
let finishShutdown, endCalls=0;
shutdown.game.runtime.end=()=>{
  endCalls++;
  if(endCalls>1)throw Error('busy');
  shutdown.game.runtime.state='ending';
  return new Promise(resolve=>{finishShutdown=()=>{shutdown.game.runtime.state='ended';resolve();};});
};
const historyButton=shutdown.elements.get('history').children[0];
const firstSelection=historyButton.onclick();await new Promise(resolve=>setTimeout(resolve,0));
const secondSelection=historyButton.onclick();await new Promise(resolve=>setTimeout(resolve,0));
assert.equal(endCalls,1,'overlapping selections share runtime shutdown');
finishShutdown();await Promise.all([firstSelection,secondSelection]);
assert.match(shutdown.elements.get('status').textContent,/ready/);
assert.equal(shutdown.elements.get('play').disabled,false);
console.log('watch-together scene: overlapping selections serialize active shutdown');
for(const fail of [false,true]) {
  let resolveDiscovery,rejectDiscovery;
  const discovering=await fixture(false,false,{total_tokens:1},()=>new Promise((resolve,reject)=>{resolveDiscovery=resolve;rejectDiscovery=reject;}));
  const pending=discovering.elements.get('discover').onsubmit({preventDefault(){}});
  await discovering.elements.get('history').children[0].onclick();
  await discovering.elements.get('play').onclick();
  if(fail)rejectDiscovery(Error('stale discovery'));
  else resolveDiscovery({video:{url:'old',title:'Old result',duration:60,danmaku_per_minute:200}});
  await pending;
  assert.equal(discovering.calls.filter(c=>c.action==='prepare').length,0);
  assert.match(discovering.elements.get('status').textContent,/playing/);
  discovering.handlers['runtime-inactive']();
}
const exiting=await fixture(false,false,{total_tokens:1});
await exiting.elements.get('play').onclick();
let disposed=false;
exiting.game.runtime.end=async()=>{throw Error('shutdown failed');};
exiting.game.dispose=()=>{disposed=true;};
await window.nekoBeforeWindowClose();
assert.equal(disposed,false,'failed cleanup preserves the SDK page-exit beacon');
assert.equal(exiting.elements.get('exit').disabled,true);
assert.equal(exiting.elements.get('status').textContent,'shutdown failed');
const rejectedExit=await fixture(false,false,{total_tokens:1});
await rejectedExit.elements.get('play').onclick();
let rejectedDisposed=false;
rejectedExit.game.runtime.end=async()=>{
  rejectedExit.game.runtime.state='degraded';
  return {ok:false,data:{ok:false}};
};
rejectedExit.game.dispose=()=>{rejectedDisposed=true;};
await window.nekoBeforeWindowClose();
assert.equal(rejectedDisposed,false,'a rejected end response also preserves the SDK page-exit beacon');
const cleanExit=await fixture(false,false,{total_tokens:1});
await cleanExit.elements.get('play').onclick();
let cleanDisposed=false;
cleanExit.game.runtime.end=async()=>{cleanExit.game.runtime.state='ended';};
cleanExit.game.dispose=()=>{cleanDisposed=true;};
await window.nekoBeforeWindowClose();
assert.equal(cleanDisposed,true,'successful cleanup disposes the scene before closing');
assert.ok(cleanExit.calls.some(call=>call.action==='watch' && call.payload.event?.type==='exit'));
assert.deepEqual(cleanExit.calls.filter(call=>call.action==='watch' && call.payload.action==='start').map(call=>call.payload.automatic),[false],
  'a Play-button viewing session is labelled manual for usage counts');
const slowExit=await fixture(false,false,{total_tokens:1});
await slowExit.elements.get('play').onclick();
let finishExit,slowDisposed=false;
slowExit.game.runtime.end=()=>new Promise(resolve=>{
  finishExit=()=>{slowExit.game.runtime.state='ended';resolve();};
});
slowExit.game.dispose=()=>{slowDisposed=true;};
const exitTimeout=globalThis.setTimeout;
let exitDeadline;
globalThis.setTimeout=(callback,delay,...args)=>{
  if(delay===1500){exitDeadline=()=>callback(...args);return 0;}
  return exitTimeout(callback,delay,...args);
};
try {
  const closing=window.nekoBeforeWindowClose();
  await waitFor(()=>finishExit);
  assert.equal(typeof exitDeadline,'function');
  exitDeadline();
  await closing;
  assert.equal(slowDisposed,false,'a stalled route end cannot block closing or suppress the page-exit beacon');
  finishExit();
  await waitFor(()=>slowDisposed);
} finally {globalThis.setTimeout=exitTimeout;}
console.log('watch-together scene: exit cleans up, preserves failed teardown for page exit and bounds stalled cleanup');
let finishCandidate, discoveries=0;
const exclusions=await fixture(false,false,{total_tokens:1},()=>{
  discoveries++;
  return discoveries===1 ? {video:{bvid:'candidate',url:'candidate',title:'Candidate'}} : {video:null};
});
const originalRequest=exclusions.game.media.request;
exclusions.game.media.request=(action,payload)=>{
  if(action==='prepare')return Promise.resolve({id:'candidate-job'});
  if(action==='preparation')return new Promise(resolve=>{finishCandidate=resolve;});
  if(action==='history')return Promise.resolve({analyses:[{job:'candidate-job',version:'v',status:'ready'}]});
  return originalRequest(action,payload);
};
const enabled=exclusions.elements.get('prefetch-enabled');enabled.checked=true;
await exclusions.elements.get('play').onclick();
await new Promise(resolve=>setTimeout(resolve,0));
enabled.checked=false;enabled.onchange();enabled.checked=true;enabled.onchange();
finishCandidate({status:'ready'});
await new Promise(resolve=>setTimeout(resolve,0));
const discoveryCalls=exclusions.calls.filter(call=>call.action==='discover');
assert.equal(discoveryCalls.length,2);
assert.ok(discoveryCalls[1].payload.exclude.includes('candidate'),'invalidated candidate must be excluded from next search');
exclusions.handlers['runtime-inactive']();
const switching=await fixture(false,false,{total_tokens:1});
let rejectMount, finishSelection;
switching.game.media.mount=()=>new Promise((resolve,reject)=>{rejectMount=reject;});
const pendingPlay=switching.elements.get('play').onclick();
await new Promise(resolve=>setTimeout(resolve,0));
const selectionRequest=switching.game.media.request;
switching.game.media.request=(action,payload)=>action==='load'
  ? new Promise(resolve=>{finishSelection=resolve;}) : selectionRequest(action,payload);
const pendingSelection=switching.elements.get('history').children[0].onclick();
await new Promise(resolve=>setTimeout(resolve,0));
rejectMount(Error('cancelled'));
await pendingPlay;
assert.equal(switching.elements.get('play').disabled,true,'old Play must not enable pending selection');
finishSelection({status:'ready',id:'new',version:'v',title:'New',events:[]});
await pendingSelection;
assert.equal(switching.elements.get('play').disabled,false);
const lateMount=await fixture(false,false,{total_tokens:1});
let finishMount, oldDisposed=0, oldPlayed=0, newPlayed=0;
lateMount.game.media.mount=()=>new Promise(resolve=>{finishMount=resolve;});
const oldPlay=lateMount.elements.get('play').onclick();
await new Promise(resolve=>setTimeout(resolve,0));
await lateMount.elements.get('history').children[0].onclick();
finishMount({dispose(){oldDisposed++;},async play(){oldPlayed++;}});
await oldPlay;
assert.equal(oldDisposed,1);
assert.equal(oldPlayed,0,'superseded mount must never start playing');
lateMount.game.media.mount=async()=>({dispose(){},async play(){newPlayed++;}});
await lateMount.elements.get('play').onclick();
assert.equal(newPlayed,1,'new selection must mount a fresh controller');
lateMount.handlers['runtime-inactive']();
const paged=await fixture(false);
const pageRequest=paged.game.media.request;
paged.game.media.request=async(action,payload)=>action==='watches'
  ? {watches:[{job:payload.offset?'Older':'Recent',progress:1}],next_offset:payload.offset?null:50}
  : pageRequest(action,payload);
await paged.elements.get('watches-previous').onclick();
assert.equal(paged.elements.get('watches-next').disabled,false);
await paged.elements.get('watches-next').onclick();
assert.match(paged.elements.get('watches').textContent,/Older/);
assert.equal(paged.elements.get('watches-previous').disabled,false);
assert.equal(paged.elements.get('watches-next').disabled,true);
await paged.elements.get('watches-previous').onclick();
assert.match(paged.elements.get('watches').textContent,/Recent/);
const pagingDuringPlayback=await fixture(false,false,{total_tokens:1});
await pagingDuringPlayback.elements.get('play').onclick();
const playbackRequest=pagingDuringPlayback.game.media.request;
let finishPage, pageRequests=0;
pagingDuringPlayback.game.media.request=(action,payload)=>{
  if(action==='watches') {
    pageRequests++;
    return new Promise(resolve=>{finishPage=resolve;});
  }
  return playbackRequest(action,payload);
};
const navigating=pagingDuringPlayback.elements.get('watches-previous').onclick();
pagingDuringPlayback.record({type:'ended',position:125});
await new Promise(resolve=>setTimeout(resolve,0));
assert.equal(pageRequests,1,'background refresh must not supersede pending navigation');
finishPage({watches:[{job:'Requested page'}],next_offset:null});
await navigating;
assert.match(pagingDuringPlayback.elements.get('watches').textContent,/Requested page/);
assert.equal(pageRequests,2,'final progress refresh must run after navigation');
finishPage({watches:[{job:'Requested page',progress:125}],next_offset:null});
await new Promise(resolve=>setTimeout(resolve,0));
assert.match(pagingDuringPlayback.elements.get('watches').textContent,/2:05/);
pagingDuringPlayback.handlers['runtime-inactive']();
const analysisPaging=await fixture(false);
const analysisRequest=analysisPaging.game.media.request;
analysisPaging.game.media.request=async(action,payload)=>action==='history'
  ? {analyses:[{job:'older',version:'v',title:payload.offset?'Older analysis':'Recent analysis',status:'ready'}],next_offset:payload.offset?null:50}
  : analysisRequest(action,payload);
await analysisPaging.elements.get('history-previous').onclick();
await analysisPaging.elements.get('history-next').onclick();
assert.match(analysisPaging.elements.get('history').children[0].textContent,/Older analysis/);
assert.equal(analysisPaging.elements.get('history-next').disabled,true);
await analysisPaging.elements.get('history-previous').onclick();
assert.match(analysisPaging.elements.get('history').children[0].textContent,/Recent analysis/);
const longTitle=await fixture(false,false,{total_tokens:1});
const longRequest=longTitle.game.media.request;
longTitle.game.media.request=async(action,payload)=>{
  const result=await longRequest(action,payload);
  if(action==='load')result.title='猫'.repeat(300);
  return result;
};
await longTitle.elements.get('history').children[0].onclick();
await longTitle.elements.get('discover').onsubmit({preventDefault(){}});
assert.equal(longTitle.calls.filter(c=>c.action==='discover').at(-1).payload.topic.length,200);
const failedSelection=await fixture(false,false,{total_tokens:1});
failedSelection.game.media.mount=async()=>({play:async()=>{},dispose(){failedSelection.elements.get('video').src='';}});
await failedSelection.elements.get('play').onclick();
failedSelection.game.media.request=async(action)=>{if(action==='load')throw Error('load failed');return {watches:[]};};
await failedSelection.elements.get('history').children[0].onclick();
assert.equal(failedSelection.elements.get('video').src,'/video','failed load restores previous source for gesture unlock');
assert.equal(failedSelection.elements.get('play').disabled,false);
failedSelection.handlers['runtime-inactive']();
const incomplete=await fixture(false);
const incompleteRequest=incomplete.game.media.request;
// Route a successful preparation to an incomplete returned timeline.
incomplete.game.media.request=async(action,payload)=>{
 if(action==='load')return {status:'incomplete',id:'broken',events:[]};
 if(action==='prepare')return {id:'broken'};
 if(action==='preparation')return {status:'ready'};
 if(action==='history')return {analyses:[{job:'broken',version:'v',status:'ready'}]};
 return incompleteRequest(action,payload);
};
await incomplete.elements.get('prepare').onsubmit({preventDefault(){}});
assert.equal(incomplete.elements.get('play').disabled,true);
assert.equal(incomplete.calls.filter(c=>c.action==='watch').length,0);
const slowProgress=await fixture(false,false,{total_tokens:1});
await slowProgress.elements.get('play').onclick();
const slowRequest=slowProgress.game.media.request;
const positions=[];let releaseWrite;
slowProgress.game.media.request=async(action,payload)=>{
 if(action==='watch'){positions.push(payload.position);if(positions.length===1)await new Promise(resolve=>{releaseWrite=resolve;});return {};}
 return slowRequest(action,payload);
};
slowProgress.record({type:'progress',position:1});
await new Promise(resolve=>setTimeout(resolve,0));
for(let position=2;position<=12;position++)slowProgress.record({type:'progress',position});
slowProgress.record({type:'seek',position:200});
slowProgress.record({type:'progress',position:250});
releaseWrite();
await new Promise(resolve=>setTimeout(resolve,0));
assert.deepEqual(positions,[1,12,200,250],'only consecutive progress writes coalesce, preserving seek order');
slowProgress.handlers['runtime-inactive']();
const lateStart=await fixture(false,false,{total_tokens:1});
const lateStartRequest=lateStart.game.media.request;
let resolveStart, routeEnded=false;
const exitWrites=[];
lateStart.game.runtime.end=async()=>{routeEnded=true;};
lateStart.game.media.request=async(action,payload)=>{
  if(action==='watch' && payload.action==='start')return new Promise(resolve=>{resolveStart=resolve;});
  if(action==='watch') {
    assert.equal(routeEnded,false,'exit must be persisted before closing the route');
    exitWrites.push(payload);
  }
  return lateStartRequest(action,payload);
};
const startingPlay=lateStart.elements.get('play').onclick();
await new Promise(resolve=>setTimeout(resolve,0));
const switchingDuringStart=lateStart.elements.get('history').children[0].onclick();
await new Promise(resolve=>setTimeout(resolve,0));
assert.equal(routeEnded,false);
resolveStart({id:'late-watch'});
await Promise.all([startingPlay,switchingDuringStart]);
assert.equal(routeEnded,true);
assert.equal(exitWrites.length,1);
assert.equal(exitWrites[0].id,'late-watch');
assert.equal(exitWrites[0].event.type,'exit');
const inactiveStart=await fixture(false,false,{total_tokens:1});
const inactiveRequest=inactiveStart.game.media.request;
let finishInactiveStart, inactiveMounts=0;
const inactiveWrites=[];
inactiveStart.game.media.mount=async()=>{inactiveMounts++;throw Error('must not mount');};
inactiveStart.game.media.request=async(action,payload)=>{
  if(action==='watch') {
    if(payload.action==='start')return new Promise(resolve=>{finishInactiveStart=resolve;});
    inactiveWrites.push(payload);
    throw Error('inactive route');
  }
  return inactiveRequest(action,payload);
};
const inactivePlay=inactiveStart.elements.get('play').onclick();
await new Promise(resolve=>setTimeout(resolve,0));
inactiveStart.game.runtime.state='inactive';
inactiveStart.handlers['runtime-inactive']();
finishInactiveStart({id:'interrupted-attempt'});
await inactivePlay;
assert.equal(inactiveMounts,0);
assert.equal(inactiveWrites.length,0,'inactive routes cannot accept fabricated cleanup events');
assert.equal(inactiveStart.elements.get('video').controls,false);
const retryPlayback=await fixture(false,false,{total_tokens:1});
let failPlayback=true;
retryPlayback.game.media.mount=async()=>({
  async play(){if(failPlayback)throw Error('lock unavailable');},
  dispose(){retryPlayback.elements.get('video').src='';}
});
await retryPlayback.elements.get('play').onclick();
assert.equal(retryPlayback.elements.get('video').src,'/video','retry unlock needs the source before async startup');
assert.equal(retryPlayback.elements.get('play').disabled,false);
failPlayback=false;
await retryPlayback.elements.get('play').onclick();
assert.match(retryPlayback.elements.get('status').textContent,/playing/);
retryPlayback.handlers['runtime-inactive']();
assert.equal(retryPlayback.elements.get('video').src,'/video','runtime loss restores the source for trusted retry');
const nextSelection=await fixture(false,false,{total_tokens:1},()=>({video:{bvid:'next',url:'next',title:'Next'}}));
const nextRequest=nextSelection.game.media.request;
nextSelection.game.media.request=async(action,payload)=>{
  if(action==='prepare')return {id:'next-job'};
  if(action==='preparation')return {status:'ready'};
  if(action==='history')return {analyses:[{job:'next-job',version:'v',status:'ready'}]};
  return nextRequest(action,payload);
};
nextSelection.elements.get('prefetch-enabled').checked=true;
await nextSelection.elements.get('play').onclick();
await new Promise(resolve=>setTimeout(resolve,0));
assert.equal(nextSelection.elements.get('next-video').disabled,false);
const startsBeforeNext=nextSelection.calls.filter(call=>call.action==='watch' && call.payload.action==='start').length;
await nextSelection.elements.get('next-video').onclick();
assert.equal(nextSelection.calls.filter(call=>call.action==='watch' && call.payload.action==='start').length,startsBeforeNext,
  'selecting the next video must wait for a fresh Play gesture');
assert.equal(nextSelection.elements.get('play').hidden,false);
assert.equal(nextSelection.elements.get('play').disabled,false);
assert.equal(nextSelection.elements.get('video').src,'/video');
console.log('watch-together scene: all regressions passed, including next-video gesture boundary');

const continuous=await fixture(false,false,{total_tokens:1},()=>({video:{bvid:'next',url:'next',title:'Next'}}));
const continuousRequest=continuous.game.media.request;
let routeStarts=0,routeEnds=0,plays=0;
continuous.game.runtime.start=async()=>{routeStarts++;continuous.game.runtime.state='running';return {ok:true};};
continuous.game.runtime.end=async()=>{routeEnds++;continuous.game.runtime.state='ended';};
continuous.game.media.mount=async options=>{
  continuous.emit=options.onEvent;
  return {play:async()=>{plays++;continuous.elements.get('video').ended=false;},dispose(){}};
};
continuous.game.media.request=async(action,payload)=>{
  if(action==='prepare')return {id:'next-job'};
  if(action==='preparation')return {status:'ready'};
  if(action==='history')return {analyses:[{job:'next-job',version:'v',status:'ready'}]};
  return continuousRequest(action,payload);
};
continuous.elements.get('automatic-enabled').checked=true;
continuous.elements.get('automatic-enabled').onchange();
await waitFor(()=>plays===1 && !continuous.elements.get('next-video').disabled);
assert.equal(plays,1);
continuous.elements.get('video').ended=true;continuous.emit({type:'ended'});
await waitFor(()=>plays===2,()=>JSON.stringify({plays,routeStarts,routeEnds,status:continuous.elements.get('status').textContent,next:continuous.elements.get('next-status').textContent}));
assert.equal(plays,2,'ended automatically loads and plays the prepared next item');
assert.equal(routeStarts,1);assert.equal(routeEnds,0,'speech takeover stays active across videos');
assert.deepEqual(continuous.calls.filter(call=>call.action==='watch' && call.payload.action==='start').map(call=>call.payload.automatic),[true,true],
  'each automatic viewing session is labelled automatic for usage counts');
await continuous.elements.get('watch-stop').onclick();
assert.equal(routeEnds,1);assert.equal(continuous.elements.get('automatic-enabled').checked,false);

const delayedAutomatic=await fixture(false,false,{total_tokens:1});
let releaseRoute,endedRoute=0;
delayedAutomatic.game.runtime.start=()=>new Promise(resolve=>{releaseRoute=()=>{delayedAutomatic.game.runtime.state='running';resolve({ok:true});};});
delayedAutomatic.game.runtime.end=async()=>{endedRoute++;delayedAutomatic.game.runtime.state='ended';};
delayedAutomatic.elements.get('automatic-enabled').checked=true;
delayedAutomatic.elements.get('automatic-enabled').onchange();
await waitFor(()=>typeof releaseRoute==='function');
const stopped=delayedAutomatic.elements.get('watch-stop').onclick();releaseRoute();await stopped;
assert.equal(endedRoute,1,'late runtime start is released after stop');
assert.equal(delayedAutomatic.calls.some(c=>c.action==='watch'),false,'late start cannot begin playback');
console.log('watch-together: automatic continuation keeps takeover, stop releases late startup');

let discovered=0,preparedJob='';const automaticLoadedJobs=[];
const emptyAutomatic=await fixture(false,false,null,()=>{const id=`candidate-${++discovered}`;return {video:{bvid:id,url:id,title:id}};});
const emptyRequest=emptyAutomatic.game.media.request;
let autoLoads=0,autoPlays=0;
emptyAutomatic.game.media.mount=async options=>{emptyAutomatic.emit=options.onEvent;return {play:async()=>{autoPlays++;emptyAutomatic.elements.get('video').ended=false;},dispose(){}};};
emptyAutomatic.game.media.request=async(action,payload)=>{
  if(action==='prepare'){preparedJob=payload.url;return {id:preparedJob};}
  if(action==='preparation')return {status:'ready'};
  if(action==='history')return {analyses:[{job:preparedJob,version:'v',status:'ready'}]};
  if(action==='load'){autoLoads++;automaticLoadedJobs.push(payload.job);}
  return emptyRequest(action,payload);
};
emptyAutomatic.elements.get('automatic-enabled').checked=true;emptyAutomatic.elements.get('automatic-enabled').onchange();
await waitFor(()=>autoPlays===1 && !emptyAutomatic.elements.get('next-video').disabled);
assert.equal(autoLoads,1);assert.equal(autoPlays,1,'automatic mode discovers and plays without an existing selection');
emptyAutomatic.elements.get('video').ended=true;emptyAutomatic.emit({type:'ended'});
await waitFor(()=>autoLoads===2 && autoPlays===2);
assert.equal(autoLoads,2,'first completion must load another item instead of replaying the first');
assert.deepEqual(automaticLoadedJobs,['candidate-1','candidate-2']);
await emptyAutomatic.elements.get('watch-stop').onclick();

// A slow start may lose its turn to browser viewing before the library replies.
// Keep the selection for a fresh Play, but only retry genuine playback failures.
for (const mode of ['manual','automatic','cleanup-timeout','cleanup-twice','cleanup-refused','ordinary-error']) {
  const {game,elements}=await fixture(false,false,{total_tokens:1});
  const toggle=elements.get('automatic-enabled'), button=elements.get('play');
  const request=game.media.request, starts=[];
  let reply, mounts=0, plays=0, discoveries=0, releases=0;
  const failures=mode==='cleanup-timeout'?1:mode.startsWith('cleanup-')?2:0;
  const start=game.runtime.start.bind(game.runtime);
  game.runtime.start=async payload=>{
    // The SDK retains the established route after a rejected end.
    if(game.runtime.state==='degraded')throw Error('previous route still active');
    return start(payload);
  };
  game.runtime.end=async()=>{
    if(++releases<=failures) {
      game.runtime.state='degraded';
      if(mode==='cleanup-refused' && releases===2)return {ok:false,data:{reason:'stop refused'}};
      throw Error('stop timed out');
    }
    game.runtime.state='ended';
  };
  game.media.request=async(action,payload)=>{
    if(action==='discover')discoveries++;
    if(action==='watch' && payload.action==='start') {
      starts.push(payload);
      if(starts.length===1) {
        if(mode==='ordinary-error')throw Error('temporary start failure');
        return new Promise(resolve=>{reply=resolve;});
      }
    }
    return request(action,payload);
  };
  game.media.mount=async()=>{mounts++;return {async play(){plays++;},dispose(){}};};
  const timer=globalThis.setTimeout;
  try {
    if(mode==='ordinary-error')globalThis.setTimeout=(fn,ms,...args)=>timer(fn,Math.min(ms,10),...args);
    if(mode==='manual')void button.onclick();
    else {toggle.checked=true;toggle.onchange();}
    if(mode==='ordinary-error') {
      await waitFor(()=>discoveries>0);
      assert.equal(toggle.checked,true,'ordinary failures still advance to another candidate');
      continue;
    }
    await waitFor(()=>!!reply);
    reply({status:'superseded'});
    await waitFor(()=>releases===1 && !toggle.disabled);
    assert.equal(button.disabled,false,mode);
    assert.deepEqual([mounts,plays,discoveries,toggle.checked],[0,0,0,false],mode);
    assert.equal(starts[0].report_superseded,true);
    assert.equal(releases,1,'release playback before the next explicit Play');
    assert.equal(!!button.hidden,false);
    assert.equal(elements.get('status').textContent,failures?'stop timed out':'watchTogether.ready');
    if(failures===2) {
      await button.onclick();
      assert.equal(elements.get('status').textContent,mode==='cleanup-refused'?'stop refused':'stop timed out');
      assert.deepEqual([starts.length,mounts,plays,discoveries],[1,0,0,0]);
      assert.equal(button.disabled,false,'a failed retry must leave Play usable');
    }
    // Another explicit Play can still receive an ordinary {id} from an older host.
    await button.onclick();
    assert.deepEqual(starts.map(s=>[s.job,s.automatic]),[['selected',mode!=='manual'],['selected',false]]);
    assert.equal(releases,failures+1,'only a manual retry should repair failed cleanup');
    assert.deepEqual([mounts,plays],[1,1]);
  } finally {
    globalThis.setTimeout=timer;
    await elements.get('watch-stop').onclick();
  }
}

// A failed current item is skipped, even if it failed before starting prefetch.
const realTimeout=globalThis.setTimeout;
globalThis.setTimeout=(fn,delay,...args)=>realTimeout(fn,Math.min(delay,10),...args);
const recovery=await fixture(false,false,{total_tokens:1},()=>({video:{bvid:'replacement',url:'replacement',title:'Replacement'}}));
const recoveryRequest=recovery.game.media.request;
let attempts=0,replacementLoads=0;const replacementLoadedJobs=[];
recovery.game.media.mount=async()=>({play:async()=>{attempts++;if(attempts===1)throw Error('unplayable current item');},dispose(){}});
recovery.game.media.request=async(action,payload)=>{
  if(action==='prepare')return {id:'replacement-job'};
  if(action==='preparation')return {status:'ready'};
  if(action==='history')return {analyses:[{job:'replacement-job',version:'v',status:'ready'}]};
  if(action==='load'){replacementLoads++;replacementLoadedJobs.push(payload.job);}
  return recoveryRequest(action,payload);
};
try {
  recovery.elements.get('automatic-enabled').checked=true;recovery.elements.get('automatic-enabled').onchange();
  for(let i=0;i<100 && attempts<2;i++)await new Promise(resolve=>realTimeout(resolve,10));
  assert.equal(attempts,2,'a failed Play must eventually play a newly discovered replacement');
  assert.equal(replacementLoads,1,'failure skips the broken selection rather than looping it');
  assert.deepEqual(replacementLoadedJobs,['replacement-job']);
  assert.ok(recovery.calls.some(call=>call.action==='discover'),'retry starts discovery when no next item was prefetched');
} finally {
  await recovery.elements.get('watch-stop').onclick();globalThis.setTimeout=realTimeout;
}

// Held plugin responses: gap lines while playing, then an intermission before the next video.
const realInterval=globalThis.setInterval,realTimer=globalThis.setTimeout,liveTicks=[];
const pause=ms=>new Promise(resolve=>realTimer(resolve,ms));
globalThis.setInterval=(fn,delay,...args)=>delay===2500?(liveTicks.push(fn),{liveTick:true}):realInterval(fn,delay,...args);
try {
  const spoken=[],liveRequests=[],skipOnce=new Set(['skipped line']),skipAlways=new Set(),attempts={};let livePlays=0,releaseSummary=null,interjectReply=null,intermissionReplies=[];
  const liveScene=await fixture(false,false,{total_tokens:1},()=>({video:{bvid:'next',url:'next',title:'Next'}}));
  const liveBase=liveScene.game.media.request;
  const liveVideo=liveScene.elements.get('video');
  const line=(text,duration)=>({text,audio:`/${text}`,duration});
  const interjections=()=>liveRequests.filter(request=>request.action==='interject').length;
  const intermissions=()=>liveRequests.filter(request=>request.action==='intermission').length;
  liveScene.game.media.mount=async options=>{
    liveScene.emit=options.onEvent;
    return {play:async()=>{livePlays++;liveVideo.ended=false;liveVideo.paused=false;},say:spokenLine=>new Promise(resolve=>{
      // The first attempt at these lines is reported as never started (e.g. paused during the fetch).
      attempts[spokenLine.text]=(attempts[spokenLine.text] || 0)+1;
      if(skipOnce.delete(spokenLine.text) || skipAlways.has(spokenLine.text)){resolve('skipped');return;}
      spoken.push([spokenLine.text,livePlays]);
      if(spokenLine.text==='summary')releaseSummary=()=>resolve('completed');
      else resolve('completed');
    }),dispose(){}};
  };
  liveScene.game.media.request=async(action,payload)=>{
    if(action==='prepare')return {id:'next-job'};
    if(action==='preparation')return {status:'ready'};
    if(action==='history')return {analyses:[{job:'next-job',version:'v',status:'ready'}]};
    if(action==='live') {
      liveRequests.push(payload);
      if(payload.action==='intermission') {
        const reply=intermissionReplies.shift();
        return typeof reply==='function'?reply():reply;
      }
      return typeof interjectReply==='function'?interjectReply():interjectReply;
    }
    return liveBase(action,payload);
  };
  liveScene.elements.get('automatic-enabled').checked=true;liveScene.elements.get('automatic-enabled').onchange();
  await waitFor(()=>livePlays===1 && !liveScene.elements.get('next-video').disabled);
  liveVideo.duration=60;liveVideo.currentTime=10;
  // A line that fits the gap is spoken.
  interjectReply={lines:[line('gap line',2)]};
  liveTicks.at(-1)();
  await waitFor(()=>spoken.length===1);
  assert.deepEqual([liveRequests[0].action,liveRequests[0].position,liveRequests[0].gap],['interject',10,5]);
  // Lines are written ahead of a gap, since the model and TTS take longer than most gaps last.
  liveVideo.currentTime=57;interjectReply={lines:[line('rate line',1)]};liveTicks.at(-1)();
  await waitFor(()=>interjections()===2);
  await pause(20);
  assert.equal(spoken.length,1,'a line written in a short gap waits instead of talking over what comes next');
  // Gaps are real seconds: 9 timeline seconds at 2x is too short, 15 is long enough.
  liveVideo.playbackRate=2;liveVideo.currentTime=51;liveTicks.at(-1)();
  await pause(20);
  assert.equal(spoken.length,1,'a 9-second timeline gap at 2x is too short to speak in');
  liveVideo.currentTime=45;liveTicks.at(-1)();
  await waitFor(()=>spoken.length===2);
  await pause(20);
  assert.equal(interjections(),2,'the held line is spoken in a later gap without a new generation');
  liveVideo.playbackRate=1;liveRequests.splice(1);
  // A line that no longer fits waits for the next gap instead of being lost.
  liveVideo.currentTime=10;
  interjectReply=()=>{liveVideo.currentTime=40;return {lines:[line('held line',30)]};};
  liveTicks.at(-1)();
  await waitFor(()=>interjections()===2);
  await pause(20);
  assert.equal(spoken.length,2,'a line that no longer fits is not spoken over the next reaction');
  liveVideo.currentTime=10;liveTicks.at(-1)();
  await waitFor(()=>spoken.length===3);
  await pause(20);
  assert.equal(spoken[2][0],'held line');
  assert.equal(interjections(),2,'the held line is spoken without generating a new one');
  // A line that say() reports as never started is kept as well.
  interjectReply={lines:[line('skipped line',2)]};
  liveTicks.at(-1)();
  await waitFor(()=>!skipOnce.has('skipped line'));
  await pause(20);
  assert.equal(spoken.length,3);
  liveTicks.at(-1)();
  await waitFor(()=>spoken.length===4);
  await pause(20);
  assert.equal(spoken[3][0],'skipped line');
  assert.equal(interjections(),3,'a skipped line is retried without generating a new one');
  // A slow interjection at the video end: the busy intermission retries once it settles.
  let finishInterject=null;
  interjectReply=()=>new Promise(resolve=>{finishInterject=resolve;});
  liveTicks.at(-1)();
  await waitFor(()=>finishInterject);
  intermissionReplies=[{lines:[],busy:true},{lines:[line('summary',1),line('reply',1)]}];
  globalThis.setTimeout=(fn,delay,...args)=>realTimer(fn,Math.min(delay,10),...args);
  liveVideo.ended=true;liveScene.emit({type:'ended'});
  await waitFor(()=>intermissions()===1);
  await pause(30);
  assert.equal(intermissions(),1,'a busy intermission waits for the running interjection');
  finishInterject({lines:[line('late line',30)]});
  await waitFor(()=>releaseSummary);
  await pause(50);
  assert.equal(livePlays,1,'the next video waits while the intermission is still speaking');
  releaseSummary();
  await waitFor(()=>livePlays===2,()=>JSON.stringify({spoken,livePlays}));
  assert.deepEqual(spoken.map(([text])=>text),['gap line','rate line','held line','skipped line','summary','late line','reply'],
    'the late interjection is held past the video end and spoken after the summary');
  assert.ok(spoken.slice(4).every(([,plays])=>plays===1),'intermission speaks before the next video plays');
  assert.equal(intermissions(),2);
  assert.equal(liveRequests.at(-1).job,'selected','intermission describes the video that just ended');
  // An intermission line that never starts ends the intermission; the unstarted replies wait for
  // a gap in the next video and the summary of the finished video is dropped.
  await waitFor(()=>!liveScene.elements.get('next-video').disabled);
  // The running interjection settles while the intermission is answered busy: it must still retry.
  let finishRacing=null;
  interjectReply=()=>new Promise(resolve=>{finishRacing=resolve;});
  liveVideo.currentTime=10;liveTicks.at(-1)();
  await waitFor(()=>finishRacing);
  const spokenBefore=spoken.length,interjectionsBefore=interjections();
  intermissionReplies=[
    ()=>{finishRacing({lines:[]});return new Promise(resolve=>realTimer(()=>resolve({lines:[],busy:true}),20));},
    {lines:[line('summary 2',1),line('skip reply',1),line('reply 2',1)]},
  ];
  skipOnce.add('skip reply');
  liveVideo.ended=true;liveScene.emit({type:'ended'});
  await waitFor(()=>livePlays===3,()=>JSON.stringify({spoken,livePlays}));
  assert.deepEqual(spoken.slice(spokenBefore).map(([text])=>text),['summary 2'],'the intermission stops at the skipped line');
  liveVideo.currentTime=10;liveTicks.at(-1)();
  await waitFor(()=>spoken.length===spokenBefore+3);
  await pause(20);
  assert.deepEqual(spoken.slice(spokenBefore+1).map(([text])=>text),['skip reply','reply 2']);
  assert.ok(spoken.slice(spokenBefore+1).every(([,plays])=>plays===3),'held replies are spoken in the next video');
  assert.equal(interjections(),interjectionsBefore,'held replies need no new generation');
  // A held line that keeps being skipped still expires 60 seconds after it was generated.
  const realNow=Date.now;let clockOffset=0;
  Date.now=()=>realNow()+clockOffset;
  try {
    skipAlways.add('stale line');
    interjectReply={lines:[line('stale line',2)]};
    const staleBefore=interjections();
    liveTicks.at(-1)();
    await waitFor(()=>attempts['stale line']===1);
    await pause(20);
    clockOffset+=40000;liveTicks.at(-1)();
    await waitFor(()=>attempts['stale line']===2);
    await pause(20);
    assert.equal(interjections(),staleBefore+1,'a held line is retried before generating a new one');
    clockOffset+=30000;interjectReply={lines:[]};liveTicks.at(-1)();
    await waitFor(()=>interjections()===staleBefore+2);
    await pause(20);
    assert.equal(attempts['stale line'],2,'retrying does not extend the 60-second life of a held line');
  } finally {
    Date.now=realNow;
  }
  await liveScene.elements.get('watch-stop').onclick();
} finally {
  globalThis.setInterval=realInterval;globalThis.setTimeout=realTimer;
}
// A live line that returns after its playback was torn down is discarded, not replayed next session.
const staleTicks=[];
globalThis.setInterval=(fn,delay,...args)=>delay===2500?(staleTicks.push(fn),{liveTick:true}):realInterval(fn,delay,...args);
try {
  const stale=await fixture(false,false,{total_tokens:1});
  const staleVideo=stale.elements.get('video'),staleRequests=[],staleSpoken=[];let finishStale=null;
  const staleBase=stale.game.media.request;
  stale.game.media.mount=async()=>({play:async()=>{staleVideo.paused=false;},say:async spokenLine=>{staleSpoken.push(spokenLine.text);return 'completed';},dispose(){}});
  stale.game.media.request=(action,payload)=>{
    if(action!=='live')return staleBase(action,payload);
    staleRequests.push(payload);
    return staleRequests.length===1?new Promise(resolve=>{finishStale=resolve;}):Promise.resolve({lines:[]});
  };
  await stale.elements.get('play').onclick();
  staleVideo.duration=60;staleVideo.currentTime=10;
  staleTicks.at(-1)();
  await waitFor(()=>finishStale);
  stale.handlers['runtime-inactive']();
  await stale.elements.get('play').onclick();
  staleVideo.currentTime=10;staleTicks.at(-1)();
  await waitFor(()=>staleRequests.length===2,()=>'the old in-flight request still blocks the new session');
  await pause(20);
  finishStale({lines:[{text:'old session line',audio:'/old',duration:2}]});
  await pause(20);
  staleTicks.at(-1)();
  await waitFor(()=>staleRequests.length===3);
  await pause(20);
  assert.deepEqual(staleSpoken,[],'a line generated for the torn-down playback is never replayed');
  stale.handlers['runtime-inactive']();
} finally {
  globalThis.setInterval=realInterval;
}
// A paused video is a valid moment: a line held through a short gap is spoken once playback pauses.
const pausedTicks=[];
globalThis.setInterval=(fn,delay,...args)=>delay===2500?(pausedTicks.push(fn),{liveTick:true}):realInterval(fn,delay,...args);
try {
  const paused=await fixture(false,false,{total_tokens:1});
  const pausedVideo=paused.elements.get('video'),pausedRequests=[],pausedSpoken=[];
  const pausedBase=paused.game.media.request;
  paused.game.media.mount=async()=>({play:async()=>{pausedVideo.paused=false;},say:async spokenLine=>{
    pausedSpoken.push(spokenLine.text);
    if(spokenLine.text==='broken line')throw Error('Live speech unavailable');
    return 'completed';
  },dispose(){}});
  const pausedReplies=[
    [{text:'paused line',audio:'/paused',duration:6}],
    [{text:'broken line',audio:'/broken',duration:1},{text:'after broken',audio:'/after',duration:1}],
  ];
  paused.game.media.request=(action,payload)=>{
    if(action!=='live')return pausedBase(action,payload);
    pausedRequests.push(payload);
    return Promise.resolve({lines:pausedReplies[pausedRequests.length-1] || []});
  };
  await paused.elements.get('play').onclick();
  pausedVideo.duration=60;pausedVideo.currentTime=57;
  pausedTicks.at(-1)();
  await waitFor(()=>pausedRequests.length===1);
  await pause(20);
  assert.deepEqual(pausedSpoken,[],'three seconds before the end is too short while playing');
  pausedVideo.paused=true;pausedTicks.at(-1)();
  await waitFor(()=>pausedSpoken.length===1);
  await pause(20);
  assert.equal(pausedRequests.length,1,'the held line is spoken while paused without a new generation');
  pausedTicks.at(-1)();
  await waitFor(()=>pausedRequests.length===2,()=>'a paused video still asks for held plugin responses');
  // A line whose audio fails is dropped; the untried lines after it wait for the next poll.
  await waitFor(()=>pausedSpoken.includes('broken line'));
  await pause(20);
  pausedTicks.at(-1)();
  await waitFor(()=>pausedSpoken.includes('after broken'),()=>'lines after an unplayable one are kept');
  await pause(20);
  assert.deepEqual(pausedSpoken,['paused line','broken line','after broken'],'an unplayable line is not retried');
  assert.equal(pausedRequests.length,2,'kept lines need no new generation');
  paused.handlers['runtime-inactive']();
} finally {
  globalThis.setInterval=realInterval;
}
// Automatic mode, video finished, next one not ready yet: after the intermission, held responses are spoken.
const waitingTicks=[];
globalThis.setInterval=(fn,delay,...args)=>delay===2500?(waitingTicks.push(fn),{liveTick:true}):realInterval(fn,delay,...args);
try {
  const waiting=await fixture(false,false,{total_tokens:1});
  const waitingVideo=waiting.elements.get('video'),waitingRequests=[],waitingSpoken=[];
  let waitingPlays=0,finishIntermission=null;
  const waitingBase=waiting.game.media.request;
  waiting.game.media.mount=async options=>{
    waiting.emit=options.onEvent;
    return {play:async()=>{waitingPlays++;waitingVideo.ended=false;waitingVideo.paused=false;},
      say:async spokenLine=>{waitingSpoken.push(spokenLine.text);return 'completed';},dispose(){}};
  };
  waiting.game.media.request=(action,payload)=>{
    if(action!=='live')return waitingBase(action,payload);
    waitingRequests.push(payload.action);
    if(payload.action==='intermission')return new Promise(resolve=>{
      finishIntermission=()=>resolve({lines:[{text:'summary',audio:'/summary',duration:1}]});
    });
    return Promise.resolve({lines:[{text:'waiting line',audio:'/waiting',duration:1}]});
  };
  waiting.elements.get('automatic-enabled').checked=true;waiting.elements.get('automatic-enabled').onchange();
  await waitFor(()=>waitingPlays===1);
  waitingVideo.duration=60;waitingVideo.currentTime=60;waitingVideo.ended=true;waitingVideo.paused=true;
  waiting.emit({type:'ended'});
  await waitFor(()=>finishIntermission);
  waitingTicks.at(-1)();
  await pause(20);
  assert.deepEqual(waitingRequests,['intermission'],'the finished video speaks its intermission first');
  finishIntermission();
  await waitFor(()=>waitingSpoken.includes('summary'));
  await pause(20);
  waitingTicks.at(-1)();
  await waitFor(()=>waitingSpoken.includes('waiting line'),()=>JSON.stringify({waitingRequests,waitingSpoken,waitingPlays}));
  assert.equal(waitingPlays,1,'responses are spoken while the next video is still being prepared');
  assert.deepEqual(waitingSpoken,['summary','waiting line']);
  await waiting.elements.get('watch-stop').onclick();
} finally {
  globalThis.setInterval=realInterval;
}
console.log('watch-together scene: gap lines and automatic intermission ordering passed');
// Presentation hooks: an in-page confirmation resolves asynchronously, so the scene re-checks
// the selection after it and releases a downloaded job instead of resuming it for a stale page.
function deferredConfirm() {
  const hooks={asked:[],resolve:null,preparation:[],decorated:[],selected:[]};
  hooks.ui={
    confirmLong:info=>{hooks.asked.push(info);return new Promise(resolve=>{hooks.resolve=resolve;});},
    preparation:state=>hooks.preparation.push(state),
    decorateAnalysis:(button,row)=>hooks.decorated.push({text:button.textContent,row}),
    selected:row=>hooks.selected.push(row),
  };
  return hooks;
}
{
  const hooks=deferredConfirm();
  const stale=await fixture(false,true,{total_tokens:1},null,hooks.ui);
  stale.elements.get('url').value='BV1GJ411x7h7';
  const submitted=stale.elements.get('prepare').onsubmit({preventDefault(){}});
  await waitFor(()=>hooks.asked.length===1,()=>JSON.stringify(stale.calls.map(call=>call.action)));
  assert.equal(hooks.asked[0].duration,300.04);
  const switching=stale.elements.get('history').children[0].onclick();
  hooks.resolve(true);
  await submitted;await switching;
  const decision=stale.calls.filter(call=>call.action==='prepare').at(-1).payload;
  assert.equal(decision.confirmation_job,'downloaded');
  assert.equal(decision.accepted,false,'a newer selection releases the paid job');
  assert.equal(stale.prompts.length,0,'window.confirm is not used when the host supplies a dialog');
  assert.deepEqual(hooks.preparation.filter(Boolean).map(state=>state.stage_key || state.status).slice(0,2),['checking','awaiting_confirmation']);
  assert.equal(hooks.preparation.at(-1),null,'the newer selection hides the preparation card');
  assert.ok(hooks.decorated.length>0 && hooks.decorated.every(item=>!item.text.includes('·')),'cards carry the title only');
  assert.equal(hooks.selected[0].title,'Cats');
}
{
  const hooks=deferredConfirm();
  const expiring=await fixture(false,false,{total_tokens:1},null,hooks.ui);
  expiring.elements.get('url').value='BV1GJ411x7h7';
  const submitted=expiring.elements.get('prepare').onsubmit({preventDefault(){}});
  await waitFor(()=>hooks.asked.length===1);
  const switching=expiring.elements.get('history').children[0].onclick();
  hooks.resolve(true);
  await submitted;await switching;
  assert.equal(expiring.calls.filter(call=>call.action==='prepare').length,1,'a stale confirmation starts no download');
  assert.equal(expiring.prompts.length,0);
}
{
  const usage=await fixture(false,false,{input_tokens:24652,output_tokens:918,total_tokens:25570,calls:[{input_tokens:24652,output_tokens:918,total_tokens:25570}]});
  assert.match(usage.elements.get('usage').textContent,/usageInput 24652/);
  assert.match(usage.elements.get('usage').textContent,/usageCalls 1/);
  assert.doesNotMatch(usage.elements.get('usage').textContent,/[{}]/,'usage is no longer a JSON dump');
  assert.equal(usage.elements.get('history').ariaBusy,'false');
}
console.log('watch-together scene: presentation hooks, asynchronous confirmation and readable usage passed');
{
  // Stopping while a manual pick is still searching ends that preparation's card with it.
  const hooks=deferredConfirm();let release;
  const stopping=await fixture(false,false,null,()=>new Promise(resolve=>{release=resolve;}),hooks.ui);
  const searching=stopping.elements.get('discover').onsubmit({preventDefault(){}});
  await waitFor(()=>typeof release==='function');
  await stopping.elements.get('watch-stop').onclick();
  assert.equal(hooks.preparation.at(-1),null,'stopping hides the preparation card at once');
  assert.equal(stopping.elements.get('status').textContent,'watchTogether.choose','no stale searching stage is left behind');
  release({video:null});await searching;
  assert.equal(hooks.preparation.at(-1),null,'the stale search never shows its card again');
}
{
  // Stopping after the job started: the job cannot be cancelled and still lands in the library,
  // so the status says so instead of freezing on its last stage, and clears once the job ends.
  const hooks=deferredConfirm();
  const leaving=await fixture(false,false,null,null,hooks.ui);
  const request=leaving.game.media.request;let finish;
  leaving.game.media.request=async(action,payload)=>{
    if(action==='prepare')return {id:'running'};
    if(action==='preparation')return new Promise(resolve=>{finish=resolve;});
    return request(action,payload);
  };
  leaving.elements.get('url').value='BV1GJ411x7h7';
  const submitted=leaving.elements.get('prepare').onsubmit({preventDefault(){}});
  await waitFor(()=>typeof finish==='function');
  await leaving.elements.get('watch-stop').onclick();
  assert.equal(leaving.elements.get('status').textContent,'watchTogether.preparingInBackground');
  assert.equal(leaving.elements.get('prepare-button').disabled,true,'one preparation runs at a time');
  finish({status:'error',stage_key:'prepareFailed'});await submitted;
  assert.equal(leaving.elements.get('status').textContent,'watchTogether.choose','the notice clears when the job ends');
  assert.equal(leaving.elements.get('prepare-button').disabled,false);
}
{
  // A failed first page is not an empty library: a retry button replaces the skeleton.
  const failed=await fixture(false,false,{total_tokens:1},null,undefined,{history:1});
  const retry=failed.elements.get('history').children[0];
  assert.equal(failed.elements.get('history').children.length,1);
  assert.equal(retry.textContent,'watchTogether.libraryFailed');
  assert.equal(failed.elements.get('history').ariaBusy,'false');
  assert.match(failed.elements.get('status').textContent,/history down/);
  await retry.onclick();
  assert.match(failed.elements.get('history').children[0].textContent,/selected/,'retry renders the library');
  // A failed character lookup no longer discards the library that already loaded.
  const orphan=await fixture(false,false,{total_tokens:1},null,undefined,{character:true});
  assert.equal(orphan.elements.get('history').children.length,1);
  assert.equal(orphan.elements.get('title').textContent,'Cats','the ?job= selection still loads');
}
console.log('watch-together scene: stop hides preparation, failed library offers retry, character failure keeps library');

async function launchFixture({search,confirm=false,discoverResult=null,storedLaunch=null,framed=false,referrer='http://localhost/',failHistory=false,interactDuringHistory=false,slowAvatarMs=0}) {
  const elements = new Map();
  globalThis.document = {
    referrer,
    createElement(){return {};},
    getElementById(id) {
      if (!elements.has(id)) elements.set(id,{value:'',textContent:'',disabled:false,children:[],replaceChildren(){this.children=[];},append(child){this.children.push(child);}});
      return elements.get(id);
    }
  };
  document.getElementById('url');document.getElementById('topic');
  globalThis.location = {search,href:`http://localhost/watch_together${search}`};
  const replaced = [];
  globalThis.history = {replaceState(_state,_title,url){replaced.push(String(url));}};
  const storageMap = new Map();
  if (storedLaunch) {
    storageMap.set(`neko.watchTogether.launch.${storedLaunch.key || storedLaunch.token}`, JSON.stringify(storedLaunch));
  }
  const localStorage = {
    get length(){return storageMap.size;},
    key(i){return Array.from(storageMap.keys())[i] ?? null;},
    getItem(k){return storageMap.has(k) ? storageMap.get(k) : null;},
    setItem(k,v){storageMap.set(k,String(v));},
    removeItem(k){storageMap.delete(k);},
  };
  const prompts = [];
  const win = {
    i18n:{t:(key,params)=>params?[key,...Object.values(params)].join(' '):key},
    confirm:message=>{prompts.push(message);return confirm;},
    localStorage,
  };
  win.self = win;
  win.top = framed ? {} : win;
  globalThis.window = win;
  const calls = [];
  let releaseHistory = null;
  const game = {
    runtime:{state:'idle',configure(){},reset(){this.state='idle';},async end(){},async start(){this.state='running';return {ok:true};}},
    speech:{onState(){}},voice:{onState(){},onTranscript(){}},events:{on(){}},
    avatar:{async mount(){if(slowAvatarMs>0)await new Promise(resolve=>setTimeout(resolve,slowAvatarMs));return {setEmotion(){}}; }},
    media:{async mount(){return {async play(){},dispose(){}};},async request(action,payload) {
      calls.push({action,payload});
      if(action==='character')return slowAvatarMs>0 ? {lanlan_name:'cat',model_type:'vrm',vrm_path:'/m.vrm'} : {lanlan_name:'cat'};
      if(action==='history') {
        if (failHistory) throw Error('history failed');
        if (interactDuringHistory) {
          return new Promise(resolve=>{releaseHistory=()=>resolve({analyses:[],watches:[]});});
        }
        return {analyses:[],watches:[]};
      }
      if(action==='watches')return {watches:[]};
      if(action==='discover')return discoverResult || {video:null};
      if(action==='prepare') {
        if(!payload.confirmed_duration)return {confirmation_required:true,video:{title:'Long',duration:301,url:payload.url}};
        game.disposed=true;return {id:'prepared'};
      }
      throw Error(action);
    }}
  };
  const running = run(game,'cat');
  if (interactDuringHistory) {
    await waitFor(()=>typeof releaseHistory==='function');
    elements.get('url').value = 'BV1USER12345';
    const manualPrepare = elements.get('prepare').onsubmit({preventDefault(){}});
    releaseHistory();
    await running;
    await manualPrepare;
    return {elements,calls,prompts,replaced,storageMap};
  }
  await running;
  return {elements,calls,prompts,replaced,storageMap};
}

{
  // Valid short-lived, session-bound launch token triggers manual preparation, deletes the token, cleans the URL, and still enforces over-5-min confirmation.
  const viaUrl = await launchFixture({
    search:'?lanlan_name=cat&session_id=s1&launch_token=tok-prepare',
    confirm:false,
    storedLaunch:{
      token:'tok-prepare',
      session_id:'s1',
      lanlan_name:'cat',
      mode:'prepare',
      prepare_url:'BV1GJ411x7h7',
      expires_at:Date.now()+60000,
    },
  });
  assert.equal(viaUrl.elements.get('url').value,'BV1GJ411x7h7');
  assert.equal(viaUrl.prompts.length,1,'manual prepare launch must never bypass the over-5-min confirmation');
  assert.equal(viaUrl.calls.filter(c=>c.action==='prepare').length,1);
  assert.match(viaUrl.elements.get('status').textContent,/cancelled/);
  assert.equal(viaUrl.replaced.length,1);
  assert.doesNotMatch(viaUrl.replaced[0],/launch_token=/);
  assert.equal(viaUrl.storageMap.size,0,'launch token is single-use and removed immediately');

  // Valid launch token for topic discovery fills the topic and runs discovery.
  const viaTopic = await launchFixture({
    search:'?lanlan_name=cat&session_id=s2&launch_token=tok-topic',
    storedLaunch:{
      token:'tok-topic',
      session_id:'s2',
      lanlan_name:'cat',
      mode:'discover',
      topic:'猫咪',
      expires_at:Date.now()+60000,
    },
  });
  assert.equal(viaTopic.elements.get('topic').value,'猫咪');
  const discCall = viaTopic.calls.find(c=>c.action==='discover');
  assert.ok(discCall,'verified discover launch token triggers discovery');
  assert.equal(discCall.payload.topic,'猫咪');
  assert.equal(viaTopic.storageMap.size,0);

  // Valid launch token for hot discovery (empty topic) runs discovery.
  const viaHot = await launchFixture({
    search:'?lanlan_name=cat&session_id=s3&launch_token=tok-hot',
    storedLaunch:{
      token:'tok-hot',
      session_id:'s3',
      lanlan_name:'cat',
      mode:'discover',
      topic:'',
      expires_at:Date.now()+60000,
    },
  });
  const hotCall = viaHot.calls.find(c=>c.action==='discover');
  assert.ok(hotCall);
  assert.equal(hotCall.payload.topic,'');

  // Security: raw ?prepare_url= or ?discover=1 without a same-origin launch token MUST NOT trigger prepare or discover.
  for (const rawSearch of ['?lanlan_name=cat&prepare_url=BV1GJ411x7h7', '?lanlan_name=cat&discover=1', '?lanlan_name=cat&session_id=s4&launch_token=forged']) {
    const blocked = await launchFixture({search:rawSearch});
    assert.equal(blocked.calls.filter(c=>c.action==='prepare'||c.action==='discover').length,0,`unverified query ${rawSearch} must not auto-start work`);
  }

  // Security: expired token, mismatched session_id, framed entry document, or cross-origin referrer MUST be rejected.
  const expired = await launchFixture({
    search:'?lanlan_name=cat&session_id=s5&launch_token=tok-exp',
    storedLaunch:{token:'tok-exp',session_id:'s5',lanlan_name:'cat',mode:'prepare',prepare_url:'BV1GJ411x7h7',expires_at:Date.now()-1000},
  });
  assert.equal(expired.calls.filter(c=>c.action==='prepare').length,0,'expired token rejected');

  const wrongSession = await launchFixture({
    search:'?lanlan_name=cat&session_id=s-other&launch_token=tok-sess',
    storedLaunch:{token:'tok-sess',session_id:'s6',lanlan_name:'cat',mode:'prepare',prepare_url:'BV1GJ411x7h7',expires_at:Date.now()+60000},
  });
  assert.equal(wrongSession.calls.filter(c=>c.action==='prepare').length,0,'session-mismatched token rejected');

  const framed = await launchFixture({
    search:'?lanlan_name=cat&session_id=s7&launch_token=tok-frame',
    framed:true,
    storedLaunch:{token:'tok-frame',session_id:'s7',lanlan_name:'cat',mode:'prepare',prepare_url:'BV1GJ411x7h7',expires_at:Date.now()+60000},
  });
  assert.equal(framed.calls.filter(c=>c.action==='prepare').length,0,'framed entry document rejected');

  const crossSite = await launchFixture({
    search:'?lanlan_name=cat&session_id=s8&launch_token=tok-xref',
    referrer:'https://evil.example/landing',
    storedLaunch:{token:'tok-xref',session_id:'s8',lanlan_name:'cat',mode:'discover',topic:'',expires_at:Date.now()+60000},
  });
  assert.equal(crossSite.calls.filter(c=>c.action==='discover').length,0,'cross-origin referrer rejected');

  // Initial history failure does not swallow a verified launch intent.
  const historyDown = await launchFixture({
    search:'?lanlan_name=cat&session_id=s9&launch_token=tok-hfail',
    failHistory:true,
    confirm:false,
    storedLaunch:{token:'tok-hfail',session_id:'s9',lanlan_name:'cat',mode:'prepare',prepare_url:'BV1GJ411x7h7',expires_at:Date.now()+60000},
  });
  assert.equal(historyDown.elements.get('url').value,'BV1GJ411x7h7','launch prepare still fills URL when initial history fails');
  assert.equal(historyDown.calls.filter(c=>c.action==='prepare').length,1,'launch prepare still starts when initial history fails');
  assert.equal(historyDown.storageMap.size,0);

  // User interaction during boot skips the auto-launch, while still clearing the URL and consuming the launch token.
  const userInteracted = await launchFixture({
    search:'?lanlan_name=cat&session_id=s10&launch_token=tok-skip',
    interactDuringHistory:true,
    storedLaunch:{token:'tok-skip',session_id:'s10',lanlan_name:'cat',mode:'discover',topic:'猫咪',expires_at:Date.now()+60000},
  });
  assert.equal(userInteracted.calls.filter(c=>c.action==='discover').length,0,'user action during boot takes precedence over launch intent');
  assert.equal(userInteracted.replaced.length,1,'launch_token is cleaned from URL even on early return');
  assert.doesNotMatch(userInteracted.replaced[0],/launch_token=/);
  assert.equal(userInteracted.storageMap.size,0,'launch token is consumed even on early return');

  // Slow avatar mount extending past the token's remaining TTL does not lose a token that was valid at boot.
  const slowAvatar = await launchFixture({
    search:'?lanlan_name=cat&session_id=s11&launch_token=tok-slow-vrm',
    slowAvatarMs:60,
    storedLaunch:{token:'tok-slow-vrm',session_id:'s11',lanlan_name:'cat',mode:'discover',topic:'慢加载测试',expires_at:Date.now()+20},
  });
  const slowDisc = slowAvatar.calls.find(c=>c.action==='discover');
  assert.ok(slowDisc,'token verified before avatar mount survives slow avatar loading');
  assert.equal(slowDisc.payload.topic,'慢加载测试');
  assert.equal(slowAvatar.storageMap.size,0);
}
console.log('watch-together scene: verified launch tokens and security rejections passed');
