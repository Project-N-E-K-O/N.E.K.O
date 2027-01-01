'use strict';
// Only inspect source text. Do not run the older project, its templates or its fixtures.
const fs=require('node:fs'),path=require('node:path'),ts=require('typescript');
const {matches}=require('./check-addresses.cjs');
const current=path.resolve(__dirname,'..'),app=path.resolve(current,'../..');
if(!process.argv[2]||process.argv[2].startsWith('-')||process.argv.length>4||
   process.argv[3]&&process.argv[3]!=='--locations-only')
 throw new Error('Usage: node i18n-audit/check.cjs <original-yui-week> [--locations-only]');
const old=path.resolve(process.argv[2]);
const locales=['zh-CN','zh-TW','ja','ko','en','es','pt','ru'];
const read=(root,file)=>fs.readFileSync(path.join(root,file),'utf8').replace(/^\uFEFF/,'');
const json=(root,file)=>JSON.parse(read(root,file));
const reports=[],checked=[];
let withheld=0;
function scan(root,days,files){
 for(const file of files.split(/\s+/)){
  const body=read(root,file);
  const layer=root===current?'新放映实验':root===app?'正式客户端':'旧试播';
  checked.push({layer,file,days});
  const put=(line,type,value,propertyKey=false)=>{
    value=value.replace(/\s+/g,' ').trim();
    if(!value||value.length>1200||value.includes('base64,'))return;
    // Retain the historical location and original classification. Withhold only
    // the excerpt: an old selector or data key is not evidence of spoken text.
    if(layer==='旧试播'&&matches(value).length){
      const source=propertyKey?'数据键':type==='图像引用'?'图片路径':
        /^[.#][\w-]+/.test(value)?'控件选择器':'称呼';
      value='〔旧版'+source+'已隐去〕';
      withheld++;
    }
    reports.push([layer,days,file,line,type,value]);
  };
  if(/\.[cm]?js$/.test(file)){
   const src=ts.createSourceFile(file,body,ts.ScriptTarget.ESNext,true,ts.ScriptKind.JS);
   const walk=n=>{
    if(ts.isStringLiteralLike(n)||ts.isTemplateLiteralToken(n)){
     const s=n.text;
     const parent=n.parent?.getText(src)||'';
     const row=src.getLineAndCharacterOfPosition(n.getStart(src)).line+1;
     // Deliberately exclude implementation comments and thrown development errors.
     if(!/^(new )?Error\(/.test(parent)&&!s.startsWith('//')&&!s.startsWith('<!--')){
      if(/zh-CN|zh-TW|lang=['"]zh/.test(s))put(row,'语言绑定',s);
      else if(/\p{Script=Han}/u.test(s))put(row,/title|aria-label|placeholder|alt\b/.test(parent)?'界面或辅助文本':'中文候选',s,n.parent?.name===n);
      else if(/\.(png|jpe?g|ico|webp|svg)\b/i.test(s))put(row,'图像引用',s);
      else if(/\d{1,2}:\d\d|^\d+ ?(am|pm)$/i.test(s))put(row,'时刻',s);
     }
    }
    if(ts.isCallExpression(n)&&/\.(?:fillText|strokeText|setRangeText)$/.test(n.expression.getText(src)))put(src.getLineAndCharacterOfPosition(n.getStart(src)).line+1,'绘字或改字',n.getText(src));
    ts.forEachChild(n,walk);
   };
   walk(src);
  } else {
   body.split(/\r?\n/).forEach((line,i)=>{
    if(/\p{Script=Han}|aria-label|placeholder=|\btitle=|\blang=|alt=/.test(line))put(i+1,'模板',line);
   });
  }
 }
}
scan(current,'框架','gallery/screen.html gallery/media.js gallery/station.js gallery/timeline.cjs stage.template.html stage.js chat/part.cjs chat/icebreaker.cjs');
scan(current,'日常','daily-art.js art/props.js');
scan(current,'实测','runtime-proof/first.cjs runtime-proof/film.cjs runtime-proof/movie/live.cjs');
scan(current,'合片与索引','shoot/join.cjs audio/proofbook.cjs gallery/first-minute.html');
scan(old,'1–7','story.js player.js index.html soundpack.cjs');
scan(old,'1–14','controls.cjs controls.js controls-mic.cjs chat.cjs chat.js guide-kit.cjs');
scan(old,'4','cat.cjs cat.js social.cjs social.js');
scan(old,'5','model.cjs model.js');
scan(old,'6','hud.cjs hud.js plugin-entry.js plugin-build.mjs plugin.js');
scan(old,'7、11','memory.cjs memory.js');
scan(old,'7','album.js album.cjs');
scan(old,'8–14','qa/week-stage/pack.cjs qa/week-stage/lines.cjs qa/week-stage/episodes.js qa/week-stage/stage.js qa/week-stage/performance.js qa/week2/stories.cjs');
scan(old,'8','qa/next-ui/d8/rehearsal.js qa/next-ui/d8/part.cjs qa/next-ui/souvenir/part.cjs');
scan(old,'9','qa/next-ui/d9/part.cjs');
scan(old,'9、12、13','qa/next-ui/objects/props.js');
scan(old,'10','qa/candy-ui/candy.cjs qa/candy-ui/mount.js qa/candy-pilot/pilot.js');
scan(old,'11','qa/next-ui/d11/part.cjs');
scan(old,'12','qa/next-ui/d12/part.cjs qa/next-ui/d12/mount.js');
scan(old,'13','qa/next-ui/d13/part.cjs qa/next-ui/d13/mount.js');
scan(old,'14','qa/next-ui/d14/part.cjs');
scan(app,'10','templates/card_maker.html static/js/card_maker.js');
function write(name,body){fs.writeFileSync(path.join(__dirname,name),body,'utf8')}
write('locations.tsv', '\uFEFF'+[['来源','日数或用途','相对路径','行','类别','静态候选（含测试数据、匹配器和不可达分支）'],...reports].map(r=>r.map(c=>String(c).replace(/^[=+@-]/,"'$&")).join('\t')).join('\n')+'\n');
console.log(checked.length+' files, '+reports.length+' potential locations, '+withheld+' historical excerpts withheld');
if(process.argv[3]==='--locations-only')return;
const leaves=(o,p='')=>Object.entries(o).flatMap(([k,v])=>v&&typeof v==='object'?leaves(v,p+k+'.'):typeof v==='string'&&v.trim()?[p+k]:[]);
const groups=['tutorial.avatarFloating','tutorial.yuiGuide','tutorial.systray','visit.socialHub','settings.toggles','agent.taskHud','agent.ask','memory','workNote','character','characterProfile','cardExport','drawingGuess','chat','avatarMenu'];
const filter=o=>leaves(o).filter(k=>groups.some(p=>k.startsWith(p+'.')));
const sources={gallery:locale=>leaves(json(current,'gallery/i18n/'+locale+'.json')),experiment:locale=>leaves(json(current,'locales/'+locale+'.json')),application:locale=>filter(json(app,'static/locales/'+locale+'.json')),icebreaker:locale=>leaves(json(app,'static/tutorial/icebreaker/locales/'+locale+'.json'))};
const parity={};
for(const [name,get] of Object.entries(sources)){
 const reference=get('zh-CN');
 parity[name]={zhKeys:reference.length,locales:{}};
 for(const locale of locales){
  const values=new Set(get(locale));
  parity[name].locales[locale]={keys:values.size,missing:reference.filter(k=>!values.has(k))};
 }
}
const filters={applicationGroups:groups,applicationScope:'键名与非空字符串。未验证翻译语义、正式运行时可达性或生成的语音。'};
write('fields.json',JSON.stringify({filters,parity,checked},null,2)+'\n');
for(const [name,record] of Object.entries(parity))console.log(name,record.zhKeys,Object.entries(record.locales).map(([lang,v])=>lang+' missing '+v.missing.length).join(', '));

const maker=read(app,'static/js/card_maker.js');
const catalog=maker.slice(maker.indexOf('const STICKER_LIBRARY_ITEMS = ['),maker.indexOf('const AVATAR_TOOL_STICKER_PATH_BY_FILE'));
const refs=maker.slice(maker.indexOf('const AVATAR_TOOL_STICKER_PATH_BY_FILE'),maker.indexOf('const STICKER_VARIANT_GROUPS'));
const ids=[...new Set(Array.from(catalog.matchAll(/'([\w.-]+\.(?:png|ico))'/g),m=>m[1]))];
const aliases=new Map(Array.from(refs.matchAll(/'([\w.-]+)':\s*'\/([^']+)'/g),m=>[m[1],m[2]]));
if (!ids.length)throw Error('Sticker catalog source changed');
const stickers=ids.map(id=>{
 const file=aliases.get(id)||'static/icons/'+id;
 return {id,file,exists:fs.existsSync(path.join(app,file)),alt:path.parse(file).name};
});
const labels=locales.map(locale=>json(app,'static/locales/'+locale+'.json').cardExport.stickerNames);
const stickerRows=stickers.map(s=>[s.id,s.file,s.exists,s.alt,stickers.filter(a=>a.alt===s.alt).length,...labels.map(map=>map[path.parse(s.id).name]||'')]);
write('stickers.tsv','\uFEFF'+[['贴纸标识','项目路径','文件存在','修改前 alt','原同名个数',...locales],...stickerRows].map(r=>r.join('\t')).join('\n')+'\n');
console.log('Stickers',stickers.length,'missing',stickers.filter(s=>!s.exists).length,'formerly shared alt',stickers.filter(s=>stickers.some(a=>a.alt===s.alt&&a.file!==s.file)).length);
