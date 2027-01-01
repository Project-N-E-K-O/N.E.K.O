'use strict';
// The gallery may introduce editorial copy independent of the spoken lines.
// Check all display strings, never compiled script names or encoded assets.
const assert=require('node:assert/strict');
const labels=/(?:主人|老师|老師|搭档|搭檔|ご主人|御主人|주인)|(?<![\p{L}\p{N}])(?:masters?|owners?|boss(?:es)?|humans?|teachers?|partners?|хозя(?:ин(?:а|у|ом|е)?|йк(?:а|и|е|у|ой))|am[oa]s?|dueñ[oa]s?|don[oa]s?|mestres?|human[oa]s?)(?![\p{L}\p{N}])/iu;
module.exports=function verifyCopy(row,tag='copy'){
  if(typeof row==='string'){
    assert(!labels.test(row.normalize('NFKC')),tag+' has an outdated form of address');
  }else if(row&&typeof row==='object'){
    for(const [key,value]of Object.entries(row))verifyCopy(value,tag+'.'+key);
  }
};
