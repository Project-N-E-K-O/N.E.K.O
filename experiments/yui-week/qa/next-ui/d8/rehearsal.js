function rehearsal(assets) {
  'use strict';
  const q=sel=>document.querySelector(sel);
  const {sample,name}=assets;
  let send=()=>{}, filled=false, saved=false, cardLoaded;
  const record={'档案名':assets.profile,'昵称':''};
  const targets=()=>({profile:q('#master-profile-header'),nickname:q('#master-form textarea[name="昵称"]'),
    save:q('#save-master-btn'),close:q('.neko-window-controls .close-btn')});
  const state=()=>({expanded:targets().profile.getAttribute('aria-expanded')==='true',filled,saved});
  // Only the two synthetic practice routes are allowed. No shell, device,
  // avatar upload or notification channel is installed in this frame.
  async function fetch(url,init={}) {
    if(url==='/api/characters'&&!init.method)return {ok:true,json:async()=>({'主人':{...record}})};
    if(url==='/api/characters/master'&&init.method==='POST') {
      const update=JSON.parse(init.body);
      if(Object.keys(update).length===1&&update['昵称']===sample) {
        record['昵称']=sample;
        return {ok:true};
      }
    }
    throw Error('Unexpected D8 practice request');
  }
  window.fetch=fetch;
  window.open=()=>null;
  window.t=(key,params={})=>{
    const text=key.split('.').reduce((o,k)=>o?.[k],assets.locale);
    if(typeof text!=='string')return typeof params==='string'?params:key;
    return text.replace(/\{\{\s*(\w+)\s*\}\}/g,(token,id)=>params[id]??token);
  };
  for(const [suffix,attribute] of [['',null],['-title','title'],['-aria','aria-label'],['-placeholder','placeholder']]){
    const attr='data-i18n'+suffix;
    for(const el of document.querySelectorAll('['+attr+']')) {
      const key=el.getAttribute(attr);
      const translation=window.t(key,JSON.parse(el.dataset.i18nOptions || '{}'));
      if(attribute)el.setAttribute(attribute,translation);
      else el.textContent=translation;
    }
  }
  const title=q('.nk-page-header__title');
  title.dataset.text=title.textContent;
  for(const el of document.querySelectorAll('button,input,details,.main-content,#master-avatar-picker')) {
    if(el!==targets().profile&&el!==targets().close)el.inert=true;
  }
  // The real save button and profile header remain interactive. All mutations
  // apart from the fixed example are unavailable during the lesson.
  function renameMaster(){}
  function addMasterField(){}
  function deleteMasterField(){}
  function appendPinnedCharacterWindowButton(){}
  function pickMyAvatarFile(){}
  function showMessage(){}
  function announceMyAvatarChange(){}
  function loadMyAvatar(){
    renderMyAvatar();
    const {nickname}=targets();
    nickname.readOnly=true;
    nickname.inputMode='none';
    nickname.autocomplete='off';
    nickname.id='practice-nickname';
    nickname.closest('.field-row-wrapper').querySelector('label').htmlFor=nickname.id;
    nickname.addEventListener('keydown',event=>{
      if(event.key==='Enter'||event.key===' '){event.preventDefault();nickname.click();}
    });
    for(const el of document.querySelectorAll('#master-form button:not(#save-master-btn), #master-form input'))el.inert=true;
    nickname.onclick=()=>{
      if(filled||!state().expanded)return;
      nickname.focus({preventScroll:true});
      nickname.value=sample;
      nickname.dispatchEvent(new InputEvent('input',{data:sample,inputType:'insertText',bubbles:true}));
      filled=true;
      send('nickname',true);
    };
    if(!saved&&record['昵称']===sample&&nickname.value===sample) {
      saved=true;
      send('save',true);
    }
  }

  /* ORIGINAL_MANAGER_FUNCTIONS */

  window.practiceReady=(async()=>{
    window.NekoIcons.hydrate(document);
    _myAvatar={choice:'custom',url:assets.portrait,custom_url:assets.portrait,presets:assets.presets};
    window._cardFaceNames=new Set([name]);
    renderCharaCardsGrid(q('#chara-cards-container'),[{originalName:name,name}],name,[],{animate:false});
    await loadMasterProfile();
    if(!targets().nickname)throw Error('D8 profile did not render');
    const {profile,close}=targets();
    profile.onclick=()=>{
      if(state().expanded)return;
      toggleMasterSection(true);
      send('profile',true);
    };
    close.onclick=()=>send('close',true);
    document.addEventListener('submit',event=>event.preventDefault());
    // A tap on another part of the window must not advance the exercise via
    // the manager's normal blur-to-save. The explicit Save button still works.
    document.addEventListener('pointerdown',event=>{
      const {save,nickname}=targets();
      if(document.activeElement===nickname&&!save.contains(event.target)&&event.target!==nickname)event.preventDefault();
    },true);
    await cardLoaded;
    await Promise.all([...document.images].map(img=>img.decode()));
    syncLeadCardRoom();
    return {listen:fn=>{send=fn},targets,state};
  })();
}
