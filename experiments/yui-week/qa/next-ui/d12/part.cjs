'use strict';

// Use the same offline React chat document as the seven main lessons.
// Only the stage placement and the practice conversation differ.
const fs=require('node:fs');
const path=require('node:path');
const {lang,name,practice}=require('../../../chat-controls-i18n/index.cjs');
const inline=source=>'<script>\n'+source.replace(/<\/script/gi,'<\\/script')+'\n</script>';
module.exports=function build() {
  const doc=require('../../../chat.cjs').frame();
  const copy={...require('./locales/'+lang+'.json'),name,user:practice.user};
  const bootstrap=inline('('+isolate.toString()+')()');
  const html=doc.replace(/<\/body><\/html>\s*$/,()=>bootstrap+'</body></html>');
  if(html===doc)throw Error('Check offline chat document bundler');
  const setup=fs.readFileSync(path.join(__dirname,'mount.js'),'utf8').trim();
  return inline('('+setup+')('+JSON.stringify(html)+','+JSON.stringify(copy)+');');
};

function isolate(){
  const style=document.documentElement.style;
  style.setProperty('--compact-surface-left','26px');
  style.setProperty('--compact-surface-top','336px');
  style.setProperty('--compact-surface-width','568px');
  window.open=()=>null;
  window.fetch=async url=>{
    if(url==='/api/avatar-tools') {
      const names='maxTools maxNameChars maxMeaningChars maxChangeImages maxImages maxInteractions maxLinks maxDelayMs maxImageBytes maxTotalBytes maxImagePixels maxAudioDurationMs maxAudioBytes'.split(' ');
      return Response.json({ok:true,items:[],limits:Object.fromEntries(names.map(n=>[n,1]))});
    }
    return Response.json({items:[],plugins:[]});
  };
}
