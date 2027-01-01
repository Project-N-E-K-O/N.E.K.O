'use strict';
// node --test i18n-audit/check-addresses.test.cjs
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {inspect,newReport,matches,policy,checkSource}=require('./check-addresses.cjs');

test('the complete visit table, including all Russian inflections, is active',()=>{
  assert.equal(Object.keys(policy).length,8);
  for(const [lang,terms] of Object.entries(policy)){
    for(const term of terms)assert(matches('«'+term.toUpperCase()+'!»',lang).length,term);
  }
});
test('recognizes direct address, even across punctuation, Unicode normalization and cues',()=>{
  for(const text of ['主\u200b人','主|人，听我说。','老師，來玩！','搭档！','Hey,|ＭＡＳＴＥＲ!', 'Hi boss!',
    'Human, listen!', 'my owner','My hooman','御主人さま！','ごしゅじんさま','주인님!', '주 인 님',
    'Мой хозя́ин!', 'ХОЗЯЙКОЙ', '¡Mi amo!','Tu dueña te llama.','¡Ama!', 'Meu humano!',
    'Olá, meu dono.', 'Minha dona','meu mestre','听到“Boss”才抬头','喊一声Хозяина再停一下'])
    assert(matches(text).length,text);
});
test('preserves genuine verbs, descriptions, props and job titles',()=>{
  for(const text of ['Me llamo Luna.','Eu amo doces.', 'Amo este jogo.', 'Yo amo mi casa.',
    'Te amo.', 'Ela ama livros.', 'Me ama de verdad.', '¿Me amas?', 'Un ser humano.',
    'La versión humana de un nido.', 'O chefe de trem', 'El jefe de tren', 'El dueño del tren',
    'I have mastered this.', 'The master switch', 'human phones', 'a human version',
    'server owner','{{master}}','{MASTER_NAME}','主人公','이야기의 주인공','気持ち入門をマスターしたね。'])
    assert.deepEqual(matches(text),[],text);
});
test('scans values and captions, not field names, binary audio or protocol identifiers',()=>{
  const r=newReport();
  const audit=inspect(r,'voice.json');
  audit.tree({owner:'Ana',master:{tone:'Yui',src:'data:audio/mpeg;base64,human'},
    主人:{role:'human',type:'human'},voiceKey:'master',cues:[[0,'Hello, boss!']],
    ui:{role:'주인님!',anon:'Master'},note:'叫一声主人',directions:{1501:'Мой хозяин'}});
  assert.deepEqual(r.issues.map(x=>x.key),['cues[0][1]','ui.role','ui.anon','note','directions.1501']);
});
test('HTML text, accessibility labels, canvas, script and embedded chat use the same rules',()=>{
  const r=newReport(),scan=inspect(r,'test.html');
  scan.markup('<button id="master" aria-label="Human">主人</button><img alt="御主人様">'+
    '<input placeholder="Hola, mi amo"><style>.x::after{content:"搭檔"}</style>'+
    '<script>const obj={role:"human",owner:"A",master:{text:"Boss!"}};'+
    'document.querySelector("#master"); ctx.fillText("주인님",0,5);</script>');
  scan.script('const doc='+JSON.stringify('<input title="Хозяйка">')+';');
  assert.deepEqual(r.issues.map(x=>x.term),['human','主人','主人','amo','搭檔','boss','주인','хозяйка']);
});
test('never runs code under inspection or counts internal fields as speech',()=>{
  const r=newReport(),scan=inspect(r,'component.cjs');
  scan.script('throw Error("master"); const x = {"主人":{}, type:"human"};'+
    'const selector="#master-form textarea"; console.warn("owner");'+
    'const p="/api/characters/master"; const v="data-neko-owner"; const photo="assets/ui/familiar-boss.webp";');
  assert.deepEqual(r.issues,[]);
});
test('the inactive export fallback is reported separately and direct labels still fail',()=>{
  const r=newReport(),scan=inspect(r,'d13.js');
  scan.script('function name(f){return f.author||f.role||"Human"};'+
    'const names={system:"system",user:"human",assistant:"ai"};'+
    'button.textContent="Human"; render({user:"human",role:"主人"});');
  assert.deepEqual(r.notes.map(n=>n.key),['export author fallback']);
  assert.deepEqual(r.issues.map(n=>n.term),['human','human','主人']);
});
test('scans both production and rehearsal source without executing their generators',()=>{
  const report=checkSource();
  assert(report.files>0&&report.strings>0);
  assert.deepEqual(report.issues,[]);
});
