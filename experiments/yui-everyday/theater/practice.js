function practice(words,lamp) {
  'use strict';
  const q=sel=>document.querySelector(sel);
  const {character,stories}=words;
  const station=stories.find(story=>story.story_id===lamp);
  // All data stays in this frame. Prevent even ambient reads of a file:
  // page's storage. The selector transport recognises only read operations.
  for(const key of ['localStorage','sessionStorage'])Object.defineProperty(window,key,{value:{
    getItem:()=>null,setItem(){},removeItem(){},clear(){},length:0,key:()=>null
  }});
  window.fetch=async()=>{throw Error('Theater practice is offline')};
  window.open=()=>null;
  window.BroadcastChannel=undefined;
  window.isInTutorial=true;
  window.lanlan_config={lanlan_name:character};
  window.t=(key,params={})=>{
    const value=key.split('.').reduce((obj,k)=>obj?.[k],words);
    return typeof value==='string'?value.replace(/\{\{(\w+)\}\}/g,(full,k)=>params?.[k]??full):key;
  };
  for(const [source,attr] of [['data-i18n',''],['data-i18n-title','title'],['data-i18n-aria','aria-label'],['data-i18n-placeholder','placeholder']]){
    for(const el of document.querySelectorAll('['+source+']')){
      const key=el.getAttribute(source),value=window.t(key);
      if(value===key)continue;
      if(attr)el.setAttribute(attr,value);else el.textContent=value;
    }
  }
  window.nekoTheaterTransport={
    async requestJson(route,options={}){
      if(options.method&&options.method!=='GET')throw Error('Theater practice is read-only');
      switch(route.split('?')[0]){
        case '/api/theater-numeric/stories':return {ok:true,stories,character_id:character,current_character:true};
        case '/api/theater-numeric/cast/state':return {ok:true,enabled:false};
        case '/api/theater-numeric/memory/stories':return {ok:true,stories:[],character_id:character};
        case '/api/theater-numeric/memory/archives':return {ok:true,archives:[],character_id:character};
        case '/api/theater-numeric/session/active':return {ok:false,_status:404};
        default:throw Error('Unexpected theater route');
      }
    }
  };
  // Keep D3's rehearsal choices. This is not a first-run default snapshot.
  const settings={
    avatarKind:'live2d',proactiveChatEnabled:true,proactiveChatInterval:60,
    proactiveTheaterInviteEnabled:false,proactiveMusicEnabled:true,proactiveNewsChatEnabled:false,
    proactiveVisionChatEnabled:false,proactiveCommunityChatEnabled:false,proactivePersonalChatEnabled:false,
    proactiveVideoChatEnabled:false,proactiveMemeEnabled:true,allowInterrupt:true,mergeMessagesEnabled:true,
    disableTts:false,appVersion:'',hotkeys:{}
  };
  Object.assign(window,settings);
  window.NekoSettingsStore={
    bindManager(){},canRun:()=>false,preview(){},subscribe:()=>()=>{},isPending:()=>false,settlesLater:()=>false,
    isAvailable:k=>Object.hasOwn(settings,k),read:async()=>({...settings}),
    get:k=>settings[k],getDisplayState:k=>({value:settings[k]}),set:async()=>({ok:false})
  };
  window.practiceBegin=async send=>{
    const library=q('.theater-selector-shell'),title=q('#theater-detail-title');
    const close=q('[data-neko-window-control="close"]');
    let mode='settings',selected=false;
    const state=()=>({mode,selected,invites:window.proactiveTheaterInviteEnabled,
      storyId:q('[data-story-id][aria-selected=true]')?.dataset.storyId||'',locale:document.documentElement.lang});
    window.practiceSelection=()=>{
      if(mode==='library'&&state().storyId===lamp&&!selected&&title.textContent===station.title) {
        selected=true;
        send('story',true);
      }
    };
    // Load the original selector before opening settings, so a film tick
    // can reveal the next surface without starting a second browser load.
    library.style.visibility='hidden';
    library.inert=true;
    // The standalone theater's full-screen background belongs only behind
    // the library. Settings use the same transparent surface as the pet UI.
    document.body.classList.remove('nk-standalone-page');
    await window.practiceLibrary();
    const story=q('[data-story-id="'+lamp+'"]');
    if(!story)throw Error('Bundled station story is missing');
    const start=q('#theater-start-btn');
    for(const el of library.querySelectorAll('button,input,select')){
      if(el!==close&&el!==story)el.inert=true;
    }
    library.addEventListener('keydown',event=>{
      if(['ArrowDown','ArrowUp'].includes(event.key))event.stopPropagation();
    },true);
    const root=window.NekoAvatarMenu.openSettings(null,'settings','chat');
    root.style.setProperty('background','transparent','important');
    root.style.backdropFilter='none';
    const enter=root.querySelector('.theater-market-enter');
    const chip=enter?.closest('.nk-topic');
    const settingsClose=root.querySelector('.nk-winbtn--close');
    if(!chip||!settingsClose)throw Error('Theater topic not found in in-page settings');
    for(const el of root.querySelectorAll('button,input,label,select,[role="switch"],[tabindex],.nk-set__searchbox')){
      if(el===enter||el===settingsClose||el.contains(enter)||el.contains(settingsClose))continue;
      el.inert=true;
    }
    // Enter is a distinct control. The topic itself toggles invitations in
    // the product, so out-of-scope clicks on it are ignored in the lesson.
    root.addEventListener('click',event=>{
      if(!enter.contains(event.target)){
        event.preventDefault();event.stopImmediatePropagation();
        if(settingsClose.contains(event.target))send('close',true);
      }
    },true);
    window.addEventListener('keydown',event=>{
      if(event.key==='Escape'){
        event.preventDefault();event.stopImmediatePropagation();send('close',true);
      }
    },true);
    window.nekoTheaterMarket={open(){
      if(mode!=='settings')return;
      mode='library';
      window.NekoAvatarMenu.closeSettings();
      root.remove();
      document.body.classList.add('nk-standalone-page');
      library.inert=false;
      library.style.visibility='visible';
      send('enter',true);
    }};
    window.addEventListener('neko-settings-window-closed',()=>{
      if(mode==='settings')send('close',true);
    },{once:true});
    close.addEventListener('click',()=>send('close',true));
    const center=()=>{
      if(mode==='settings'){
        const pane=root.querySelector('.nk-set__pane'),r=chip.getBoundingClientRect(),s=pane.getBoundingClientRect();
        if(r.bottom>s.bottom-14||r.top<s.top+14)pane.scrollTop+=r.top-s.top+(r.height-s.height)/2;
      }
    };
    // The parent positions its pointer on the first frame. Finish only
    // the settings entrance while hidden, leaving all interactions animated.
    for(const animation of root.getAnimations({subtree:true})){
      if(['nk-rise','nk-set-fade'].includes(animation.animationName))animation.finish();
    }
    center();
    return {state,center,targets:()=>mode==='settings'?{enter,chip,close:settingsClose}:
      {story,start,close,title,intro:q('#theater-detail-background'),player:q('#theater-detail-player'),cat:q('#theater-detail-catgirl')}};
  };
}
