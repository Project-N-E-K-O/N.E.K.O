'use strict'

const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const {checkCandy}=require('./dub/candy.cjs')
const lang=process.env.YUI_LANG||'zh-CN'
const supported=['zh-CN','zh-TW','ja','ko','en','es','pt','ru']
assert(supported.includes(lang),'Unsupported week 1 language')
const copy=require('./week1-text/'+lang+'.json')
const base=require('./week1-text/zh-CN.json')

// Keep all scene IDs, reply IDs, empty labels and optional branches aligned.
function check(reference,current,where) {
  if(typeof reference==='string'){
    assert(typeof current==='string' && Boolean(reference)===Boolean(current.trim()),where+' missing or unexpected text')
  }else if(reference!==null&&typeof reference==='object'){
    assert.equal(Array.isArray(current),Array.isArray(reference),where+' shape')
    assert.deepEqual(Object.keys(current).sort(),Object.keys(reference).sort(),where+' keys')
    for(const [key,value] of Object.entries(reference))check(value,current[key],where+'.'+key)
  }else assert.equal(current,reference,where+' changed ID')
}
check(base,copy,lang)

// The speech pack is sparse. Preserve its timing, mouth animation and audio
// bytes, including those used only in bonus scenes.
function translate(bank) {
  for(const [id,clip] of Object.entries(bank)){
    // A subtitle-only pass must never relabel an old performance as the new one.
    if(id==='103'){
      checkCandy(lang,clip,copy.voice[id])
      continue
    }
    if(!clip||!clip.text)continue
    assert(Object.hasOwn(copy.voice,id),lang+' missing subtitle '+id)
    clip.text=copy.voice[id]
  }
  return bank
}

function script(){
  const {chapters,iceOptions,actions}=copy
  const text=JSON.stringify({chapters,iceOptions,actions})
    .replaceAll('<','\\u003c').replaceAll('\u2028','\\u2028').replaceAll('\u2029','\\u2029')
  const code=fs.readFileSync(path.join(__dirname,'story.js'),'utf8')
  return ';(function(copy){\n'+code+'\n})('+text+');'
}

module.exports={translate,script,copy}
