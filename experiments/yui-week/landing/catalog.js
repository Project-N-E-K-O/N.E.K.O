(() => {
  'use strict';
  const $=id=>document.getElementById(id);
  const languages={'zh-CN':'简体中文','zh-TW':'繁體中文',ja:'日本語',ko:'한국어',en:'English',es:'Español',pt:'Português',ru:'Русский'};
  const query=new URLSearchParams(location.search);
  let lang=Object.hasOwn(catalog,query.get('lang'))?query.get('lang'):'zh-CN';
  let day=/^(?:[1-9]|1[0-5])$/.test(query.get('day'))?Number(query.get('day')):1;
  const cards=[];
  const photos=[0,1,2,1,4,2,3,0,5,4,1,5,1,3,5];
  const icon=name=>{
    const ns='http://www.w3.org/2000/svg';
    const svg=document.createElementNS(ns,'svg'),use=document.createElementNS(ns,'use');
    svg.setAttribute('class','icon');svg.setAttribute('aria-hidden','true');
    use.setAttribute('href','#'+name);svg.append(use);return svg;
  };
  const pad=n=>String(n).padStart(2,'0');
  function link(){
    if(day===15)return '../stage.html?lang='+lang+'&from=b#15';
    return lang+(day<=7?'-week1.html#day=':'-week2.html#')+day;
  }
  function updateUrl(){
    const url=new URL(location.href);
    url.searchParams.set('lang',lang);url.searchParams.set('day',day);
    try{history.replaceState(null,'',url.href)}
    catch{if(url.href!==location.href)location.replace(url.href)}
  }
  function focusTicket(keyboard){
    const r=$('ticket').getBoundingClientRect();
    if(r.top<0||r.bottom>innerHeight)$('ticket').scrollIntoView({block:'nearest'});
    if(keyboard)$('open').focus({preventScroll:true});
  }
  function choose(n,action){
    day=n;
    const row=catalog[lang],item=row.days[n-1];
    for(const [i,el] of cards.entries()){
      el.setAttribute('aria-pressed',String(i===n-1));
      if(i===n-1)el.setAttribute('aria-current','step');else el.removeAttribute('aria-current');
    }
    $('day').textContent=item.label;
    $('number').textContent=pad(n);
    $('sound').textContent=dubbed||n===15?row.dubbed:row.original;
    $('storyTitle').textContent=item.title;
    $('hook').textContent=item.hook;
    $('lesson').textContent=item.lesson;
    $('yui').src=art[photos[n-1]];
    $('ticket').dataset.tone=n===15?'rain':n>7?'apricot':'aqua';
    $('open').href=link();
    $('open').setAttribute('aria-label',row.start+' · '+item.label+' · '+item.title);
    $('prevDay').disabled=n===1;$('nextDay').disabled=n===15;
    document.title=row.title+' · '+item.label;
    updateUrl();
    if(action)focusTicket(action.detail===0);
  }
  for(let n=1;n<=15;n++){
    const button=document.createElement('button');
    button.type='button';button.dataset.day=n;button.className='entry';
    button.setAttribute('aria-controls','ticket');
    const number=document.createElement('b'),title=document.createElement('span');
    number.textContent=pad(n);title.className='name';
    button.append(number,title);
    if(n===15){
      const extra=document.createElement('small');extra.dataset.label='theater';
      button.append(extra);
    }
    button.append(icon('arrow'));
    button.addEventListener('click',event=>choose(n,event));
    $(n<=7?'weekOne':n<=14?'weekTwo':'finale').append(button);
    cards.push(button);
  }
  for(const [key,label] of Object.entries(languages)){
    const option=new Option(label,key);
    option.lang=key;$('language').add(option);
  }
  function translate(){
    const row=catalog[lang];
    document.documentElement.lang=lang;
    $('language').value=lang;
    $('language').setAttribute('aria-label',row.language);
    for(const el of document.querySelectorAll('[data-label]'))el.textContent=row[el.dataset.label];
    for(const [i,el] of cards.entries()){
      const chapter=row.days[i];
      el.querySelector('.name').textContent=chapter.title;
      el.setAttribute('aria-label',chapter.label+' · '+chapter.title);
    }
    for(const [key,v] of [['prevDay',row.previous],['nextDay',row.next]]){
      $(key).setAttribute('aria-label',v);$(key).title=v;
    }
    $('meet').href='../stage.html?lang='+lang+'&from=meet#first';
    $('guide').href='../first-minute.html?lang='+lang;
    $('voices').href='../index.html?lang='+lang;
    choose(day);
  }
  $('language').onchange=e=>{lang=e.target.value;translate()};
  $('prevDay').onclick=()=>choose(day-1);
  $('nextDay').onclick=()=>choose(day+1);
  translate();
})();
