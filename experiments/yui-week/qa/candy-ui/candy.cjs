'use strict';
// Only the original template's window, its controls and the editor go in this
// frame. Omit the character API, file backend and user sticker storage.
const fs=require('node:fs'),path=require('node:path');
const assert=require('node:assert/strict');
const {lang,out}=require('../../build-core.cjs');
const root=path.resolve(__dirname,'../../../..');
const read=rel=>fs.readFileSync(path.join(root,rel),'utf8').replace(/\r\n/g,'\n');
const {cardExport,common,avatarMenu,character}=JSON.parse(read('static/locales/'+lang+'.json'));
const {name}=require('../../../yui-everyday/locales/'+lang+'.json');
function lessonCopy(){
  const words=require('../candy-pilot/i18n/'+lang+'.json');
  const reference=require('../candy-pilot/i18n/zh-CN.json');
  assert.deepEqual(Object.keys(words).sort(),Object.keys(reference).sort());
  assert(Object.values(words).every(text=>text.trim()),'Empty D10 string for '+lang);
  const labels={card:avatarMenu.settings.character.card,edit:character.editCardFace,
    variant:cardExport.switchStickerVariant,save:cardExport.saveCardFace,name};
  const copy=Object.fromEntries(Object.entries(words).map(([key,value])=>[key,
    value.replace(/\{(\w+)\}/g,(_,field)=>{
      if(!labels[field])throw Error('Missing card label '+field+' for '+lang);
      return labels[field];
    })]));
  return {...copy,edit:labels.edit,frameTitle:name+' · '+cardExport.title};
}
const inline=source=>'<script>\n'+source.replace(/<\/script/gi,'<\\/script')+'\n</script>';
function img(file) {
  const ext=path.extname(file).slice(1);
  return 'data:image/'+(ext==='ico'?'x-icon':ext)+';base64,'+fs.readFileSync(file).toString('base64');
}
function fragment(source,from,to) {
  const i=source.indexOf(from), j=source.indexOf(to,i+from.length);
  if(i===-1||j===-1)throw Error('Check card_maker source near '+from);
  return source.slice(i,j);
}
function build() {
  const html=fragment(read('templates/card_maker.html'),'<header class="page-title-bar','</main>')+'</main>';
  const styles=['neko-ui','nts-tokens','window_controls','neko-page','card_maker'].map(name=>read('static/css/'+name+'.css'))
    .join('\n').replace(/@import url\([^)]+\);/g,'')
    .replaceAll('../assets/ui/refract-day.webp',img(path.resolve(root,'static/assets/ui/refract-day.webp')));
  let editor=read('static/js/card_maker.js');
  const names=fragment(editor,'const STICKER_LIBRARY_ITEMS = [','const AVATAR_TOOL_STICKER_PATH_BY_FILE');
  const raw=fragment(editor,'const AVATAR_TOOL_STICKER_PATH_BY_FILE','const STICKER_VARIANT_GROUPS');
  const iconPaths=Array.from(names.matchAll(/'([\w.-]+\.(?:png|ico))'/g),m=>'/static/icons/'+m[1])
    .filter(file=>fs.existsSync(path.join(root,file)));
  iconPaths.push(...Array.from(raw.matchAll(/'(\/static\/assets\/[^']+)'/g),m=>m[1]));
  const map=Object.fromEntries([...new Set(iconPaths)].map(url=>[url,img(path.join(root,url))]));
  const frameHead='<!doctype html><html lang="'+lang+'" data-theme="light"><head><meta charset="utf-8">'+
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; font-src data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">'+
    '<style>'+styles+'</style></head><body class="nk nk-standalone-page card-maker-page">';
  const bootstrap=inline('('+isolate.toString()+')('+JSON.stringify({cardExport,common})+','+JSON.stringify(map)+');');
  const replaceRange=(a,b,value='')=>{
    const orig=fragment(editor,a,b);
    editor=editor.replace(orig,()=>value);
  };
  // Keep all native composition, sticker, hit-test, transform and layer logic.
  // Replace the production renderer with a local snapshot in its PNGTuber
  // source slot. No request for the real active profile or current card.
  editor=editor.replaceAll('window.location.search',JSON.stringify('?'+new URLSearchParams({name,mode:'maker'})));
  replaceRange('    async function getCardMakerMutationHeaders','    // 构图参数');
  replaceRange('    initModelSaveFallbackDefaultCardFace();','    // ====== 初始化');
  replaceRange('            await onCharacterSelected(name);','        } else {\n            showLoading(false);',[
    '            currentCharaName=name;',
    '            currentModelType="pngtuber";',
    '            window.candyReady=true;',''
  ].join('\n'));
  replaceRange("        exportFullBtn.addEventListener('click'","        // 贴纸网格",[
    '        exportFullBtn.disabled=true;',
    "        backBtn.addEventListener('click',()=>window.candySend('close',true));",''
  ].join('\n'));
  replaceRange('    async function closeCardMakerPage()', '    function getDrawableSourceSize', [
    '    function updatePreviewSourceScaleForZoom() {}',
    ''
  ].join('\n'));
  replaceRange('    function clonePNGTuberDrawable(', '    function drawModelWithComposition(', [
    '    function getModelCanvas() {return pngtuberCardFrame.canvas;}',
    '    function getPNGTuberSourceBounds() {return pngtuberCardFrame.bounds;}',
    '    function ensureRender() {}',''
  ].join('\n'));
  replaceRange('    // ====== 导出 ======', '    // ====== 贴纸系统 ======');
  replaceRange('    const STICKER_SIZE_LIMIT', '    function addSticker(');
  replaceRange('    function waitForCondition(', '    // ====== 图层列表面板 ======');
  // Keep the native layer icon markup, and insert its label as text.
  const model=fragment(editor,'    function createModelLayerItem(', '        if (window.NekoIcons)');
  editor=editor.replace(model,()=>model.replace(/\$\{t\('cardExport\.modelLayer', [^}]+\)\}/,'')+
    "        item.querySelector('.layer-item-name').textContent = window.t('cardExport.modelLayer');\n");
  editor=editor.replace('        loadCustomStickers();','        importItem.inert = true;')
    .replace("        importItem.addEventListener('click', () => importCustomSticker());",'');
  editor=editor.slice(0,editor.lastIndexOf('})();'))+'\n('+installFrame.toString()+')();\n})();';
  return frameHead+html+bootstrap+inline(read('static/avatar/avatar-ui-icons.js'))+
    inline(read('static/neko-ui.js'))+inline(editor)+'</body></html>';
}

