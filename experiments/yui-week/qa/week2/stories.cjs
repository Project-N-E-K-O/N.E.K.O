'use strict';
const assert=require('node:assert/strict');
const {lang}=require('../../build-core.cjs');
const {ui,episodes}=require('./locales/'+lang+'.json');
const {resume}=require('../next-ui/d12/locales/'+lang+'.json');
const shared=require('../../../yui-everyday/locales/'+lang+'.json');
const reference=require('./locales/zh-CN.json');
assert.deepEqual(Object.keys(ui).sort(),Object.keys(reference.ui).sort());
assert.equal(episodes.length,7);
assert(resume&&Object.values(ui).every(item=>item.trim()));
const info=episodes.map(({title,choices},idx)=>{
  const day=idx+8;
  assert(title.trim()&&choices.length===2&&choices.every(s=>s.trim()));
  return {title:day===13?shared.ui.chapter13:title.trim(),choices:choices.map(s=>s==='{resume}'?resume:s)};
});
const {name,ui:{pause,resume:unpause,mute,sound,again,wait,error}}=shared;
module.exports={info,ui:{...ui,name,pause,unpause,mute,sound,again,wait,error}};
