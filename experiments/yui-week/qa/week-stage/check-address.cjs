'use strict';
// Only examine words shown, read out, or printed onto the practice props.
// Profile API keys, DOM ids, and memory roles have a separate contract.
const assert=require('node:assert/strict');
const address=/主人|ごしゅじん|主さま|飼い主|マスター|주인|마스터|хозя(?:ин|йк)|господин|госпожа|\b(?:master|mistress|owner|my human|my lord|my lady|mi amo|mi ama|mi humano|dueñ[oa]|meu mestre|meu humano|dono|dona)\b/iu;
module.exports=address;

if(require.main===module){
  const langs=['zh-CN','zh-TW','en','es','pt','ja','ko','ru'];
  let lines=0;
  function check(copy,source){
    if(typeof copy==='string')return assert(!address.test(copy),source+' contains a disallowed form of address');
    for(const [key,v] of Object.entries(copy))check(v,source+'.'+key);
  }
  for(const lang of langs){
    const load=folder=>require(folder+'/'+lang+'.json');
    const week=load('../../week2-copy');
    const guide=load('../week2/locales');
    const props=load('../next-ui/objects/locales');
    const note=load('../next-ui/d12/locales');
    const user=load('../../chat-controls-i18n').user;
    assert(user&&props.sample);
    check({week,guide,props,note,user,stickers:load('../candy-pilot/i18n'),memory:load('../../memory-copy').d11,
      export:load('../next-ui/d13/locales'),drawing:load('../next-ui/d14/locales')},lang);
    const count=Object.keys(week.voice).length;
    assert.equal(count,36);
    lines+=count;
    for(const text of [week.episodes[8].note,guide.episodes[0].choices[0],...week.voice[802].slice(0,2)])
      assert(text.includes(props.sample),lang+' mismatched practice nickname');
    // The bookmark, the reminder and the spoken answer must name the same item.
    const item=week.voice[1202][0].replace(/\p{P}/gu,'').toLowerCase();
    assert(item&&note.request.toLowerCase().includes(item),lang+' bookmark differs from answer');
    if(lang==='en')assert.equal(item,'headphones');
    assert(week.voice[1204].at(-1).toLowerCase().includes(item.replace(/^(los|os) /,'')),lang+' reminder differs from answer');
  }
  console.log(langs.length+' locales, '+lines+' lines. Week 2 address and practice labels OK.');
}