function isolate(locale,images) {
  for(const key of ['localStorage','sessionStorage'])Object.defineProperty(window,key,{value:{
    getItem:()=>null,setItem(){},removeItem(){},clear(){},length:0,key:()=>null
  }});
  window.fetch=()=>Promise.reject(Error('Local practice only'));
  window.open=()=>null;
  window.t=(key,opt={})=>{
    const v=key.split('.').reduce((r,k)=>r?.[k],locale);
    return typeof v==='string'?v.replace(/\{\{(\w+)\}\}/g,(all,k)=>opt[k]??all):key;
  };
  const d=Object.getOwnPropertyDescriptor(HTMLImageElement.prototype,'src');
  Object.defineProperty(HTMLImageElement.prototype,'src',{...d,set(value){
    if(images[value])d.set.call(this,images[value]);
    else if(/^data:image\/(png|webp|jpe?g);base64,/i.test(value))d.set.call(this,value);
    else throw Error('Unexpected image in isolated sticker catalog: '+value);
  }});
  for(const [attr,target] of [['data-i18n',''],['data-i18n-title','title'],['data-i18n-aria','aria-label'],['data-i18n-alt','alt'],['data-i18n-placeholder','placeholder']]){
    for(const node of document.querySelectorAll('['+attr+']')){
      const key=node.getAttribute(attr),text=window.t(key);
      if(text===key)throw Error('Missing card translation '+key);
      if(target)node.setAttribute(target,text);
      else if(!node.childElementCount)node.textContent=text;
    }
  }
  document.querySelectorAll('[data-neko-window-control]').forEach(node=>node.inert=true);
}

