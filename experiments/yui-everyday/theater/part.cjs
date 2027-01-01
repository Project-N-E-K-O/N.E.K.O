'use strict';
// Two production surfaces in one offline frame. No market, file picker,
// local progress, character files or live theater host are connected.
const fs=require('node:fs'),path=require('node:path');
const base=path.resolve(__dirname,'../../..');
const local=file=>fs.readFileSync(path.resolve(base,file),'utf8').replace(/\r\n/g,'\n');
const stat=file=>local('static/'+file);
const inline=source=>'<script>\n'+source.replace(/<\/script/gi,'<\\/script')+'\n</script>';
function section(source,start,end){
  const i=source.indexOf(start),j=source.indexOf(end,i+start.length);
  if(i<0||j<0)throw Error('D15 source changed near '+start);
  return source.slice(i,j);
}
function css(name){
  return stat('css/'+name+'.css').replace(/@import url\([^)]+\);/g,'')
    .replace(/url\("\.\.\/(assets\/ui\/[\w.-]+\.webp)"\)/g,(_,file)=>
      'url("data:image/webp;base64,'+fs.readFileSync(path.resolve(base,'static',file)).toString('base64')+'")');
}
const {languages,program,lamp,checkPackages}=require('./program.cjs');
function dictionary(lang){
  const raw=JSON.parse(stat('locales/'+lang+'.json'));
  const keys=['theater','settings','avatarMenu','speaker','microphone','common','buttons'];
  return {...Object.fromEntries(keys.map(key=>[key,raw[key]])),...program(lang)};
}
function selector(){
  const source=stat('js/theater_selector.js');
  const listing="[story.author, story.language].filter(Boolean).join(' · ')";
  const detail="[story.author, story.language, 'rev.' + story.revision].filter(Boolean).join(' · ')";
  if(source.split(listing).length!==3||!source.includes(detail))throw Error('Review theater metadata layout');
  // The rehearsal uses localized program credits in place of internal
  // revision codes. Keep the production buttons and selection logic.
  // No window handles, cross-tab listeners or mutation handlers are bound.
  const body=section(source,'(function () {','    function registerSelectorNamedWindow(')
    .replaceAll(listing,'story.listing').replace(detail,'story.details')
    .replaceAll("window.history.replaceState(null, '', url.toString());",'')
    .replaceAll('selectStory(button.dataset.storyId).catch','selectStory(button.dataset.storyId).then(window.practiceSelection).catch')
    .replaceAll('selectStory(next.dataset.storyId).catch','selectStory(next.dataset.storyId).then(window.practiceSelection).catch');
  if(!body.includes('then(window.practiceSelection)'))throw Error('Story selection hook missing');
  return body+'\nwindow.practiceLibrary=async()=>{watchStatusOverflow();await loadCastOptions();if(!await loadStories())throw Error("Could not load bundled theater");};\n})();';
}
function bundle(){
  const markup=section(local('templates/theater.html'),'<body','</body>')
    .replace(/\{% if market_entry %\}[\s\S]*?\{% else %\}/g,'')
    .replace(/\{%[^%]+%\}/g,'')
    .replace(/<input id="theater-import-input"[^>]+>/,'');
  const styles=['neko-ui','nts-tokens','window_controls','neko-page','theater_selector',
    'neko-avatar-menu','neko-avatar-menu-app'].map(css).join('\n');
  const toggles=section(stat('avatar/avatar-ui-drag.js'),'window.updateChatModeStyle = function','window.createChatModeToggles = function');
  const menu=['','-app','-power','-hotkeys'].map(s=>stat('avatar/avatar-ui-menu'+s+'.js')).join('\n;\n');
  const csp="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'";
  const bootstrap=local(path.join(__dirname,'practice.js')).trim();
  checkPackages();
  return '<!doctype html><html lang="__LANGUAGE__" data-theme="light"><head><meta charset="utf-8">'+
    '<meta http-equiv="Content-Security-Policy" content="'+csp+'"><style>'+styles+'</style></head>'+markup+
    inline('('+bootstrap+')(__WORDS__,'+JSON.stringify(lamp)+');')+
    inline(stat('avatar/avatar-ui-icons.js'))+inline(stat('neko-ui.js'))+inline(toggles)+
    inline(menu)+inline(selector())+'</body></html>';
}
function mount(doc,locales){
  window.WeekParts ||= {};
  window.WeekParts.next15=async function(host,send=()=>{},opts={}){
    const {left=574,top=63,width=980,height=713}=opts;
    const locale=Object.hasOwn(locales,opts.locale)?opts.locale:'zh-CN';
    const frame=document.createElement('iframe');
    frame.title=locales[locale].theater.title;
    frame.allow="microphone 'none'; camera 'none'; display-capture 'none'; geolocation 'none'";
    Object.assign(frame.style,{position:'absolute',left:left+'px',top:top+'px',width:width+'px',height:height+'px',
      border:'0',borderRadius:'24px',boxSizing:'border-box',background:'transparent',
      pointerEvents:'auto',visibility:'hidden'});
    const loaded=new Promise((resolve,reject)=>{
      frame.addEventListener('load',resolve,{once:true});frame.addEventListener('error',reject,{once:true});
    });
    frame.srcdoc=doc.replace('__LANGUAGE__',locale).replace('__WORDS__',()=>JSON.stringify(locales[locale]).replace(/</g,'\\u003c'));
    host.appendChild(frame);
    try{
      await loaded;
      let destroyed=false;
      const page=frame.contentWindow;
      await page.document.fonts.ready;
      const api=await page.practiceBegin((key,value)=>{if(!destroyed)send(key,value)});
      frame.style.visibility='visible';
      return {frame,targets:api.targets,state:api.state,do(name,arg){
        if(destroyed)return;
        if(name==='visible')frame.style.visibility=arg?'visible':'hidden';
        if(name==='center')api.center();
        if(['enter','story','close'].includes(name))api.targets()[name]?.click();
      },destroy(){destroyed=true;frame.remove()}};
    }catch(error){frame.remove();throw error;}
  };
}
module.exports=()=>inline('('+mount.toString()+')('+JSON.stringify(bundle())+','+
  JSON.stringify(Object.fromEntries(languages.map(locale=>[locale,dictionary(locale)])))+');');
