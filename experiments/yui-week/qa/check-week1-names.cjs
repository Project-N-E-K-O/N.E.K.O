'use strict';
// QA for offline first-week resources only. Never inspect a live user's messages or profile.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'..');
const locales=['zh-CN','zh-TW','ja','ko','en','es','pt','ru'];
function hasTitle(value){
  const text=String(value??'').normalize('NFKC').replace(/[\u200B-\u200D\uFEFF]/gu,'');
  return /主\s*[人銀银]|[铲鏟]屎官|飼い?主|ごしゅじん|マスター|旦那様|주인(?:님)?|집사님|마스터님|\b(?:master|mistress|hooman|my human|my owner|owner|dueñ[oa]|meu dono|minha dona|meu mestre|mi am[oa])\b|хозя[а-яё]*|господин[а-яё]*/iu.test(text);
}
function validate(){
  const read=name=>JSON.parse(fs.readFileSync(path.join(root,name+'.json'),'utf8'));
  const leaf=(obj,key)=>{
    if(typeof obj==='string')assert(!hasTitle(obj),'Unexpected form of address in '+key);
    else if(obj&&typeof obj==='object')for(const [k,v] of Object.entries(obj))leaf(v,key+'.'+k);
  };
  for(const lang of locales){
    for(const dir of ['week1-text','week1-ui','chat-controls-i18n','box-ui','memory-copy','d6','landing/i18n']){
      const file=dir+'/'+lang;
      leaf(read(file),file);
    }
    const story=read('week1-text/'+lang), chat=read('chat-controls-i18n/'+lang);
    const name=read('../yui-everyday/locales/'+lang).name;
    const photo=read('memory-copy/'+lang);
    assert.equal(Object.keys(story.voice).length,87);
    assert(story.actions[7].pose[1].trim()&&chat.user.trim()&&name.trim());
    leaf(name,lang+'.name');
    assert(photo.download.includes(name)&&photo.download.endsWith('.png'),lang+' photo name');
  }
  console.log('First-week titles, rehearsal names, chat, captions and photo labels checked for '+locales.length+' languages.');
}
module.exports={hasTitle,validate};
if(require.main===module)validate();
