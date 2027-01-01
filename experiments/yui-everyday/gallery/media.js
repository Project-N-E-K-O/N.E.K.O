'use strict';
window.YuiTakes=window.YuiTakes||{};
(() => {
  const $=id=>document.getElementById(id), all=s=>Array.from(document.querySelectorAll(s));
  const movie=$('movie'), take=$('take'), source='zh-CN';
  const dictionaries=/* TRANSLATIONS */{};
  const labels=()=>dictionaries[lang].labels;
  const codes=Object.keys(dictionaries);
  const themes=/* CHAPTERS */{};
  const expired=new Set(/* EXPIRED */[]);

  const banks=new Map();
  const params=new URLSearchParams(location.search);
  const initial=history.state?.gallery?history.state:Object.fromEntries(params);
  const validScene=s=>['a','b','daily','live','meet'].includes(s);
  const section=s=>s==='a'||s==='b'?'story':s==='meet'?'meet':'daily';
  let lang=Object.hasOwn(dictionaries,initial.lang)?initial.lang:source;
  let scene=validScene(initial.scene)?initial.scene:'a';
  let route=scene==='b'||(scene!=='a'&&initial.route==='b')?'b':'a';
  let chapter=section(scene);
  let speaking='',audioVersion=0,displayVersion=0;
  let pendingMovie=null,lastPlayed='';
  const cursor={story:0,ten:0,daily:0,extra:0,meet:0};
  if(initial.gallery&&validScene(initial.scene)&&Object.hasOwn(cursor,initial.chapter)) {
    chapter=initial.chapter;
    if(Number.isInteger(initial.line)&&initial.line>=0&&initial.line<(chapter==='story'?themes.story.a:themes[chapter]).length)cursor[chapter]=initial.line;
  }
  function updateAddress(){
    const state={gallery:true,lang,scene,route,chapter,line:cursor[chapter]};
    const url=new URL(location.href);
    url.searchParams.set('lang',lang);url.searchParams.set('scene',scene);
    // Some browsers don't let file pages change their query using replaceState.
    // In those browsers keep the current browser entry, and use from= on the
    // rehearsal links so its return button always has an explicit destination.
    try{history.replaceState(state,'',url.href)}catch{try{history.replaceState(state,'')}catch{}}
  }
  const lines=()=>chapter==='story'?themes.story[route]:themes[chapter];
  const current=()=>lines()[cursor[chapter]];
  const pad=n=>String(n).padStart(2,'0');
  const setPressed=(e,pressed)=>e.setAttribute('aria-pressed',String(pressed));
  function bank(code){
    if(window.YuiTakes[code]?.bank)return Promise.resolve(window.YuiTakes[code].bank);
    if(!banks.has(code)){
      const promise=new Promise((resolve,reject)=>{
        const script=document.createElement('script');
        script.src='voices/'+code+'.js';
        script.onload=()=>window.YuiTakes[code]?.bank?resolve(window.YuiTakes[code].bank):reject(new Error(code));
        script.onerror=()=>reject(new Error(code));
        document.head.append(script);
      });
      banks.set(code,promise);
      promise.catch(()=>banks.delete(code));
    }
    return banks.get(code);
  }
  // Voice IDs are reused across revisions. A stale audio pack must not put
  // a different story underneath the current script on the review page.
  function recording(b,id,code){
    const row=b?.[id],script=dictionaries[code].voice[id];
    const normalize=value=>String(Array.isArray(value)?value.join(''):value).replace(/[\s|]/gu,'').normalize();
    return row?.src&&script&&normalize(row.text)===normalize(script)?row:null;
  }
  function lineText(b,id,code){
    const v=recording(b,id,code)?.text||dictionaries[code].voice[id]||'';
    const join=/^(zh|ja)/.test(code)?'':' ';
    return (Array.isArray(v)?v:v.split('|')).map(s=>s.trim()).join(join);
  }
  function setVoiceButton(btn,playing,text){
    btn.querySelector('use').setAttribute('href',playing?'#stopIcon':btn.id==='compare'?'#headphones':'#playIcon');
    btn.querySelector('span').textContent=playing?labels().stop:text;
  }
  function transport(){
    const repeat=lastPlayed===lang+'-'+current();
    setVoiceButton($('hear'),speaking===lang,repeat?labels().repeat:labels().listen);
    setVoiceButton($('compare'),speaking===source,labels().compare);
    $('compare').hidden=lang===source;
    const selected=$('playlist').querySelector('[aria-current] use');
    if(selected)selected.setAttribute('href',speaking?'#wave':'#playIcon');
  }
  function stopSpeech(){
    ++audioVersion;speaking='';take.pause();transport();
  }
  function stopFilm(){
    ++playVersion;
    if(pendingMovie)pendingMovie.play=false;
    movie.pause();
  }
  function userError(id,text){$(id).hidden=!text;$(id).textContent=text}
  async function playSpeech(code){
    stopFilm();stopSpeech();
    if(code===lang){$('original').hidden=true;$('original').textContent=''}
    const request=audioVersion,id=current();
    speaking=code;transport();userError('voiceError','');
    try{
      const voice=window.YuiTakes[code]?.bank||await bank(code);
      if(request!==audioVersion)return;
      const record=recording(voice,id,code);
      if(!record)throw new Error('audio');
      if(code===source&&lang!==source){
        $('original').textContent=lineText(voice,id,source);$('original').hidden=false;
      }
      take.src=record.src;take.playbackRate=1;take.currentTime=0;
      await take.play();
      if(request===audioVersion)lastPlayed=code+'-'+id;
    }catch(error){
      if(request!==audioVersion)return;
      stopSpeech();userError('voiceError',labels().voiceError);
    }
  }
  $('hear').onclick=()=>speaking===lang?stopSpeech():playSpeech(lang);
  $('compare').onclick=()=>speaking===source?stopSpeech():playSpeech(source);
  // During rapid changes the video element may not have metadata yet.
  // Carry the original playhead until a real seek can be made in the new track.
  const schedules=/* CUE_MAP */{};
  let playVersion=0;
  const filmKey=()=>lang+'-'+scene;
  function playhead(){
    if(pendingMovie)return pendingMovie.position;
    if(movie.ended||!movie.currentTime||!Number.isFinite(movie.duration))return null;
    return {key:filmKey(),time:movie.currentTime*1000,duration:movie.duration*1000};
  }
  function resumeAt(position,key,duration){
    if(!position||!Number.isFinite(duration))return 0;
    const from=schedules[position.key],to=schedules[key],end=duration*1000;
    const fallback=duration*position.time/position.duration;
    if(!from||!to||Math.abs(position.duration-from.duration)>200||Math.abs(end-to.duration)>200)return fallback;
    // Interpolate between matching speech, subtitle and stage markers.
    // Where only one language splits a line, the full spoken line is the unit.
    let a=0,b=0,c=position.duration,d=end;
    for(const [name,time] of Object.entries(from.marks)){
      const next=to.marks[name];
      if(!Number.isFinite(next))continue;
      if(time<=position.time&&time>a){a=time;b=next}
      else if(time>position.time&&time<c){c=time;d=next}
    }
    if(c<=a||d<b)return fallback;
    return (b+(d-b)*(position.time-a)/(c-a))/1000;
  }
  take.onended=()=>{if(take.ended)stopSpeech()};
  take.onplay=()=>{if(!take.paused)stopFilm()};
  movie.onplay=()=>{
    if(movie.paused)return;
    stopSpeech();$('bigPlay').hidden=true;
    if(pendingMovie)pendingMovie.play=true;
  };
  movie.onended=()=>{
    if(!movie.ended)return;
    $('bigPlay').hidden=false;
  };
  function playFilm(reset=false){
    stopSpeech();
    if(expired.has(filmKey())||!$('missing').hidden)return;
    const request=++playVersion;
    if(reset||movie.ended){
      if(pendingMovie)pendingMovie.position=null;
      if(movie.readyState)movie.currentTime=0;
    }
    if(pendingMovie)pendingMovie.play=true;
    $('bigPlay').hidden=true;
    movie.play().catch(()=>{
      if(request!==playVersion)return;
      if(pendingMovie)pendingMovie.play=false;
      if(!movie.error&&movie.paused)$('bigPlay').hidden=false;
    });
  }
  $('bigPlay').onclick=()=>playFilm();
  $('rewind').onclick=()=>playFilm(true);
  function movieSource(){
    return 'clips/'+filmKey()+'.mp4';
  }
  function filmStatus(missing){
    $('missing').hidden=!missing;
    $('rewind').disabled=missing;
    movie.controls=!missing;
    if(missing)$('bigPlay').hidden=true;
  }
  function loadMovie(position,playing){
    const path=movieSource(),key=filmKey();
    stopFilm();
    const swap=pendingMovie={position,play:playing};
    filmStatus(false);$('bigPlay').hidden=playing||!!position;
    movie.onloadedmetadata=()=>{
      if(pendingMovie!==swap||movie.currentSrc!==movie.src||!movie.readyState)return;
      const at=resumeAt(swap.position,key,movie.duration);
      if(at>0)movie.currentTime=at;
      pendingMovie=null;
      if(swap.play&&movie.paused)playFilm();
    };
    movie.onerror=()=>{
      if(movie.getAttribute('src')!==path||!movie.error)return;
      pendingMovie=null;filmStatus(true);
    };
    movie.removeAttribute('poster');
    if(!position&&section(scene)==='story')movie.poster='found.png';
    if(expired.has(key)){
      movie.removeAttribute('src');movie.load();
      pendingMovie=null;filmStatus(true);
      return;
    }
    movie.src=path;movie.load();
    // A user click on a new film can start immediately. For a dubbing swap
    // wait for metadata so the first sound heard is the requested line.
    if(playing&&!position)playFilm();
  }
  $('retry').onclick=()=>loadMovie(null,true);
  function controls(){
    const bundle=dictionaries[lang],names=bundle.languages;
    const ui={...labels(),...bundle[section(scene)+'Header']};
    document.body.dataset.film=scene;
    document.documentElement.lang=lang;
    document.title=ui.title+' · '+ui.artist+' · '+ui.lead;
    all('[data-i18n]').forEach(el=>el.textContent=ui[el.dataset.i18n]);
    all('[data-aria]').forEach(el=>{
      const text=ui[el.dataset.aria];
      el.setAttribute('aria-label',text);
      if(el.tagName==='BUTTON')el.title=text;
    });
    all('[data-lang]').forEach(btn=>{
      const key=btn.dataset.lang;
      setPressed(btn,key===lang);btn.textContent=names[key];
    });
    for(const opt of $('dub').options)opt.textContent=names[opt.value];
    all('[data-route]').forEach(btn=>setPressed(btn,btn.dataset.route===scene));
    $('dub').value=lang;
    const dest='stage.html?lang='+lang+'&from='+scene;
    $('first').href=dest+'#first';
    $('try').href=dest+'#15';
    $('daily').href=dest+'#daily';
    $('days').href='days/index.html?lang='+lang+'&day=1';
    $('days').title=ui.allDays;
    $('guide').href='first-minute.html?lang='+lang;
    $('firstFilm').href='clips/'+lang+'-first.mp4';
    $('audition').href='listening.html?lang='+lang;
    const live=scene==='live',label=live?ui.live:scene==='meet'?ui.meet:scene==='daily'?ui.four:ui.day+' · '+scene.toUpperCase();
    $('now').textContent=label+' · '+names[lang];
    $('mode').textContent=live?ui.liveMode:ui.offline;
    movie.setAttribute('aria-label',$('now').textContent+' · '+$('mode').textContent);
  }
  function useLanguage(code){
    if(code===lang||!codes.includes(code))return;
    const position=playhead(),playing=pendingMovie?.play??(!movie.paused&&!movie.ended),resume=!!speaking;
    stopSpeech();lang=code;controls();
    loadMovie(position,playing&&!resume);
    drawReading();
    if(resume)playSpeech(lang);
  }
  for(const code of codes){
    const btn=document.createElement('button');
    btn.dataset.lang=code;btn.onclick=()=>useLanguage(code);$('languages').append(btn);
    $('dub').add(new Option('',code));
  }
  $('dub').onchange=e=>useLanguage(e.target.value);
  all('[data-route]').forEach(btn=>btn.onclick=()=>{
    const previous=scene;
    stopSpeech();scene=btn.dataset.route;
    chapter=section(scene);
    if(chapter==='story')route=scene;
    controls();drawReading();
    if(scene!==previous)loadMovie(null,true);
    else playFilm(true);
    if(movie.getBoundingClientRect().top<0)movie.scrollIntoView({block:'start'});
  });
  $('jump').onclick=e=>{e.preventDefault();$('listen').scrollIntoView({block:'start'});$('dub').focus({preventScroll:true})};
  function step(n){
    stopSpeech();cursor[chapter]=n;
    drawReading();playSpeech(lang);
  }
  $('prev').onclick=()=>step(cursor[chapter]-1);
  $('next').onclick=()=>step(cursor[chapter]+1);
  all('[data-chapter]').forEach(btn=>btn.onclick=()=>{
    stopSpeech();chapter=btn.dataset.chapter;drawReading();
  });
  function drawReading(){
    updateAddress();
    const version=++displayVersion,allIds=lines(),id=current(),i=cursor[chapter],code=lang;
    const ui=labels(),label=chapter==='story'?ui.day+' · '+route.toUpperCase():ui[chapter];
    $('lineNo').textContent=pad(i+1)+' / '+pad(allIds.length);
    $('detail').textContent=dictionaries[code].notes[id]||'';
    $('prev').disabled=i===0;$('next').disabled=i===allIds.length-1;
    $('original').hidden=true;$('original').textContent='';$('local').lang=code;
    all('[data-chapter]').forEach(btn=>{
      setPressed(btn,btn.dataset.chapter===chapter);
      if(btn.dataset.chapter==='story')btn.textContent=ui.day+' · '+route.toUpperCase();
    });
    $('playlist').setAttribute('aria-label',label+' · '+ui.pickLine);
    userError('voiceError','');
    function renderLines(voice){
      $('local').textContent=lineText(voice,id,code);
      const list=$('playlist'),previous=list.scrollTop,focus=list.contains(document.activeElement);
      list.replaceChildren();
      allIds.forEach((value,index)=>{
        const row=document.createElement('button');
        const text=lineText(voice,value,code);
        row.dataset.line=value;row.title=text;
        row.innerHTML='<i></i><span></span><svg class="icon"><use href="#playIcon"/></svg>';
        row.querySelector('i').textContent=pad(index+1);
        row.querySelector('span').textContent=text;
        if(index===i)row.setAttribute('aria-current','true');
        row.onclick=()=>step(index);list.append(row);
      });
      const row=list.children[i];list.scrollTop=previous;
      if(focus)row.focus({preventScroll:true});
      const rect=row.getBoundingClientRect(),frame=list.getBoundingClientRect();
      if(rect.bottom>frame.bottom||rect.top<frame.top)list.scrollTop+=rect.top-frame.top-(list.clientHeight-row.offsetHeight)/2;
      transport();
    }
    renderLines(window.YuiTakes[code]?.bank);
    if(!window.YuiTakes[code]?.bank)bank(code).then(voice=>{
      if(version===displayVersion)renderLines(voice);
    }).catch(()=>{if(version===displayVersion)userError('voiceError',ui.missingBank)});
  }
  window.addEventListener('pagehide',()=>{stopFilm();stopSpeech()});
  controls();drawReading();loadMovie(null,false);
})();
