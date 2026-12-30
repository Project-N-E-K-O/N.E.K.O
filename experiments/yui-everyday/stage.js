// Offline rehearsal. Uses local voice cues, the real character rig and two
// isolated app surfaces. No app session, chat history, permissions or saves.
(() => {
  'use strict';
  const $=id=>document.getElementById(id);
  const desk=$('desk'), canvas=$('stage'), ctx=canvas.getContext('2d',{alpha:false});
  const episodeOnly=window.episodeOnly;
  const lang=window.stageLanguage, film=!episodeOnly&&location.hash.startsWith('#film=');
  const meeting=!episodeOnly&&['#first','#film=meet'].includes(location.hash);
  const query=new URLSearchParams(location.search);
  const embed=!film&&location.hash==='#15'&&query.get('embed')==='1'&&parent!==window&&
    ['http:','https:'].includes(location.protocol)&&location.origin!=='null';
  const runId=query.get('runId');
  const finale=embed&&query.get('finale')==='1';
  const daily=!episodeOnly&&location.hash.includes('daily'),alt=film&&location.hash==='#film=15b';
  const route=query.get('scene');
  const shortcuts={hide:1,journey:8,deliver:10,chapter13:13};
  const replies={1:['hi','come','shush'],6:['answer','low','look'],7:['low','look','shush'],
    10:['bring','role','quit'],1505:['a','b'],1601:['yes','no']};
  const follow={1:[2,3,0],6:[7,4,5],7:[4,5,0],10:[11,12,0],1505:[1506,1508],1601:[1602,1603]};
  const keys=['one','two','three'];
  const log=[], clips=new Map(), fired=new Set();
  const unit=x=>Math.max(0,Math.min(1,x));
  const ease=(t,a,b)=>{ const v=unit((t-a)/(b-a));return v*v*(3-2*v) };
  const age=()=>t-start;
  let t=0,stamp=0,scale=1,start=0,ac,gain,fx,silent=embed&&query.get('muted')==='1',paused=false;
  let data,ui,bank,rig,card,speaker,scene={},name='cover',want='',answer='',seq=0;
  let slide=0,fromSlide=0,chat=null,dialogAt=0,choiceAt=0,loading=true,focusNext=true;
  let pointer={x:754,y:657},pressed=false,choice='',routeName='hide',everPlayed=false;
  let panelHost,chatHost,word='',previousId=0,ambience;
  let finishedStory=false,continued=false,pending=0;
  function notifyHost(type,more={}){
    if(embed&&runId)parent.postMessage({type,runId,...more},location.origin);
  }
  function continueChat(){
    if(!embed||!finishedStory||continued||pending||paused||!['invitation','end'].includes(name)||!['one','two'].includes(answer))return;
    if(!runId){handoffFailed();return}
    const trigger=name==='end'?$('returnToChat'):$('carry');
    trigger.disabled=true;$('next').disabled=true;
    set(trigger.id,ui.nativeWait);
    pending=setTimeout(handoffFailed,15000);
    notifyHost('neko:tutorial-curtain',{episode:'rain-v1',choice:answer==='two'?'b':'a'});
  }
  function handoffFailed(){
    clearTimeout(pending);pending=0;
    const end=name==='end';
    const button=end?$('returnToChat'):$('carry');
    button.disabled=false;$('next').disabled=false;set(button.id,ui.carry);
    set(end?'summary':'detail',ui.nativeFail);
    if(end)$('summary').hidden=false;
  }
  if(embed)addEventListener('message',e=>{
    if(!pending||e.origin!==location.origin||e.source!==parent||e.data?.runId!==runId||
        e.data?.type!=='neko:tutorial-curtain-result')return;
    if(e.data.ok!==true)return handoffFailed();
    clearTimeout(pending);pending=0;continued=true;
  });
  const segmenter=new Intl.Segmenter(lang,{granularity:'grapheme'});
  function seatName(value){
    const clean=String(value).replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]+/g,' ').replace(/\s+/g,' ').trim();
    return Array.from(segmenter.segment(clean),s=>s.segment).slice(0,14).join('').trim();
  }
  function resize(){
    const w=innerWidth,h=innerHeight;
    scale=Math.min(w/1600,h/900);
    Object.assign(desk.style,{transform:'scale('+scale+')',left:(w-1600*scale)/2+'px',top:(h-900*scale)/2+'px'});
  }
  resize();
  addEventListener('resize',resize);
  if(film)document.body.classList.add('film');
  function audio(){
    if(film)return;
    if(!ac){
      ac=new AudioContext();
      gain=ac.createGain(); gain.gain.value=silent?0:.94;
      gain.connect(ac.destination); fx=WeekAudio.create(ac,gain);
      ambience=ShelterAudio.create(ac,gain);
      for(const item of Object.values(bank)) {
        const bytes=Uint8Array.from(atob(item.src.split(',')[1]),c=>c.charCodeAt(0));
        item.decode=ac.decodeAudioData(bytes.buffer);
      }
    }
    ac.resume().catch(()=>{});
  }
  function cue(type,id) {
    if(film){log.push([t,type,id]);return}
    if(!ac)return;
    if(type==='music') fx.music(id);
    if(type==='sfx') fx.sfx(id);
    if(type==='lean'&&CloseAudio.names.includes(id)) {
      const source=ac.createBufferSource();
      source.buffer=CloseAudio.buffer(ac,id);source.connect(gain);source.start();
    }
    if(type==='beat')ambience(id);
  }
  function once(key,yes,fn) {
    if(yes&&!fired.has(key)){fired.add(key);fn()}
  }
  function stop(){
    if(speaker?.node)try{speaker.node.stop()}catch(_){}
    speaker=null;
    $('caption').hidden=true;
  }
  const rainTiming=window.rainTiming(lang);
  const glanceLead=.27;
  function say(id){
    const clip=bank[id],current=speaker={id,clip,at:t};
    if(id===1510){
      // Anchor the rest to the actual voice start, independent of subtitles
      // and the silent lead-in to the next pose. The recorder runs at 30 fps.
      const at=t+clip.duration+rainTiming.gap;
      scene.nextOnset=film?Math.round(at*30)/30:at;
    }
    $('caption').textContent=clip.cues[0][1];$('caption').hidden=false;
    if(film){cue('say',id);return}
    clip.decode.then(buffer=>{
      if(speaker!==current)return;
      const node=ac.createBufferSource();node.buffer=buffer;node.connect(gain);
      current.node=node;current.origin=ac.currentTime;node.start();
      if(id===1510)scene.audioClock=current;
      if(id===1511)scene.audioClock=null;
    });
  }
  const set=(el,value)=>{if($(el).textContent!==value)$(el).textContent=value};
  const box=el=>{
    if(!el)return null;
    let r=el.getBoundingClientRect();
    const f=el.ownerDocument.defaultView.frameElement;
    if(f) {
      const b=f.getBoundingClientRect(),s=b.width/f.offsetWidth;
      r=new DOMRect(b.x+r.x*s,b.y+r.y*s,r.width*s,r.height*s);
    }
    return r;
  };
  function center(el) {
    const r=box(el),b=desk.getBoundingClientRect();
    return r?.width>0?{x:(r.x+r.width/2-b.x)/scale,y:(r.y+r.height/2-b.y)/scale}:null;
  }
  function listen(doc,frame){
    const point=e=>{
      const b=desk.getBoundingClientRect(),r=frame?.getBoundingClientRect(),s=r?r.width/frame.offsetWidth:1;
      pointer={x:((r?.x||0)+s*e.clientX-b.x)/scale,y:((r?.y||0)+s*e.clientY-b.y)/scale};
    };
    doc.addEventListener('pointermove',point,true);
    doc.addEventListener('pointerdown',e=>{point(e);pressed=true},true);
    doc.addEventListener('pointerup',e=>{point(e);pressed=false},true);
    doc.addEventListener('pointercancel',()=>{pressed=false},true);
    doc.addEventListener('keydown',e=>{
      if(e.key!=='Escape'||film||loading||['cover','end'].includes(name))return;
      e.preventDefault();e.stopImmediatePropagation();
      if(want==='close'&&!paused)card.do('close');else pause(!paused);
    },true);
  }
  function target() {
    if(want==='answer')return chat?.targets()[(alt&&scene.id===1505)||(film&&(meeting||scene.id===10))?'two':'one'];
    if(want==='type')return chat?.input();
    if(want==='guide')return $('next');
    if(want==='move'||want==='together')return $('move');
    if(!want)return null;
    return card?.targets()[want];
  }
  function state(){
    // Only the camera waits. Actual buttons are available as soon as their
    // controls appear. Let viewers read the selected story before the next click.
    const threshold={guide:2,type:1.45,answer:1.47,
      move:1.25,story:1.61,close:.68}[want]??.78;
    const ready=want&&!paused&&t-choiceAt>=(film?threshold:.05);
    const hit=ready?center(target()):null;
    return {name,age:age(),hit,done:name==='end',want,answer,finishedStory,continued,returning:!!pending,sample:want==='type'?ui.sample:undefined,paused,seq,id:scene.id||0,voice:speaker?.id||0,slide};
  }
  const lock=(frame,on)=>{
    if(!frame)return;
    if(frame.inert!==!on)frame.inert=!on;
    const body=frame.contentDocument.body;
    if(body&&body.inert!==!on)body.inert=!on;
  };
  function focus(){
    if(film||!focusNext||paused||loading)return;
    const options=want==='answer'?Object.values(chat.targets()).filter(Boolean):[target()].filter(Boolean);
    const el=name==='cover'?$('begin'):name==='end'?(embed?$('returnToChat'):$('review')):options[0];
    if(!el||el.disabled||!el.getBoundingClientRect().width)return;
    if(el.ownerDocument!==document&&want!=='type'){
      for(const node of el.ownerDocument.querySelectorAll('button,input,textarea,select,a[href],[contenteditable],[tabindex]')){
        node.tabIndex=options.includes(node)?0:-1;
      }
    }
    el.focus({preventScroll:true});
    focusNext=el.ownerDocument.activeElement!==el;
  }
  function help(key) {
    $('help').hidden=!key;
    if(!key)return;
    const page=key==='more',typing=key==='write',ask=key==='choose'||key==='seatAsk';
    const i=['in','story','start','close'].indexOf(key);
    set('topic',meeting?ui.first:ui.lead);
    set('progress',meeting?(typing?'2 / 2':'1 / 2'):i>=0?(i+1)+' / 4':'');
    set('action',ui[key]);
    set('detail',key==='close'?ui.note:typing?ui.writeNote+' '+ui.seatHint:key==='seatAsk'?ui.seatNote:ui[key+'Note']);
    const next=$('next'),skip=$('skip');
    skip.hidden=typing||ask||page;
    $('carry').hidden=!embed||!page;
    set('carry',ui.carry);
    next.hidden=ask||key==='start';
    set('next',typing?ui.suggest+' · '+ui.sample:ui.guide);
    set('skip',page?ui.skip:ui.skipToEnd);
    next.disabled=!want;
    next.classList.toggle('nk-btn--primary',page||typing);
    next.classList.toggle('nk-btn--ghost',!page&&!typing);
    $('help').classList.toggle('prompt',typing||ask);
    $('help').classList.toggle('invite',page);
  }
  function need(key) {
    want=key;choiceAt=t;focusNext=true;
    if(want==='move'||want==='together'){
      $('move').hidden=false;set('move',ui[want]);
    }
  }
  function clearControls(){
    want='';$('help').hidden=true;$('move').hidden=true;
    for(const {frame} of clips.values())lock(frame,false);
    lock(card?.frame,false);
    lessonHighlight.clear();
  }
  function showAnswer(){
    chat=clips.get(scene.id);
    if(!chat)return;
    choice='ask';need(scene.id===1604?'type':'answer');chat.do('visible',true);
    dialogAt=t;
    if(!daily)help(!meeting?'choose':scene.id===1604?'write':'seatAsk');
  }
  function chosen(key,value){
    if(!paused&&!loading&&key==='input'&&want==='type'){
      word=seatName(value)||ui.sample;
      chat.used=true;choice='reply';dialogAt=t;
      cue('sfx','tap');play(1605);return;
    }
    if(paused||loading||want!=='answer'||!keys.includes(key))return;
    const id=scene.id,newId=follow[id][keys.indexOf(key)];
    if(newId==null)return;
    chat.used=true;
    answer=key;
    choice='reply';dialogAt=t;
    cue('sfx','tap');
    if(newId===0)finish(true);else play(newId);
  }
  function guide(key) {
    if(loading||paused||!card)return;
    if(key==='close'&&slide>.1){cue('sfx','tick');finish();return}
    if(scene.id===1512&&!want&&(key==='enter'||key==='story')){
      // If the learner acts before the spoken tip ends, preserve their progress.
      scene.early=key;
      cue('sfx','tap');help(key==='story'?'start':'story');
    }else if(key===want){
      cue('sfx','tap');
      if(key==='enter'){begin('library');need('story');help('story')}
      if(key==='story'){begin('preview');help('start')}
    }
  }
  function begin(label,id=0,lead=0) {
    stop();fromSlide=slide;
    start=t;name=label;previousId=scene.id||0;seq++;fired.clear();
    scene={id,lead};clearControls();
    $('cover').hidden=label!=='cover';$('finish').hidden=label!=='end';
    $('pause').hidden=$('again').hidden=['cover','end'].includes(label);
    $('routes').hidden=!daily||label==='cover';
    $('choose').hidden=label==='cover';
    if(label==='cover'||label==='end')focusNext=true;
    if(choice!=='reply'&&chat){chat.do('visible',false);chat=null;choice=''}
  }
  function play(id) {
    const lead={1501:.24,1502:.16,1503:.67,1504:.47,1505:.2,1506:.36,1507:.23,1508:.41,
      1509:.23,1510:.42,1512:.38,1601:.37,1602:.28,1603:.20,1604:.23,1605:.43,1606:.34,
      1:.42,2:.1,3:.13,4:.73,5:.42,6:.14,7:.12,
      8:.1,9:.11,10:.29,11:.14,12:.15,13:.29,14:0,15:.16}[id]||0;
    const fromHiding=(scene.id===1||scene.id===6)&&id>=3&&id<=5;
    const reveal=fromHiding?.54:0;
    begin('line-'+id,id,lead+reveal);
    scene.reveal=reveal;
    if(id===1512){
      if(!finale){card.do('center');help('in')}
      cue('beat','teach');
    }
    if(id===1503)cue('beat','stop-rain');
    if(id===1508)cue('beat','thunder');
    if(id===1601)cue('beat','meet');
  }
  function finish(quiet=false) {
    if(!daily&&!meeting)ambience?.('stop-rain');
    if(quiet)cue('sfx','hush');
    $('slate').hidden=true;
    choice='';begin('end');
    set('endTitle',daily?(quiet?ui.quit:ui.dailyTitle):meeting?ui.seatEnd:ui.day+' · '+ui.title);
    $('summary').hidden=!meeting;set('summary',meeting?ui.seatEndNote:'');
    $('talk').hidden=daily||meeting||embed;
    $('follow').hidden=embed&&finishedStory;
    $('returnToChat').hidden=!embed||!finishedStory||continued;
    set('returnToChat',ui.carry);
    set('review',daily?ui.repeat:ui.again);
    set('follow',embed?ui.cancel:daily?ui.lead:meeting?ui.daily:ui.exit);
    $('finish').classList.toggle('quiet',quiet);
    if(daily&&!film)$('finish').style.top=Math.max(55,$('routes').offsetHeight+40)+'px';
    $('finish').style.opacity='0';
  }
  function move() {
    if(paused||loading)return;
    if(want==='move'){cue('sfx','tap');play(8)}
    else if(want==='together'){cue('sfx','tap');play(9)}
  }
  // A reel can visit all four scenes in order. In the playable they are
  // independent, so declining or asking for quiet never advances to a new one.
  function visit(key){
    if(!Object.hasOwn(shortcuts,key))return;
    if(paused)pause(false);
    if(!film&&everPlayed&&[1,10].includes(shortcuts[key])&&[...clips.entries()].some(([id,c])=>c.used&&(key==='hide'?id<10:id===10))){
      jump(true,key);return;
    }
    routeName=key;
    if(film) {
      $('slate').hidden=false;
      set('slateName',key==='journey'?DayThings.label(lang):ui[key]);
      set('slateNumber','0'+(1+Object.keys(shortcuts).indexOf(key)));
    }
    for(const button of $('routes').children)button.setAttribute('aria-current',String(button.dataset.route===key));
    answer='';choice='';everPlayed=true;
    if(key==='journey') {begin('timetable',8);need('move')}
    else play(shortcuts[key]);
  }
  function step(id){
    if(replies[id]||id===1604){showAnswer();return}
    if(id===1510){
      const {nextOnset,audioClock}=scene;
      play(1511);
      scene.lead=nextOnset-t;
      scene.audioClock=audioClock;
      return;
    }
    if(id===1511){
      // End the play here. Only an explicit choice can open the settings
      // walkthrough or return focus to the app's own chat composer.
      finishedStory=true;
      begin('invitation');need('guide');help('more');return;
    }
    if(id===1512){
      if(finale){
        // The application opens its own story library, only after the user
        // requested it. The curtain still owns the invitation to chat.
        finish();
        notifyHost('neko:tutorial-selector',{episode:'rain-v1'});
        return;
      }
      if(scene.early==='story'){begin('preview');help('start')}
      else if(scene.early==='enter'){begin('library');need('story');help('story')}
      else {need('enter');help('in')}
      return;
    }
    if(id===1606||id===15){finish();return}
    if(id===8){need('together');return}
    if([3,4,5,9,11,12].includes(id)){
      if(!film)return finish();
      if(id<8)return visit('journey');
      if(id===9)return visit('deliver');
      return visit('chapter13');
    }
    play(({2:6,1507:1510,1602:1604})[id]||id+1);
  }
  function clock(){
    const {id,lead}=scene;
    const span=bank[id]?.duration||0, next=bank[id]?.cues[1]?.[0]??span*.5;
    return {id,span,next,u:age()-lead};
  }
  function advance(){
    const {id,span,next,u}=clock(),a=age();
    if(choice==='reply'&&t-dialogAt>.85) {
      chat?.do('visible',false);chat=null;choice='';
    }
    if(name==='preview'&&!want&&a>(film?2.94:2.15)){need('close');help('close')}
    if(!id||name==='timetable')return;
    if(!scene.spoken&&u>=(id===1511?-1e-7:0)) {scene.spoken=true;say(id)}
    if(speaker) {
      const sub=speaker.clip.cues.findLast(([at])=>t-speaker.at>=at);
      if(sub)set('caption',sub[1]);
      if(t-speaker.at>span+.15)stop();
    }
    const fxAt=(at,sfx,key=sfx)=>once('fx-'+key,u>=at,()=>cue('sfx',sfx));
    const lean=(at,key)=>once('lean-'+key,u>=at,()=>cue('lean',key));
    const beat=(at,key,marker=key)=>once('beat-'+marker,u>=at,()=>cue('beat',key));
    if(id===1502)beat(bank[1502].cues[2][0]+.06,'rain');
    if(id===1510||id===1606)beat(next,'home');
    if(id===1603){beat(next-.23,'squish','left');beat(next+.29,'squish','right')}
    if(id===1605)beat(next+.12,'nameplate');
    if(id===15) {
      lean(next-1.06,'in');lean(next-.07,'hold');
      lean(next+.09,'pulse');lean(Math.max(span-.13,next+1.3),'release');
    }
    if(id===1602){lean(next-.67,'in');lean(next+.13,'hold');lean(span+.28,'release')}
    if(id>=3&&id<=5){
      const track=NearYui.seq[['a','b','c'][id-3]];
      for(const [pos,k] of track.cues)if(k!=='cloth')lean(pos-track.at,k);
    }
    if(id===2)fxAt((bank[id].cues[2]?.[0]||span*.8)+.03,'pop');
    if(id===11)fxAt(next+.24,'stamp');
    if(id===12)fxAt(next+1.12,'pop');
    if(id===14)for(let k=7;k<=10;k++)fxAt(k-.05,'tick',k);
    if(id===1510){
      if(scene.spoken&&t>=scene.nextOnset-glanceLead)step(id);
      return;
    }
    const endDelay={1501:.19,1502:.77,1503:.34,1504:.18,1505:.21,1506:.24,1507:.4,1508:.22,
      1509:.36,1511:1.14,1512:.18,1601:.19,1602:.43,1603:.38,1604:.27,1605:.54,1606:1.07,
      1:.21,2:.34,6:.24,7:.32,8:.64,9:.97,10:.3,11:.67,12:.71,13:.48,15:1.23}[id]??.56;
    let until=span+endDelay;
    if(id>=3&&id<=5)until=Math.max(until,NearYui.seq[['a','b','c'][id-3]].end-scene.lead+scene.reveal+.3);
    if(id===14)until=10.23;
    if(id===12)until=Math.max(until,next+1.68);
    if(id===1603)until=Math.max(until,next+1.02);
    if(!finale&&id===1512&&a>.82)once('center',true,()=>{if(!scene.early)card.do('center')});
    if(!want&&u>=until)step(id);
  }
  function render(){
    const {id,u,span,next}=clock(),a=age();
    const at=speaker?t-speaker.at:0;
    const p={x:1055,y:376,h:1990,tilt:0};
    const uiOpen=!!card&&(id===1512||name==='library'||name==='preview');
    slide=fromSlide+((uiOpen?1:0)-fromSlide)*ease(a,0,.84);
    const chatting=!!chat&&!!choice;
    const hasCard=!!card&&slide>0;
    if(card){
      card.do('visible',hasCard);
      panelHost.style.opacity=ease(slide,.06,.92);
      panelHost.style.transform='translateX('+((1-slide)*115)+'px)';
      lock(card.frame,hasCard&&!paused&&slide>.998);
    }
    desk.classList.toggle('dialog',slide>.15);
    // Keep the two ears and her look back clear of the lower third.
    desk.classList.toggle('peek',id===1506||id===1507);
    if(chat){
      chatHost.style.opacity=choice==='ask'?ease(t-dialogAt,0,.19):1-ease(t-dialogAt,.42,.85);
      lock(chat.frame,chatting&&!paused&&(want==='answer'||want==='type'));
    }
    if(name==='end')$('finish').style.opacity=ease(a,0,.42);
    const marker=uiOpen&&slide>.995?(want?target():card.targets()[name==='preview'||scene.early==='story'?'start':scene.early==='enter'?'story':'enter']):null;
    const pctx={third:bank[1502].cues[2][0],ctx,rig,t,p,clip:speaker?.clip||null,at,id,u,span,next,lang,slide,
      aim:center(marker),choice:choice==='ask',cover:name==='cover',fin:name==='end',answer,word,invite:name==='invitation',holding:!!want,age:a};
    if(meeting)drawMeet(pctx);
    else if(!daily)drawEpilogue(pctx);
    else {
      drawPlatform(ctx,{t,station:0,light:0,warm:0,home:0});
      if(!id) {
        p.smile=.47;p.focus=.8;p.tilt=6;
        if(name==='end'&&$('finish').classList.contains('quiet')){p.x=1300;p.h=1540;p.y=477;p.contented=.88}
        rig.draw(ctx,t,p);
      } else {
        if(id>=3&&id<=5)pctx.u=a-scene.reveal;
        if(name==='timetable')pctx.u=-1;
        if(scene.reveal&&a<scene.reveal){
          const progress=a/scene.reveal;
          if(previousId===1)hideFromEars(p,progress);else hideFromTail(p,progress,ctx,t);
          rig.draw(ctx,t,p);
        } else drawDaily(pctx);
      }
    }
    focus();
    const ring=['answer','guide','type'].includes(want)&&film&&t-choiceAt>.72?target():marker;
    const rect=box(ring);
    if(rect?.width&&!paused)lessonHighlight.point(rect,['enter','close'].includes(want)?'circle':'rect',ring);
    else lessonHighlight.clear();
    const cursor=$('cur');
    const uninterrupted=id>=1502&&id<=1511&&id!==1506&&id!==1508;
    cursor.hidden=!film||(!want&&name!=='cover'&&(a>.11||uninterrupted));
    cursor.style.left=(pointer.x-5)+'px';cursor.style.top=(pointer.y-4)+'px';
    cursor.classList.toggle('pressed',pressed);
    canvas.style.cursor=want==='move'?'pointer':'default';
  }
  function tick(time){
    if(!paused&&!loading){
      // The first voice's clock can jump across the pause on a busy frame.
      // Show the glance, then anchor the next line to its own audio clock.
      // Never count a missed frame against speech that hasn't started yet.
      if(!film&&scene.id===1510&&scene.spoken)time=Math.min(time,scene.nextOnset-glanceLead);
      if(!film&&scene.id===1511&&!scene.spoken)time=Math.min(time,start+scene.lead);
      t=time;advance();render();
    }
    return state();
  }
  function loop(now){
    const dt=stamp?Math.max(0,Math.min(.087,(now-stamp)/1000)):0;stamp=now;
    // Keep using the audio clock across the rest. It freezes during pause.
    const source=speaker??scene.audioClock;
    tick(source?.origin==null?t+dt:Math.max(t,source.at+ac.currentTime-source.origin));
    requestAnimationFrame(loop);
  }
  function pause(on) {
    paused=on;desk.classList.toggle('paused',on);
    set('pause',on?ui.resume:ui.pause);
    $('routes').inert=$('help').inert=$('move').inert=on;
    if(on){
      ac?.suspend();lessonHighlight.clear();lock(chat?.frame,false);lock(card?.frame,false);
      $('pause').focus({preventScroll:true});
    } else {focusNext=true;ac?.resume()}
  }
  function jump(toDaily,key=''){
    const dest=new URL(location.href);
    dest.hash=toDaily?'daily':meeting?'first':'15';dest.searchParams.delete('scene');
    if(key)dest.searchParams.set('scene',key);
    if(dest.search===location.search&&dest.hash!==location.hash) {
      location.replace(dest.href);location.reload();
    } else if(dest.href===location.href)location.reload();
    else location.href=dest.href;
  }
  function launch(){
    if(name!=='cover'||loading)return;
    audio();cue('music',meeting?'day1':daily?'day7':'hush');cue('sfx','start');
    if(daily)visit(Object.hasOwn(shortcuts,route)?route:'hide');
    else if(meeting)play(1601);
    else play(!embed&&route==='pick'?1505:1501);
  }
  async function boot() {
    await window.readyParts;
    data=window.YuiTakes[lang];ui=data.ui;bank=data.bank;
    document.title=daily?ui.dailyTitle:meeting?ui.seat:ui.title;
    const label={introTitle:daily?ui.daily:meeting?ui.first:ui.lead,length:ui.pilot,lead:document.title,
      intro:daily?(route==='journey'?DayThings.label(lang):Object.hasOwn(shortcuts,route)?ui[route]:
        film?[ui.hide,DayThings.label(lang),ui.deliver,ui.chapter13].join(' · '):ui.hide):meeting?ui.meetIntro:ui.intro,note:meeting?ui.meetNote:daily?ui.tip:embed?ui.real:ui.tipPlay,begin:ui.wait,leave:ui.exit,
      pause:ui.pause,mute:silent?ui.sound:ui.mute,again:ui.again,skip:ui.skip,next:ui.guide,choose:ui.gallery,talk:ui.pick};
    for(const [k,v] of Object.entries(label))set(k,v);
    canvas.setAttribute('aria-label',data.name);
    $('begin').onclick=launch;
    $('returnToChat').onclick=$('carry').onclick=continueChat;
    if(embed){
      set('leave',ui.cancel);set('choose',ui.cancel);
      $('again').style.display='none';$('review').style.display='none';
    }
    $('choose').onclick=$('leave').onclick=()=>{
      if(embed){notifyHost('neko:tutorial-leave');return}
      if(episodeOnly){location.href='/';return}
      const origin=query.get('from');
      const part=['a','b','daily','live','meet','first'].includes(origin)?origin:daily?'daily':meeting?'meet':answer==='two'?'b':'a';
      location.href='index.html?lang='+lang+'&scene='+part;
    };
    $('skip').onclick=()=>{if(!paused)finish()};
    $('again').onclick=$('review').onclick=()=>jump(daily,daily?routeName:'');
    $('follow').onclick=()=>meeting||daily?jump(!daily):$('leave').click();$('talk').onclick=()=>jump(false,'pick');
    $('pause').onclick=()=>pause(!paused);
    $('next').onclick=()=>{
      if(!want||paused)return;
      if(want==='type'){chosen('input',ui.sample);return}
      if(name==='invitation'&&!pending&&!continued){cue('guide','open');play(1512);return}
      card?.do(want);
    };
    $('move').onclick=move;
    canvas.onclick=()=>{if(want==='move'&&rig.hit(pointer.x,pointer.y))move()};
    $('mute').onclick=()=>{
      silent=!silent;
      if(gain)gain.gain.value=silent?0:.94;
      set('mute',silent?ui.sound:ui.mute);
    };
    const host=id=>{
      const el=document.createElement('div');
      el.className='week-host';el.id=id;el.style.opacity='0';$('widgets').appendChild(el);return el;
    };
    if(daily)for(const key of Object.keys(shortcuts)){
      const button=document.createElement('button');
      button.className='nk-btn nk-btn--ghost';button.dataset.route=key;
      button.textContent=key==='journey'?DayThings.label(lang):ui[key];button.onclick=()=>visit(key);
      $('routes').appendChild(button);
    }
    panelHost=host('panelHost');chatHost=host('iceHost');
    async function loadChat(id){
      const control=await WeekParts.chat(chatHost,chosen,{name:data.name,day:id,question:bank[id].text,
        ...(id===1604?{compose:true}:{choices:replies[id].map(k=>ui[k])})});
      control.do('visible',false);lock(control.frame,false);clips.set(id,control);
      control.frame.tabIndex=-1;listen(control.frame.contentDocument,control.frame);
    }
    [rig,card]=await Promise.all([
      createYuiRig({resolution:film?1.5:Math.min(1.5,devicePixelRatio||1)}),
      daily||meeting||finale?null:WeekParts.next15(panelHost,guide,{locale:lang,left:574,top:63,height:713,width:980}),
      Promise.all((daily?[1,6,7,10]:meeting?[1601,1604]:[1505]).map(loadChat))
    ]);
    if(card){card.frame.tabIndex=-1;listen(card.frame.contentDocument,card.frame)}
    listen(document,null);
    document.addEventListener('visibilitychange',()=>{
      if(!film&&document.hidden&&!paused&&!['cover','end'].includes(name))pause(true);
    });
    begin('cover');loading=false;
    set('begin',daily?ui.play:meeting?ui.meetStart:route==='pick'?ui.pick:ui.begin);
    $('begin').disabled=false;
    tick(0);
    if(!film)requestAnimationFrame(loop);
  }
  window.candy={state,tick,log,ready:boot().catch(error=>{
    set('note',ui?.error||window.loadError[lang]);throw error;
  })};
})();
