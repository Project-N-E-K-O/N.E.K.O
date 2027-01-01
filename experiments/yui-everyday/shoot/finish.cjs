'use strict';
// Mix verified takes as the recorder closes them. A partial take never replaces
// a delivery file. Restrict the batch to those started after the page was built.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {spawnSync}=require('node:child_process');
const {languages,takes,output,complete}=require('./capture.cjs');
const home=require('../paths.cjs').home;
const release=path.join(home,'release');
const exists=file=>fs.existsSync(file)?fs.statSync(file).mtimeMs:0;
function verify(lang,branch) {
  assert(complete('record',lang,branch),'Invalid or incomplete recording '+lang+'-'+branch);
}
async function finish(args) {
  assert(args.every(arg=>['--watch','--force',...languages,...takes].includes(arg)),'Unknown locale, recording or option');
  const watch=args.includes('--watch');
  const cutoff=watch?exists(path.join(release,'stage.html')):0;
  const which=args.filter(lang=>languages.includes(lang));
  const branches=args.filter(v=>takes.includes(v));
  const pending=(which.length?which:languages).flatMap(lang=>(branches.length?branches:takes).map(branch=>({lang,branch,key:lang+'-'+branch})));
  const until=Date.now()+90*60*1000;
  while(pending.length){
    for(const item of pending.slice()){
      const {lang,branch,key}=item;
      const dir=output('record',lang,branch);
      const ready=exists(path.join(dir,'states.json'));
      if(ready<=cutoff)continue;
      const dest=path.join(release,'clips',key+'.mp4');
      verify(lang,branch);
      if(exists(dest)<ready||args.includes('--force')){
        const r=spawnSync(process.execPath,[path.join(__dirname,'mix.cjs'),lang,branch],{
          windowsHide:true,stdio:'inherit',env:{...process.env,YUI_AUDITIONS:home}
        });
        if(r.status!==0)throw r.error||Error('Mix failed '+key);
      }
      assert(exists(dest));
      pending.splice(pending.indexOf(item),1);
    }
    if(pending.length){
      if(!watch||Date.now()>until)throw Error('Still missing '+pending.map(i=>i.key).join(','));
      await new Promise(resolve=>setTimeout(resolve,3800));
    }
  }
}
if(require.main===module)finish(process.argv.slice(2)).catch(e=>{console.error(e);process.exitCode=1});
module.exports={verify};
