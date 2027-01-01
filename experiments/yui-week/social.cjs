'use strict';
const fs = require('node:fs');
const path = require('node:path');
const base = path.resolve(__dirname,'../../static');
const read = name => fs.readFileSync(path.join(base,name),'utf8');
const inline = source => '<script>\n'+source.replace(/<\/script/gi,'<\\/script')+'\n</script>';
const style = name => read('css/'+name+'.css').replace(/url\("\.\.\/(assets\/ui\/[\w.-]+\.webp)"\)/g,
  (_,asset)=>'url("data:image/webp;base64,'+fs.readFileSync(path.join(base,asset)).toString('base64')+'")');

module.exports = function socialHub() {
  const {lang, locale, hub} = require('./box-ui/index.cjs');
  const panel = { ...hub, name:locale.buttons.social };
  const words = {buttons:{social:locale.buttons.social}, visit:{socialHub:locale.visit.socialHub}};
  const frame = `<!doctype html><html lang="${lang}" data-nk-palette="qingchuang"><head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'">
<style>${['neko-ui','neko-avatar-menu','social-hub'].map(style).join('\n')}
html,body{width:100%;height:100%;margin:0;overflow:hidden;background:transparent!important}
</style></head><body>
${inline(`
for (const name of ['localStorage','sessionStorage']) {
  Object.defineProperty(window,name,{value:{
    length:0,key:()=>null,getItem:()=>null,setItem(){},removeItem(){},clear(){}
  }});
}
const words=${JSON.stringify(words)};
window.t=(key,params={})=>{
  const value=key.split('.').reduce((obj,k)=>obj?.[k],words);
  return typeof value==='string' ? value.replace(/{{(\\w+)}}/g,(_,id)=>params[id]??_) : key;
};
window.fetch=async (url,opts={})=>{
  if ((opts.method || 'GET')==='GET' && String(url).split('?')[0]==='/api/community/visit-hub') {
    return Response.json({logged_in:false,friends:[],recommendations:[]});
  }
  return Response.error();
};
window.open=()=>null;
window.nekoSocialHubHost={openCommunity(){}};
// The desk is a recording viewport, unrelated to OS monitor position.
Object.defineProperty(window,'screen',{value:{availWidth:1600,availHeight:900,availLeft:0,availTop:0}});
Object.defineProperty(window,'screenX',{value:0});
Object.defineProperty(window,'screenY',{value:0});
`)}
${inline(read('avatar/avatar-ui-icons.js'))}
${inline(read('neko-ui.js'))}
${inline(read('social-hub.js'))}
</body></html>`;
  return inline('(() => {const panelText = '+JSON.stringify(panel)+';const hubDocument = '+JSON.stringify(frame)+';\n'
    + fs.readFileSync(path.join(__dirname,'social.js'),'utf8') + '\n})();');
};
