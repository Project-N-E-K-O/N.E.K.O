'use strict';
// Offline D8. Use the shipped manager's markup, CSS, rendering and form logic.
// The only data source is the in-memory example in rehearsal.js.
const fs=require('node:fs'), path=require('node:path');
const {portrait}=require('../../../build-core.cjs');
const words=require('../objects/words.cjs');
const root=path.resolve(__dirname,'../../../../..');
const read=file=>fs.readFileSync(path.resolve(root,file),'utf8').replace(/\r\n/g,'\n');
const image=file=>'data:image/'+path.extname(file).slice(1)+';base64,'+fs.readFileSync(path.resolve(root,file)).toString('base64');
const inline=src=>'<script>\n'+src.replace(/<\/script/gi,'<\\/script')+'\n</script>';
function section(source,start,end) {
  const i=source.indexOf(start),j=source.indexOf(end,i+start.length);
  if(i<0||j<0)throw Error('D8 manager source changed near '+start);
  return source.slice(i,j);
}
function build() {
  const manager=file=>read('static/js/character_card_manager/'+file+'.js');
  const profile=manager('master-profile'),forms=manager('card-form-and-actions'),cards=manager('card-list-and-panel'),avatar=manager('my-avatar');
  const ui=section(read('templates/character_card_manager.html'),'<body class="nk nk-standalone-page','<!-- 物品详情模态框 -->')
    .replace(/\s+on\w+="[^"]*"/g,'').replace(/<input type="file"[^>]+>/g,'');
  const styles=['neko-ui','nts-tokens','window_controls','neko-page','chat_sync','character_card_manager','character_card_motion']
    .map(file=>read('static/css/'+file+'.css')).join('\n').replace(/@import url\([^)]+\);/g,'')
    .replaceAll('../assets/ui/refract-day.webp',image('static/assets/ui/refract-day.webp'))+
    // Give the localized placeholder the unused space at the end of the toolbar.
    ':is(:lang(ja),:lang(en),:lang(ru),:lang(pt),:lang(es)) .chara-cards-toggle-bar{flex:1 1 100%;justify-content:flex-start}'+
    ':is(:lang(ja),:lang(en),:lang(ru),:lang(pt),:lang(es)) .chara-search-wrapper{flex:1 1 182px;max-width:270px}'+
    ':is(:lang(ru),:lang(pt),:lang(es)) #chara-search-input::placeholder{font-size:12px}';
  const fragments=[
    section(manager('core-and-upload'),'let characterReservedFieldsConfig','const CHARACTER_FIELD_ORDER_PAYLOAD_KEY'),
    section(forms,'function _panelAttachProfileNameLimiter','function _panelConfigureFieldEditButton'),
    section(forms,'function _panelConfigureFieldDeleteButton','function _panelGetNativeVoiceProviderLabel')
      .replace('/static/icons/delete.png',image('static/icons/delete.png')),
    section(avatar,'const MY_AVATAR_LABELS','async function loadMyAvatar'),
    // The bundled portrait is an absolute data URL. A file: iframe has an
    // opaque origin, so the production origin cannot be used as a URL base.
    section(avatar,'function renderMyAvatar','function pickMyAvatarFile')
      .replace('new URL(_myAvatar.custom_url, window.location.origin)','new URL(_myAvatar.custom_url)'),
    section(profile,'async function loadMasterProfile','async function panelAutoSaveCatgirlField'),
    section(profile,'function toggleMasterSection','/** 垂下来的那张'),
    section(cards,'const LEAD_CARD_MIN_ROOM','// 渲染角色卡视图'),
    section(cards,'function createCardFacePlaceholder','// 列表视图渲染')
      .replace(/avatarImg\.src = [^\n]+?; \};/,'avatarImg.src = assets.card; cardLoaded=avatarImg.decode(); };')
  ].join('\n');
  if(fragments.includes('/card-face?t='))throw Error('D8 must use the bundled card face');
  const {steam,character,characterProfile,common,chatSync}=JSON.parse(read('static/locales/'+words.lang+'.json'));
  const assets={locale:{steam,character,characterProfile,common,chatSync:{cloudImport:chatSync.cloudImport}},
    name:words.name,sample:words.sample,profile:words.profile,portrait:portrait(),
    presets:['cartoon-girl','cartoon-boy'].map(id=>({id,url:image('static/assets/user-avatars/'+id+'.webp')})),
    card:image('static/default/card_faces/YUI.png')};
  const bootstrap=read(path.join(__dirname,'rehearsal.js')).replace('/* ORIGINAL_MANAGER_FUNCTIONS */',()=>fragments);
  const policy="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'";
  const doc='<!doctype html><html lang="'+words.lang+'" data-theme="light"><head><meta charset="utf-8">'+
    '<meta http-equiv="Content-Security-Policy" content="'+policy+'"><style>'+styles+'</style></head>'+ui+
    inline(read('static/avatar/avatar-ui-icons.js'))+inline(read('static/neko-ui.js'))+
    inline(read('static/js/reserved_fields_utils.js'))+inline('('+bootstrap+')('+JSON.stringify(assets)+');')+'</body></html>';
  return {doc,title:character.masterProfileTitle+' · '+words.exercise};
}
function mount({doc,title}) {
  window.WeekParts ||= {};
  window.WeekParts.next8=async function(host,send=()=>{},opts={}) {
    const frame=document.createElement('iframe');
    frame.title=title;
    frame.allow="camera 'none'; microphone 'none'; display-capture 'none'; geolocation 'none'";
    const {left=574,top=63,width=980,height=713}=opts;
    Object.assign(frame.style,{position:'absolute',left:left+'px',top:top+'px',width:width+'px',height:height+'px',
      boxSizing:'border-box',border:'0',borderRadius:'24px',boxShadow:'0 9px 32px rgba(44,87,130,.16)',
      background:'transparent',pointerEvents:'auto',visibility:'hidden'});
    const loaded=new Promise((resolve,reject)=>{
      frame.addEventListener('load',resolve,{once:true});
      frame.addEventListener('error',reject,{once:true});
    });
    frame.srcdoc=doc;
    host.appendChild(frame);
    try {
      await loaded;
      const api=await frame.contentWindow.practiceReady;
      if(!api)throw Error('D8 profile manager did not initialize');
      api.listen(send);
      frame.style.visibility='visible';
      return {frame,targets:api.targets,state:api.state,
        do(name,arg){
          if(name==='visible')frame.style.visibility=arg?'visible':'hidden';
          else {
            const el=api.targets()[name];
            if(el && el.getClientRects().length)el.click();
          }
        },
        destroy(){api.listen(()=>{});frame.remove();}
      };
    } catch(error) {frame.remove();throw error;}
  };
}
module.exports=()=>inline('('+mount.toString()+')('+JSON.stringify(build())+');');