// This function is appended inside the production script's scope.
function installFrame(){
  const whole=iconStickerPath('lollipop-primary-icon.png');
  const bitten=iconStickerPath('lollipop-tertiary-icon.png');
  const sugar=()=>document.querySelector('[data-sticker-src="'+whole+'"]');
  const change=()=>document.getElementById('sticker-switch-variant-btn');
  const send=(k,v)=>window.candySend?.(k,v);
  function place(progress) {
    const s=getSelectedSticker();
    if(!s || (s.src!==whole && s.src!==bitten) || !Number.isFinite(progress))return;
    // Composition uses percentages. The host supplies a timed drag, so keep
    // the selected sticker's size, variant and rotation constant as it moves.
    const u=Math.min(1,Math.max(0,progress));
    s.x=58+12*(1-u);
    s.y=52.3+15*(1-u);
    updateStickerElement(s);
  }
  function align(progress=1){
    const s=getSelectedSticker();
    if(!s || (s.src!==whole && s.src!==bitten))return;
    s.w=62;s.h=91;s.rotation=-8;
    selectSticker(s.id);
    place(progress);
  }
  function center(){
    const el=sugar();
    const grid=document.getElementById('sticker-grid');
    const b=el.getBoundingClientRect(),g=grid.getBoundingClientRect();
    grid.scrollTop+=(b.top+b.height*.5)-(g.top+g.height*.5);
  }
  function focus(){
    if(!stickers.length)return;
    selectSticker(stickers.at(-1).id);
    refreshLayerPanel();
    // Longer hints can push the switch under the native floating scrollbar.
    const button=change(),panel=button.closest('.studio-panel-body');
    const gap=panel.getBoundingClientRect().bottom-button.getBoundingClientRect().bottom;
    if(gap<24)panel.scrollTop+=24-gap;
  }
  async function portrait(src) {
    const image=new Image();image.src=src;await image.decode();
    pngtuberCardFrame={canvas:image,bounds:{x:0,y:0,width:image.naturalWidth,height:image.naturalHeight}};
    isModelLoaded=true;showLoading(false);
    exportFullBtn.disabled=true;refreshPreview();
  }
  window.candyInit=async function(src,readySugar,animated=false) {
    window.NekoIcons?.hydrate(document);
    await portrait(src);
    for(const item of document.querySelectorAll('#sticker-grid > *')) {
      if(item!==sugar())item.inert=true;
      item.querySelector('.sticker-variant-toggle-btn')?.setAttribute('inert','');
    }
    const startAt=animated ? 0 : 1;
    if(readySugar){sugar().click();align(startAt);}
    change().addEventListener('click',()=>send('variant',getSelectedSticker()?.src===bitten));
    function chosen() { align(startAt); center(); send('sugar',true); }
    sugar().addEventListener('click',chosen);
    sugar().addEventListener('keydown',event=>{
      if(event.target===sugar() && (event.key==='Enter'||event.key===' ')) chosen();
    });
    center();
    document.addEventListener('input',refreshPreview);
    document.addEventListener('pointermove',e=>{if(e.buttons)refreshPreview()});
    document.addEventListener('wheel',refreshPreview,{passive:true});
    resetBtn.addEventListener('click', refreshPreview);
    window.addEventListener('resize',refreshPreview);
    await Promise.all([...document.images].map(el=>el.decode()));
    return {sugar,change,portrait,center,align,place,
      clean:()=>{selectSticker(null);refreshLayerPanel();},
      focus,
      state:()=>({bitten:stickers.at(-1)?.src===bitten,total:stickers.length})};
  };
}
module.exports=function bundleCandy(){
  const source=fs.readFileSync(path.join(__dirname,'mount.js'),'utf8');
  const photo=process.env.YUI_CARD_PORTRAIT || path.resolve(out,'../original/candy/portrait.webp');
  return inline('('+source.trim()+')('+JSON.stringify(build())+','+JSON.stringify(img(photo))+','+JSON.stringify(lessonCopy())+');');
};
