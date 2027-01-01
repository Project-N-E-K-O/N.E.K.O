'use strict';
// node shoot/batch.cjs probe zh-CN es --takes a,b,meet,daily --jobs 2
// node shoot/batch.cjs record --langs ja,ko --takes daily --jobs 3
// By default, process all languages and takes, skipping verified complete
// results. Pass --force to replace a previous capture after editing sources.
const {spawn}=require('node:child_process');
const {parseArgs}=require('node:util');
const fs=require('node:fs');
const path=require('node:path');
const {complete,output,languages,takes}=require('./capture.cjs');
const usage=`node shoot/batch.cjs probe|record [zh-CN es ...] [--langs en,ja] [--takes ${takes.join(',')}] [--jobs 2|3] [--force] [--dry-run]`;
function selection(source,allowed){
  const items=Array.from(new Set(source.flatMap(x=>x.split(',')).map(x=>x.trim())));
  if(!items.length||(items.length===1&&items[0]==='all'))return [...allowed];
  if(items.some(x=>!allowed.includes(x)))throw Error(usage);
  return items;
}
function options(args){
  const {values,positionals}=parseArgs({args,allowPositionals:true,options:{
    langs:{type:'string'},takes:{type:'string'},jobs:{type:'string'},force:{type:'boolean'},
    'skip-existing':{type:'boolean'},'dry-run':{type:'boolean'}, help:{type:'boolean',short:'h'}
  }});
  if(values.help)return {help:true};
  const [mode,...requested]=positionals;
  const jobs=Number(values.jobs||process.env.FILM_JOBS||2);
  if(!['record','probe'].includes(mode)||![1,2,3].includes(jobs)||
     (requested.length&&values.langs)||(values.force&&values['skip-existing']))throw Error(usage);
  const langs=selection(values.langs?[values.langs]:requested,languages);
  const branches=selection(values.takes?[values.takes]:[],takes);
  const queue=langs.flatMap(lang=>branches.map(take=>({lang,take})));
  return {mode,jobs,queue,force:values.force,dry:values['dry-run']};
}
async function main(args){
  const {mode,jobs,queue,force,dry,help}=options(args);
  if(help){console.log(usage);return;}
  let skipped=0,ok=0,failed=0;
  async function worker(){
    while(queue.length){
      const {lang,take}=queue.shift(), name=lang+'-'+take;
      if(!force && complete(mode,lang,take)){++skipped;console.log('skip',name);continue;}
      if(dry){console.log('would',mode,name);continue;}
      const dir=output(mode,lang,take);
      fs.mkdirSync(dir,{recursive:true});
      const file=path.join(dir,'capture.log');
      const log=fs.openSync(file,'w');
      try{
        console.log('start',mode,name);
        const child=spawn(process.execPath,[path.join(__dirname,'capture.cjs'),mode,lang,take],
          {windowsHide:true,stdio:['ignore',log,log]});
        const result=await new Promise((resolve,reject)=>{
          child.once('error',reject);
          child.once('close',resolve);
        });
        if(result!==0 || !complete(mode,lang,take))throw Error('Incomplete capture, see '+file);
        ++ok;
        console.log('done',name);
      }catch(err){
        ++failed;
        console.error('failed',name,err.message);
      }finally{fs.closeSync(log)}
    }
  }
  await Promise.all(Array.from({length:jobs},worker));
  console.log({ok,failed,skipped});
  if(failed)process.exitCode=1;
}
if(require.main===module)main(process.argv.slice(2)).catch(e=>{console.error(e.message);process.exitCode=1;});
module.exports={options};
