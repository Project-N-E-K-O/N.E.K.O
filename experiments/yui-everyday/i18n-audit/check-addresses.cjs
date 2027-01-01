'use strict';
// node i18n-audit/check-addresses.cjs [--media <production-dir>] [--release <offline-dir>]
// Read text and selected take metadata only. Never execute a build or a generated page.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const ts=require('typescript'),html=require('parse5');
const root=path.resolve(__dirname,'../../..');
const locales=['zh-CN','zh-TW','en','ja','ko','es','pt','ru'];
const read=file=>fs.readFileSync(file,'utf8').replace(/^\uFEFF/u,'');
const json=file=>JSON.parse(read(file));
const posix=file=>file.split(path.sep).join('/');

// Parse the tuple literals, not the Python module (which imports the app).
function visitTerms(){
  const code=read(path.join(root,'config/prompts/prompts_visit.py'));
  const table=code.match(/^VISIT_FORBIDDEN_TERMS\s*=\s*\{([\s\S]*?)^\}/m)?.[1];
  assert(table,'Missing visit address policy');
  const terms={};
  for(const [,lang,tuple] of table.matchAll(/["']([\w-]+)["']\s*:\s*\(([^)]+)\)/g)){
    terms[lang]=[...tuple.matchAll(/["']([^'"]+)["']/g)].map(m=>m[1]);
  }
  for(const lang of locales)assert(terms[lang==='zh-CN'?'zh':lang]?.length,'Missing visit terms for '+lang);
  return terms;
}
const policy=visitTerms();
const words=new Set([...Object.values(policy).flat(),
  'masters','owners','boss','bosses','mistress','human','hooman','teacher','partner',
  'amos','amas','dueños','dueñas','donos','donas','mestres','mestras',
  'humano','humana','jefe','jefa','chefe','maestro','maestra','mestra',
  'господин','госпожа','хозяюшка','хозяйкою','хозяева','хозяев','хозяевам','хозяевами','хозяевах',
  'хозяюшки','хозяюшку','хозяюшке','хозяюшкой','хозяек','хозяйкам','хозяйками','хозяйках']);
const cjk=[...words].filter(s=>/[\p{Script=Han}\p{Script=Hangul}]/u.test(s));
const normalize=s=>s.normalize('NFKC').toLowerCase().replace(/[\p{Cf}\u0301]/gu,'')
  .replace(/\{\{[^{}]*\}\}|\{[A-Z_]+\}/gi,' ').replaceAll('|',' ').replace(/\s+/gu,' ').trim();

// A word may describe an object or be a verb. Only exempt a grammatical
// use, never a whole language, key or chapter that could also contain a name.
function descriptive(term,before,after,lang){
  const lhs=before.trimEnd(),rhs=after.trimStart();
  if(term==='amo'||term==='ama'){
    if(/(?:^|[^\p{L}])(?:mi|meu|minha|su|seu|sua|tu|querido|querida|el|un|una|senhor|señor)$/u.test(lhs))return false;
    if(/(?:^|[^\p{L}])(?:yo|eu|te|me|nos|lo|la|ela|ele|él|ella|você|você não|não|no|quem|quien|también|também)$/u.test(lhs))return true;
    // «Amo este juego», «Ama muito» versus «Amo, ...» and «Amo!».
    if(['pt','es',''].includes(lang)&&/^\p{L}/u.test(rhs)&&!/^(?:m[ií]o|m[ií]a|meu|minha)\b/u.test(rhs))return true;
  }
  if(term==='human')return /^(?:version|phones?|beings?|nature|voice|language|history|players?|error|characters?|review)\b/u.test(rhs);
  if(term==='amas')return /(?:^|[^\p{L}])(?:tú|me|te|lo|la|nos|qué|como|cómo|que|si)$/u.test(lhs)||/^\p{L}/u.test(rhs);
  if(term==='humano'||term==='humana')return /\b(?:ser|cuerpo|corpo|voz|mano|mão|género|gênero|especie|espécie|naturaleza|natureza|versión|versão|revisión|revisão|un|una|um|uma)$/u.test(lhs);
  if(['jefe','jefa','chefe'].includes(term))return /^de (?:tren|trem|estación|estação)\b/u.test(rhs)||
    /(?:^|\s)(?:gato|gata|el|o|la|a|ao|do|del|al|un|um)$/u.test(lhs);
  if(term==='master')return /^(?:switch|volume|gain|recording|track|copy|bus|slider|key)\b/u.test(rhs);
  if(term==='boss')return /^(?:cat|fight|battle|level)\b/u.test(rhs);
  if(term==='owner')return /\b(?:server|account|file|data|instance|saved|profile|device|window|copyright|project)$/u.test(lhs);
  if(['dueño','dueña','dono','dona'].includes(term))return /^(?:de|del|da|do|das|dos)\b/u.test(rhs)&&
    /(?:^|\s)(?:el|la|o|a|un|una|um|uma|es|é|soy|sou)$/u.test(lhs);
  return false;
}
function matches(text,lang=''){
  if(!text||typeof text!=='string'||/^(?:data:|blob:)/i.test(text))return [];
  const s=normalize(text),hits=new Set();
  const joined=s.replace(/([\p{Script=Han}\p{Script=Kana}\p{Script=Hangul}])\s+(?=[\p{Script=Han}\p{Script=Kana}\p{Script=Hangul}])/gu,'$1')
    .replace(/主人公|주인공|をマスター(?:し|す|で)/gu,'');
  const asian=cjk.find(k=>joined.includes(k))||joined.match(/主[银銀]|老[师師]|搭[档檔]|[铲鏟]屎官|飼い?主|ごしゅじん|マスター|旦那様|집사님|마스터님|선생님/u)?.[0];
  if(asian)hits.add(asian);
  const address=joined.match(/(?:^|[，。！？、…「『~：,!?])\s*(?:我的)?(人[类類]|老[板闆]|相棒|파트너|人間さん|보스)(?=$|[，。！？、…」』~：,!?])/u);
  if(address)hits.add(address[1]);
  for(const m of s.matchAll(/[\p{Script=Latin}\p{Script=Cyrillic}\p{M}\p{N}_]+/gu)){
    const term=m[0];
    if(words.has(term)&&!descriptive(term,s.slice(0,m.index),s.slice(m.index+term.length),lang))hits.add(term);
  }
  return [...hits];
}

function inspect(report,name,lang=''){
  const add=(key,text,line)=>{
    if(typeof text!=='string'||!text.trim()||/^data:/i.test(text))return;
    report.strings++;
    for(const term of matches(text,lang)){
      const descriptiveRole=(term==='partner'&&/\b(?:an?|the) (?:important )?partner\b/i.test(text))||
        (term==='owner'&&key==='voiceIdentity'&&/^Голос\s+/iu.test(text));
      (descriptiveRole?report.notes:report.issues).push({file:name,key,line,term});
    }
  };
  function tree(value,key=''){
    if(Array.isArray(value))value.forEach((item,i)=>tree(item,key+'['+i+']'));
    else if(value&&typeof value==='object'){
      for(const [k,v] of Object.entries(value)){
        if(['id','voiceKey','voiceId','src','url','path','className','selector','frames'].includes(k))continue;
        if((k==='role'||k==='type')&&v==='human')continue;
        tree(v,key?key+'.'+k:k);
      }
    }else add(key,value);
  }
  function css(text,origin=1){
    for(const m of text.matchAll(/\bcontent\s*:\s*(['"])(.*?)\1/g)){
      add('content',m[2],origin+text.slice(0,m.index).split('\n').length-1);
    }
  }
  function markup(text,origin=1,depth=0){
    const doc=html.parseFragment(text,{sourceCodeLocationInfo:true});
    function walk(n){
      const line=origin+(n.sourceCodeLocation?.startLine||1)-1;
      if(n.tagName==='style'){
        css(n.childNodes?.[0]?.value||'',line);
        return;
      }
      if(n.tagName==='script'){
        const code=n.childNodes?.[0]?.value||'';
        if(n.attrs.some(a=>a.name==='type'&&a.value==='application/json'))tree(JSON.parse(code),'data');
        else if(code&&depth<3)script(code,line,depth+1);
        return;
      }
      if(n.nodeName==='#text')add('text',n.value,line);
      for(const {name:k,value} of n.attrs||[]){
        if(/^(?:title|alt|aria-label|aria-description|aria-valuetext|placeholder|data-(?:neko-)?tooltip)$/.test(k)||
           k==='value'&&n.tagName==='input'&&n.attrs.some(a=>a.name==='type'&&/^(button|submit)$/.test(a.value)))add(k,value,line);
        if(k==='srcdoc'&&depth<3)markup(value,line,depth+1);
      }
      for(const c of n.childNodes||[])walk(c);
      if(n.content)walk(n.content);
    }
    walk(doc);
  }
  function script(code,origin=1,depth=0){
    const source=ts.createSourceFile(name,code,ts.ScriptTarget.ESNext,true,ts.ScriptKind.JS);
    const line=node=>origin+source.getLineAndCharacterOfPosition(node.getStart(source)).line;
    function visit(n){
      if(ts.isThrowStatement(n))return;
      // These catalogues are serialized alongside the editor but unused
      // in the chapter: persona selection and achievement definitions.
      if(ts.isPropertyAssignment(n)&&['characterSelection','team_player'].includes(n.name.text)&&
          ts.isObjectLiteralExpression(n.initializer))return;
      // The embedded chat frame currently serializes the complete client
      // dictionary. Only the React chat domains are rendered in this frame.
      if(ts.isObjectLiteralExpression(n)&&n.properties.length>35){
        const keys=new Set(n.properties.map(p=>p.name?.text));
        if(keys.has('voiceIdentity')&&keys.has('storage')&&keys.has('chat')&&keys.has('tutorial')){
          for(const p of n.properties)if(['chat','common','subtitle','theater','workNote'].includes(p.name?.text))visit(p);
          return;
        }
      }
      if(ts.isCallExpression(n)&&/^(?:console\.|assert(?:\.|$)|require$|.*\.(?:querySelector(?:All)?|getElementById|closest|matches|classList\.add)$)/.test(n.expression.getText(source)))return;
      if(ts.isNewExpression(n)&&/(?:Error|RegExp)$/.test(n.expression.getText(source)))return;
      if(ts.isStringLiteralLike(n)||ts.isTemplateLiteralToken(n)){
        const v=n.text,p=n.parent;
        if(!v||p.name===n||ts.isElementAccessExpression(p)||ts.isCaseClause(p))return;
        if(ts.isBinaryExpression(p)&&[ts.SyntaxKind.EqualsEqualsEqualsToken,ts.SyntaxKind.ExclamationEqualsEqualsToken].includes(p.operatorToken.kind))return;
        if(ts.isBinaryExpression(p)&&p.operatorToken.kind===ts.SyntaxKind.EqualsToken&&
            /(?:^|\.)(?:className|id|name|kind)$/.test(p.left.getText(source)))return;
        const field=p.name?.text||'literal';
        if(/^(?:className|selector|id|src|voiceKey|voiceId|url|path)$/.test(field))return;
        if(v==='human'&&(['role','type'].includes(field)||field==='user'&&ts.isObjectLiteralExpression(p.parent)&&
            p.parent.properties.some(n=>n.name?.text==='assistant'&&n.initializer?.text==='ai')))return;
        // The export bridge supplies a last-resort author only for records
        // without author or role. D13 gives both to every practice record.
        if(v==='Human'&&ts.isBinaryExpression(p)&&p.operatorToken.kind===ts.SyntaxKind.BarBarToken&&
            /\.author\s*\|\|\s*\w+\.role$/.test(p.left.getText(source))){
          report.notes.push({file:name,key:'export author fallback',line:line(n),term:v});
          return;
        }
        if(field==='lead'&&['Jefe','Chefe'].includes(v)&&ts.isObjectLiteralExpression(p.parent)&&
            p.parent.properties.some(n=>n.name?.text==='power'&&n.initializer?.text==='NekoPower'))return;
        if(v==='master'&&(p.parent?.name?.text==='expected_entity'||
            ts.isCallExpression(p)&&p.expression.getText(source)==='attachAutoSaveListener'))return;
        if(/^(?:boss|shadow-boss)$/.test(v)&&(field==='avatar'||ts.isConditionalExpression(p)))return;
        if(ts.isArrayLiteralExpression(p)&&['boss','owner'].includes(v)&&
            p.elements.some(s=>['worker','tasks'].includes(s.text)))return;
        if(/^power\.[\w.]+$/.test(v)&&ts.isCallExpression(p))return;
        if(/^(?:\/(?:api|static)\/|(?:\.\.?\/)+[\w./-]+|[\w./-]+\.(?:tmp|js|png|webp|mp4|json))/.test(v)&&!/\s/u.test(v))return;
        if(/^(?:[.#][\w$-]+|data-[\w-]+|[\w-]*agent-master[\w-]*|-toggle-agent-)/.test(v.trim())||
            !v.includes('<')&&v.includes('[data-'))return;
        if(v==='human'&&ts.isArrayLiteralExpression(p)&&p.elements[0]===n)return;
        if(v==='master-profile'||/^data:/i.test(v))return;
        if(depth<3&&/<(?:!doctype|html|head|body|div|span|script|input|button|label|img|textarea|a|p|h[1-6])\b/i.test(v))markup(v,line(n),depth+1);
        else add(field,v,line(n));
      }
      ts.forEachChild(n,visit);
    }
    visit(source);
  }
  return {add,tree,markup,script,css};
}

function walkFiles(folder,visit){
  for(const item of fs.readdirSync(folder,{withFileTypes:true})){
    const f=path.join(folder,item.name);
    if(item.isDirectory()&&!item.name.startsWith('.')&&!['node_modules','__pycache__'].includes(item.name))walkFiles(f,visit);
    else if(item.isFile())visit(f);
  }
}
function newReport(){return {files:0,strings:0,issues:[],notes:[]};}
function checkSource(){
  const r=newReport();
  for(const dir of ['experiments/yui-everyday','experiments/yui-week','scripts/yui_tutorial','static/tutorial','static/theater','assets/theater']){
    walkFiles(path.join(root,dir),file=>{
      const name=posix(path.relative(root,file));
      if(name.includes('/i18n-audit/')||/(?:^|\/)(?:check(?:[-.]|$)|verify\.|.*\.test\.)/.test(name))return;
      const lang=path.basename(file).match(/(?:^|proof-)(zh-CN|zh-TW|en|ja|ko|es|pt|ru)(?:-reading)?\.json$/)?.[1];
      const scan=inspect(r,name,lang);
      if(name.startsWith('assets/theater/')&&name.endsWith('.json')){
        // The chooser presents the title and intro. Plot gates, actor state
        // and ownership of lost objects are internal story-engine metadata.
        const story=json(file);
        scan.add('meta.title',story.meta?.title);
        scan.tree(story.intro,'intro');
      }else if(/\.json$/.test(name))scan.tree(json(file));
      else if(/\.[cm]?js$/.test(name))scan.script(read(file));
      else if(/\.html$/.test(name))scan.markup(read(file));
      else if(/\.css$/.test(name))scan.css(read(file));
      else if(name==='scripts/yui_tutorial/render.py'){
        read(file).split(/\r?\n/).forEach((s,i)=>{
          const m=s.match(/^\s*(\d+)\s*:\s*["'](.+)["'],?\s*$/);
          if(m)scan.add('direction.'+m[1],m[2],i+1);
        });
      }else return;
      r.files++;
    });
  }
  for(const name of ['templates/theater.html','templates/_click_guide_scripts.html']){
    inspect(r,name).markup(read(path.join(root,name)));
    r.files++;
  }
  for(const lang of locales){
    const name='static/locales/'+lang+'.json',data=json(path.join(root,name));
    const scan=inspect(r,name,lang);
    for(const key of ['tutorial','tutorialEncounter','theater','clickGuide','chat']){
      assert(data[key],'Missing '+name+' '+key);
      scan.tree(data[key],key);
    }
    // First-run storage prompts belong to a different flow. Surface them
    // for review without treating them as chapter dialogue.
    for(const term of matches(data.storage?.selectionIntroBody,lang)){
      r.notes.push({file:name,key:'storage.selectionIntroBody',term});
    }
    r.files++;
  }
  walkFiles(path.join(root,'static/assets/tutorial/guide-audio'),file=>{
    if(!file.endsWith('.mp3'))return;
    inspect(r,posix(path.relative(root,file))).add('clip title',path.basename(file,'.mp3'));
    r.files++;
  });
  return r;
}

// The listening room displays both the selection and the alternate. Read
// only those take transcripts; rejected samples are not part of a release.
function checkMedia(dir){
  const report=newReport();
  for(const lang of locales){
    const picks=json(path.join(dir,'picks',lang+'.json'));
    const file='picks/'+lang+'-review.json',reviews=json(path.join(dir,file));
    const source=json(path.join(root,'experiments/yui-everyday/locales',lang+'.json'));
    const scan=inspect(report,file,lang);
    assert.deepEqual(Object.keys(picks),Object.keys(source.voice),lang+' incomplete picks');
    assert.deepEqual(Object.keys(reviews),Object.keys(picks),lang+' incomplete reviews');
    report.files+=2;
    for(const [id,take] of Object.entries(picks)){
      const {alt,note}=reviews[id];
      assert(typeof note==='string'&&note.trim(),'Missing review for '+lang+'/'+id);
      scan.add(id+'.note',note);
      const old=lang==='zh-CN'&&['3','4','5'].includes(id);
      for(const n of old?[take]:[take,alt]){
        assert(Number.isInteger(n)&&n>=0,'Invalid selected take '+lang+'/'+id);
        const name='takes/'+lang+'/'+id+'-'+n+'.json';
        const data=json(path.join(dir,name));
        assert(typeof data.text==='string'&&data.text.trim(),'Missing transcript '+name);
        inspect(report,name,lang).add('text',data.text);
        report.files++;
      }
    }
  }
  for(const sub of ['dub','bonus']){
    if(!fs.existsSync(path.join(dir,sub,'picks')))continue;
    for(const lang of locales){
      const file=path.join(dir,sub,'picks',lang+'.json');
      if(!fs.existsSync(file))continue;
      report.files++;
      for(const [id,n] of Object.entries(json(file))){
        assert(/^\d+$/.test(id)&&Number.isInteger(n)&&n>=0,'Invalid weekly take '+lang);
        const name=sub+'/takes/'+lang+'/'+id+'-'+n+'.json';
        inspect(report,name,lang).add('text',json(path.join(dir,name)).text);
        report.files++;
      }
    }
  }
  return report;
}

function checkReleasePages(dir,report,chaptersOnly=false){
  const seen=new Set();
  function page(file){
    const name=posix(path.relative(dir,file));
    const scan=inspect(report,name);
    // Omit embedded binary data while preserving JSON/JavaScript syntax.
    const code=read(file).replace(/;base64,[A-Za-z0-9+/=]{200,}/g,';base64,');
    if(name.endsWith('.html')){
      scan.markup(code);
      if(name.startsWith('days/')){
        for(const [,script] of code.matchAll(/<script\s+src=["'](assets\/[0-9a-f]{24}\.js)["']/gi)){
          if(seen.has(script))continue;
          seen.add(script);
          page(path.join(dir,'days',script));
        }
      }
    }else scan.script(code);
    report.files++;
  }
  if(!chaptersOnly){
    for(const f of ['index.html','first-minute.html','listening.html','stage.html'])page(path.join(dir,f));
    for(const lang of locales)page(path.join(dir,'forms',lang+'.js'));
  }
  if(chaptersOnly||fs.existsSync(path.join(dir,'days'))){
    page(path.join(dir,'days/index.html'));
    for(const lang of locales)for(const week of [1,2])page(path.join(dir,'days',lang+'-week'+week+'.html'));
    assert(seen.size,'Missing chapter scripts');
  }
}
function checkRelease(dir){
  const report=newReport();
  for(const lang of locales){
    const name='voices/'+lang+'.js',text=read(path.join(dir,name)).trim();
    const prefix='window.YuiTakes['+JSON.stringify(lang)+']=';
    assert(text.includes(prefix)&&text.endsWith(';'),'Missing voice pack '+lang);
    const pack=JSON.parse(text.slice(text.indexOf(prefix)+prefix.length,-1));
    const source=json(path.join(root,'experiments/yui-everyday/locales',lang+'.json'));
    assert.deepEqual(Object.keys(pack.bank),Object.keys(source.voice),'Incomplete voice pack '+lang);
    const scan=inspect(report,name,lang);
    scan.tree(pack.ui,'ui');
    scan.add('name',pack.name);
    for(const [id,clip] of Object.entries(pack.bank)){
      scan.add('bank.'+id+'.text',clip.text);
      scan.tree(clip.cues,'bank.'+id+'.cues');
    }
    report.files++;
  }
  checkReleasePages(dir,report);
  return report;
}
function main(args){
  const checks=[['source',checkSource()]];
  for(let i=0;i<args.length;i+=2){
    assert(['--media','--release'].includes(args[i])&&args[i+1],'Use --media <production-dir> or --release <offline-dir>');
    const run=args[i]==='--media'?checkMedia:checkRelease;
    checks.push([args[i].slice(2),run(path.resolve(args[i+1]))]);
  }
  for(const [name,r] of checks){
    console.log(name,r.files+' files, '+r.strings+' strings, '+r.issues.length+' flags, '+r.notes.length+' references to review');
    for(const [level,rows] of [['review',r.notes],['flag',r.issues]]){
      // Do not print private text or source lines from a script or recording.
      for(const m of rows)console.log(level,m.file+(m.line?':'+m.line:''),m.key,m.term);
    }
    if(r.issues.length)process.exitCode=1;
  }
}
module.exports={matches,checkSource,checkMedia,checkRelease,checkReleasePages,inspect,newReport,policy};
if(require.main===module)main(process.argv.slice(2));
