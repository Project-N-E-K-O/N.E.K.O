'use strict';
// Public program notes for the read-only preview. No character profiles,
// saved runs, unpublished choices or script content reach this bundle.
const fs=require('node:fs'),path=require('node:path');
const lamp='story_ccc0763441e3';
const storyIds=['story_a400cd1c2783',lamp,'story_neon_rebuild_ea2e45dab7'];
const languages=['zh-CN','zh-TW','en','ja','ko','es','pt','ru'];
const read=file=>JSON.parse(fs.readFileSync(path.resolve(__dirname,file),'utf8'));

function checkPackages(){
  const original=read('locales/zh-CN.json');
  for(const id of storyIds) {
    const {meta}=read('../../../assets/theater/'+id+'.json');
    if(meta.story_id!==id||meta.contract_version!=='v2.2'||meta.language!=='zh-CN'||
      original.stories[id]?.title!==meta.title)throw Error('Review the bundled synopsis for '+id);
  }
}

function program(lang) {
  if(!languages.includes(lang))throw Error('Invalid preview locale');
  const {name}=read('../locales/'+lang+'.json');
  const {collection,source,summary,stories}=read('locales/'+lang+'.json');
  const character=lang==='ja'&&name==='林悠怡'?'ユーイ':name;
  const localized=storyIds.map(story_id=>{
    const {title,background,player_identity,catgirl_identity}=stories[story_id]||{};
    if(![title,background,player_identity,catgirl_identity,collection,source,summary,character]
      .every(s=>typeof s==='string'&&s.trim())||!catgirl_identity.includes('{{name}}'))
      throw Error('Incomplete theater preview '+lang+'/'+story_id);
    return {story_id,title,listing:[collection,source].join(' · '),details:[collection,source,summary].join(' · '),
      display_intro:{background,player_identity,catgirl_identity:catgirl_identity.replace('{{name}}',()=>character)}};
  });
  return {character,stories:localized};
}
module.exports={languages,program,lamp,checkPackages};
