'use strict';
// The review gallery and movies stay in the offline bundle. Application
// lessons load their own scripts, voices and the original desktop surfaces.
const fs=require('node:fs');
const path=require('node:path');
const {isDeepStrictEqual}=require('node:util');
const {strict:assert}=require('node:assert');
const {createHash}=require('node:crypto');
const {execFileSync}=require('node:child_process');
const {home,release}=require('../paths.cjs');
const {languages,locale,validate}=require('../audio/build.cjs');
const src=path.resolve(process.env.YUI_AUDIO_SOURCE || release);
const weeks=path.resolve(process.env.YUI_WEEK_OUT || path.join(home,'days'));
const app=path.resolve(__dirname,'../../../static/tutorial/encounter');
const hash=data=>createHash('sha256').update(data).digest('hex');
const read=p=>fs.readFileSync(p,'utf8');
function copy(file,where){
  if(path.resolve(file)===path.resolve(where))return;
  const data=fs.readFileSync(file);
  if(fs.existsSync(where)&&fs.readFileSync(where).equals(data))return;
  fs.mkdirSync(path.dirname(where),{recursive:true});
  fs.writeFileSync(where+'.tmp',data);
  fs.renameSync(where+'.tmp',where);
}
function voice(lang,file){
  const s=read(file).trim();
  const at=s.indexOf(']={');
  assert(at>0,'Bad audio source');
  const p=JSON.parse(s.slice(at+2).replace(/;$/,''));
  const transcript=locale(lang);
  assert.equal(p.name,transcript.name);
  assert(isDeepStrictEqual(p.ui,transcript.ui),'Outdated labels '+lang);
  assert.deepEqual(Object.keys(p.bank),Object.keys(transcript.voice));
  for(const [id,c]of Object.entries(p.bank)){
    validate(c,lang+' '+id);
    assert.equal(c.cues.map(pair=>pair[1]).join('|'),transcript.voice[id],lang+' '+id);
  }
  return p.bank;
}
function player(){
  for(const lang of languages){
    const bank='voices/'+lang+'.js', source=path.join(src,bank);
    voice(lang,source);
    copy(source,path.join(release,bank));
  }
  if(src!==release)copy(path.join(src,'listening.html'),path.join(release,'listening.html'));
  require('../build.cjs');
}
function install(){
  const voices=path.join(release,'voices');
  for(const lang of languages)voice(lang,path.join(voices,lang+'.js'));
  require('../build-app.cjs').build({out:app, voices});
}
function episodes(){
  const pages=['index.html',...languages.flatMap(lang=>[1,2].map(w=>lang+'-week'+w+'.html'))];
  const assets=new Set();
  const dest=path.join(release,'days');
  for(const page of pages){
    const s=read(path.join(weeks,page));
    const scripts=Array.from(s.matchAll(/<script\s+src="(assets\/[0-9a-f]{24}\.js)"/g),m=>m[1]);
    assert(page==='index.html'||scripts.length>0,'Missing assets '+page);
    for(const f of scripts)assets.add(f);
  }
  for(const asset of assets){
    const file=path.join(weeks,asset);
    assert.equal(asset,'assets/'+hash(fs.readFileSync(file)).slice(0,24)+'.js');
    copy(file,path.join(dest,asset));
  }
  for(const title of pages)copy(path.join(weeks,title),path.join(dest,title));
  console.log('Episodes',pages.length,assets.size,'referenced assets');
}
function posters(){
  const source=path.join(release,'clips','zh-CN-a.mp4');
  const data=JSON.parse(read(path.join(home,'renders','zh-CN-a','events.json')));
  const say=id=>data.find(row=>row[1]==='say'&&row[2]===id)[0];
  const frames={found:say(1501)-.12};
  for(const [name,at]of Object.entries(frames)){
    assert(at>0);
    execFileSync('ffmpeg',['-hide_banner','-v','error','-y','-ss',at.toFixed(4),'-i',source,'-frames:v','1',
      '-pix_fmt','rgb24',path.join(release,name+'.png')],{windowsHide:true});
  }
  console.log('Posters',frames);
}
if(require.main===module){
  const tasks={player,install,episodes,posters};
  const actions=process.argv.slice(2);
  assert(actions.length && actions.every(a=>Object.hasOwn(tasks,a)),'Expected player, install, episodes or posters');
  for(const a of actions)tasks[a]();
}
