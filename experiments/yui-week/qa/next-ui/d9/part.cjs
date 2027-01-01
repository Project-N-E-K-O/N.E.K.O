'use strict';
// A real NekoAvatarMenu window backed only by an in-memory lesson store.
const fs=require('node:fs');
const path=require('node:path');
const {lang,name}=require('../objects/words.cjs');
const root=path.resolve(__dirname,'../../../../../static');
const read=rel=>fs.readFileSync(path.join(root,rel),'utf8');
const inline=code=>'<script>\n'+code.replace(/<\/script/gi,'<\\/script')+'\n</script>';
function sheet(name) {
  return read('css/'+name+'.css').replace(/url\("\.\.\/(assets\/ui\/[\w.-]+\.webp)"\)/g,(_,file)=>
    'url("data:image/webp;base64,'+fs.readFileSync(path.join(root,file)).toString('base64')+'")');
}
function isolate(words,name) {
  for(const key of ['localStorage','sessionStorage'])Object.defineProperty(window,key,{value:{
    getItem:()=>null,setItem(){},removeItem(){},clear(){},length:0,key:()=>null
  }});
  window.open=()=>null;
  window.fetch=async()=>Response.error();
  window.t=(key,params={})=>{
    const s=key.split('.').reduce((o,k)=>o?.[k],words);
    return typeof s==='string'?s.replace(/\{\{\s*(\w+)\s*\}\}/g,(full,k)=>params?.[k]??full)
      :typeof params==='string'?params:key;
  };
  window.lanlan_config={lanlan_name:name};
  window.isInTutorial=true;
}
function showExample() {
  const state={
    avatarKind:'live2d',avatarReactionBubbleEnabled:true,avatarBubbleTextEnabled:true,
    mouseTrackingEnabled:true, live2dFullscreenTrackingEnabled:false,
    autoCatEnabled:false,catAudioEnabled:true,gravityCatEnabled:true,
    startupDefaultForm:'model',goodbyeIdleAppearance:'cat',edgePeekEnabled:false,
    edgePeekStealthEnabled:false,edgePeekLockEnabled:false,renderQuality:'high',targetFrameRate:60,
    appVersion:'',hotkeys:{}
  };
  const listeners=new Set();
  const key='edgePeekEnabled';
  const update=(enabled)=>{
    state[key]=!!enabled;
    for(const fn of listeners)fn({key});
    window.dispatchEvent(new CustomEvent('neko:widget-mode-state-changed',{detail:{enabled:state[key]}}));
  };
  window.NekoSettingsStore={
    isAvailable:k=>Object.hasOwn(state,k),
    get:k=>state[k],getDisplayState:k=>({value:state[k]}),
    settlesLater:k=>k===key||k==='edgePeekStealthEnabled',isPending:()=>false,
    bindManager(){},preview(){},canRun:()=>false,
    read:async()=>({...state}),
    subscribe(fn){listeners.add(fn);return ()=>listeners.delete(fn);},
    async set(k,v){
      if(k!==key)return {ok:false};
      update(v);
      window.onLessonEvent('peek',state[key]);
      return {ok:true};
    }
  };
  window.beginEdgePeek=function(send) {
    window.onLessonEvent=send;
    const root=window.NekoAvatarMenu.openSettings(null,'settings','avatar');
    root.style.setProperty('background','transparent','important');
    root.style.backdropFilter='none';
    const one=q=>root.querySelector(q);
    const input=k=>one('[data-neko-setting="'+k+'"]');
    const field=input(key),peek=field.closest('[role="switch"]'),card=peek.closest('.nk-groupcard');
    const pane=one('.nk-set__pane'),close=one('.nk-winbtn--close');
    // Only the in-scope controls are active. The page never contacts a shell,
    // or forwards the setting to an app, a server or another window.
    for(const el of root.querySelectorAll('button,input,select,label,[role="switch"],[tabindex],.nk-set__searchbox')){
      if(el===close||peek.contains(el)||el.contains(peek))continue;
      el.inert=true;
    }
    const center=()=>{
      const r=card.getBoundingClientRect(),p=pane.getBoundingClientRect();
      const previous=card.previousElementSibling?.getBoundingClientRect();
      // Leave complete rows above and below the exercise when there is space.
      const target=previous && r.bottom-previous.top+40<p.height
        ? previous.top-p.top-24 : r.top+r.height/2-p.top-p.height/2;
      pane.scrollTop+=target;
    };
    center();
    window.addEventListener('neko-settings-window-closed',()=>window.onLessonEvent('close',true),{once:true});
    return {
      targets:()=>({peek,close,dial:field,card,
        stealth:input('edgePeekStealthEnabled'),lock:input('edgePeekLockEnabled'),
        avatar:one('[data-nk-nav="avatar"]')}),
      center, update,
      state:()=>({enabled:state[key],stealth:state.edgePeekStealthEnabled,lock:state.edgePeekLockEnabled})
    };
  };
}
function install(doc,title) {
  window.WeekParts ||= {};
  window.WeekParts.next9=async(host,send=()=>{},opts={})=>{
    const frame=document.createElement('iframe');
    const {left=574,top=63,width=980,height=713}=opts;
    frame.title=title;
    Object.assign(frame.style,{
      position:'absolute',left:left+'px',top:top+'px',width:width+'px',height:height+'px',
      boxSizing:'border-box',background:'transparent',border:'0',pointerEvents:'auto'
    });
    const ready=new Promise((resolve,reject)=>{
      frame.addEventListener('load',resolve,{once:true});
      frame.addEventListener('error',reject,{once:true});
    });
    frame.srcdoc=doc;
    host.appendChild(frame);
    await ready;
    const view=frame.contentWindow;
    let destroyed=false;
    const api=view.beginEdgePeek((key,v)=>{if(!destroyed)send(key,v)});
    await frame.contentDocument.fonts.ready;
    api.center();
    return {
      frame,targets:api.targets,state:api.state,
      do(cmd,arg){
        if(destroyed)return;
        if(cmd==='visible')frame.style.visibility=arg?'visible':'hidden';
        if(cmd==='center')api.center();
        if(cmd==='reset')api.update(false);
        if(cmd==='peek'||cmd==='close')api.targets()[cmd]?.click();
      },
      destroy(){destroyed=true;view.onLessonEvent=()=>{};frame.remove()}
    };
  };
}
module.exports=function bundlePeek(){
  const raw=JSON.parse(read('locales/'+lang+'.json'));
  const {quick,settings:menu}=raw.avatarMenu;
  const title=[quick.tiles.settings,menu.nav.avatar,menu.avatar.edgePeek].join(' · ');
  const labels=Object.fromEntries(['settings','avatarMenu','buttons','speaker','common','microphone'].map(k=>[k,raw[k]]));
  const css=['neko-ui','neko-avatar-menu','neko-avatar-menu-app'].map(sheet).join('\n');
  const settings=['','-app','-power','-hotkeys'].map(suffix=>read('avatar/avatar-ui-menu'+suffix+'.js')).join('\n;\n');
  const doc='<!doctype html><html lang="'+lang+'" data-theme="light"><head><meta charset="utf-8">'+
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; font-src data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">'+
    '<style>'+css+'</style></head><body style="background:transparent;margin:0">'+
    inline('('+isolate.toString()+')('+JSON.stringify(labels)+','+JSON.stringify(name)+');')+
    inline(read('avatar/avatar-ui-icons.js'))+inline(read('neko-ui.js'))+inline(settings)+
    inline('('+showExample.toString()+')();')+'</body></html>';
  return inline('('+install.toString()+')('+JSON.stringify(doc)+','+JSON.stringify(title)+');');
};
