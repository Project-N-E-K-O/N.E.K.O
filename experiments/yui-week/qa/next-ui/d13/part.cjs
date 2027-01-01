'use strict';
const path = require('node:path');
const fs = require('node:fs');
const esbuild = require('esbuild');
const {lang,name,locale}=require('../../../chat-controls-i18n/index.cjs');
const base = path.resolve(__dirname, '../../../../..');
const read = f => fs.readFileSync(path.resolve(base, f),'utf8');
const asset = f => 'data:image/' + path.extname(f).slice(1) + ';base64,' +
  fs.readFileSync(path.resolve(base, f)).toString('base64');
const inline = js => '<script>\n' + js.replace(/<\/script/gi,'<\\/script') + '\n</script>';

function preview() {
  // Expose only the same inline preview bridge used by the production React
  // compact history. Do not initialize the copy/download/window commands.
  let src = read('frontend/app-shell/src/chat/app-chat-export.ts');
  const start = src.indexOf('export function init()');
  const end = src.indexOf('    async function runCompactInlineExportAction(');
  const download = src.indexOf('    function downloadExportFile(');
  const selected = src.indexOf('    function getSelectedEntries(');
  const summary = src.indexOf('    function updateSummary(');
  const compact = src.indexOf('    function getCompactInlineExportOptions(');
  if(!(start>=0 && start<download && download<selected && selected<summary && summary<compact && compact<end)){
    throw Error('Check the chat export bridge');
  }
  src = 'const getShellInitScript=()=>null;\n' + (src.slice(start,download)+src.slice(selected,summary)+src.slice(compact,end))
    .replace('export function init()', 'function init()')
    .replace('var now = new Date();','var now = new Date(window.lessonClock);')
    .replace("'/static/neko_192.png'",JSON.stringify(asset('static/neko_192.png')))
    .replace("'/static/default/card_faces/YUI.png'",JSON.stringify(asset('static/default/card_faces/YUI.png'))) +
    '\nwindow.appChatExport = {getCompactInlineOptions:getCompactInlineExportOptions,buildCompactInlinePreview};\n}\ninit();';
  return esbuild.transformSync(src,{loader:'ts',target:'es2020',minify:true,treeShaking:true,format:'iife'}).code;
}

function isolate(strings) {
  // The same local time as the clock on the desk, including the 10-second gap.
  window.lessonClock=new Date(2026,11,28,17,59,50).getTime();
  window.i18next={language:document.documentElement.lang};
  const preset = 'neko.reactChatWindow.compactToolbar';
  for (const name of ['sessionStorage','localStorage']){
    Object.defineProperty(window,name,{value:{
      length:0,key:()=>null,clear(){},removeItem(){},setItem(){},
      getItem:key=>key===preset ? JSON.stringify(['screenshot','import','export','jukebox','galgame']) : null
    }});
  }
  for(const key of ['indexedDB','BroadcastChannel'])Object.defineProperty(window,key,{value:undefined});
  window.__nekoDesktopCompactLayout={compactChoicePlacement:'above'};
  window.__NEKO_MULTI_WINDOW__=true;
  window.open=()=>null;
  window.fetch=async resource=>resource==='/api/avatar-tools'
    ? Response.json({ok:true,items:[],limits:Object.fromEntries(
      'maxTools maxNameChars maxMeaningChars maxChangeImages maxImages maxInteractions maxLinks maxDelayMs maxImageBytes maxAudioBytes maxTotalBytes maxImagePixels maxAudioDurationMs'.split(' ').map(k=>[k,1]))})
    : Response.json({items:[],plugins:[]});
  window.t=(key,opt={})=>{
    const msg=key.split('.').reduce((obj,k)=>obj?.[k],strings);
    return typeof msg==='string'?msg.replace(/\{\{(\w+)\}\}/g,(_,k)=>opt?.[k]??''):
      typeof opt==='string'?opt:opt?.defaultValue??key;
  };
}
module.exports = function buildD13(){
  const strings=Object.fromEntries(['chat','agent','browserPairing','common','instanceAccess','music',
    'proactiveCard','subtitle','theater','workNote'].map(key=>[key,locale[key]]));
  const {voice}=require('../../../../yui-everyday/locales/'+lang+'.json');
  const copy={...require('./locales/'+lang+'.json'),name,messages:[voice[13],voice[14]]};
  // The game's PNG layout wraps character by character. Keep the same words
  // in chat and on the card, breaking the long sentence at a natural pause.
  const cut=copy.firstLineBreak;
  if(cut)copy.messages[0]=voice[13].slice(0,cut)+'\n'+voice[13].slice(cut).trimStart();
  const css=read('static/css/neko-ui.css').replaceAll('../assets/ui/refract-day.webp',asset('static/assets/ui/refract-day.webp'))+
    read('static/react/neko-chat/neko-chat-window.css')
      .replace(/@font-face\s*\{[^}]+\}/g,'')
      .replaceAll('/static/assets/neko-idle/chat-minimized-yarn-ball-body.png',asset('static/assets/neko-idle/chat-minimized-yarn-ball-body.png'));
  const app=read('static/react/neko-chat/neko-chat-window.iife.js')
    .replaceAll('/static/icons/chat_icon.png',asset('static/icons/chat_icon.png'));
  const inner='<!doctype html><html lang="'+lang+'" data-theme="light" data-neko-chat-font-preset="system"><head><meta charset="utf-8">'+
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:; font-src data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">'+
    '<style>'+css+'\nhtml,body{background:transparent!important;overflow:hidden}:root{--compact-surface-left:153px;--compact-surface-top:563px;--compact-surface-width:674px}.compact-chat-surface-shell{position:fixed;left:var(--compact-surface-left);top:var(--compact-surface-top);margin:0}</style></head>'+
    '<body><div id="react-chat-window-root"></div>'+
    inline('('+isolate.toString()+')('+JSON.stringify(strings)+');')+
    inline(read('static/avatar/avatar-ui-icons.js'))+inline(preview())+inline(app)+'</body></html>';
  return inline('('+fs.readFileSync(path.join(__dirname,'mount.js'),'utf8').trim()+')('+JSON.stringify(inner)+','+JSON.stringify(copy)+');');
};
