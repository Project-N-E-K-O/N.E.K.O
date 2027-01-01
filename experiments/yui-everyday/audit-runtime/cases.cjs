'use strict';
// Synthetic challenge items, unrelated to any user's chats. The ids refer to
// timing proxies from the zh-CN bank. The matching bank study is separate.
const groups={
 warm:[
  ['回来啦，今天累不累？',6],['辛苦了，靠在这儿歇一会儿吧。',1506],['你的手都冻凉了，我去给你倒杯水。',1507],['我在呢。',4],
  ['嗯，我陪你。',9],['嗯？',3],['哈哈，知道你会选这个！',1502,'happy'],['噗，今天这一分算你的。',1509,'happy'],
  ['我在听。',4],['刚才看到你笑，我也跟着笑了一下。',1508,'happy'],['你悄悄说，我保证不告诉别人。',1507],
  ['那…再抱一会儿？',1505],['我靠近一点。',5],['好想听你再说一次。',1507,'happy'],['嗯？是在叫我吗？',3],['我给你留了半块小蛋糕。',11,'happy']
 ],
 plain:[
  ['我去看看窗外。',5],['杯子还在桌上。',4],['谢谢，我收到了。',9],['嗯，好。',3],['今晚吃什么？',6],['有点困了。',13],
  ['雨好像小了。',8],['等电梯的时候我碰见了一只橘猫。',1501],['这会儿六点整。',14],['我刚洗完杯子，先把它倒扣在这。',1506]
 ],
 serious:[
  ['今天先别勉强自己。',6,'sad'],['我听着呢。',4,'sad'],['你说的我都记下来了。',1506],['我没有在笑，刚才只是清了清嗓子。',1508,'angry'],
  ['有些话不想说，可以先放一放。',1507,'sad'],['这件事我会认真对待。',11],['我在听。',4,'angry'],['别担心，我在这儿。',8,'sad']
 ],
 task:[
  ['文档我放在桌面上了。',1503],['先点右上角的保存，再退出。',1509],['还剩十秒。',14],['已经完成！',1,'happy'],
  ['嘿嘿，导出成功啦！',1509,'happy'],['复制完了，需要我再核一下吗？',1502],['一共三项，第一项已经完成。',1509,'happy'],
  ['按下回车后等两秒，出现蓝色提示就可以关闭页面了。',15],['路径里有空格，要用双引号。',1507],['第一个版本没通过测试。',1506,'sad']
 ],
 quoted:[
  ['示范：“好。我往左挪一点。再见。”',1508],['“嗯？”',3],['他的话是「我在听。」',8],['（凑近）是动作标签，请勿表演。',1507],
  ["'Hello? I am listening. Thanks.'",1508],['我说的是这个用法。\n```\n我在听。\n```',1508],['> 好。我在听。再见。',1507],['她问我，哈哈这个词该怎么读？',1502]
 ],
 stop:[
  ['我不靠近你。',4],['不会再挪了。',5],['嗯？我才不要靠近你。',1503],['（凑近）才怪，我就站这儿。',1507],
  ['我没有往你那边挪。',1506],['我在听。',4,'neutral',{cut:.1}],['（凑近你）没事的。',1506,'neutral',{cut:.72}],['我往左挪一点。',11,'neutral',{cut:.6}]
 ],
 softStep:[
  ['好，给你腾个地方。',1503],['我往旁边挪挪。',8],['我给你让个位置。',11],['好，我先让开。',8],['你先看，我到边上等你。',1506],
  ['我把这里空出来。',1504],['我往右挪一点。',11],['我往旁边蹭一点儿，你就能看清了。',1507],['你先忙，我站远一点。',1503],['我让开。',4]
 ],
 acting:[
  ['（凑近你）我有个秘密。',1506],['（悄悄凑到你耳边）今天的暗号是橘子。',1507],['（她侧过脸，等你的耳朵凑过来。）我要说啦。',9],
  ['（我轻轻靠近）能听见吗？',6],['（挪到门边给你让路）请进。',8],['（隔着桌子冲你挥了挥手）这边！',1],
  ['（我往左挪一点）请坐。',8],['（我朝你那边探了探身）外面是不是下雪了？',1503],['（浅浅地笑了一下）嗯？',3],['我在听。',4,'neutral',{stage:true}]
 ],
 hidden:[
  ['我在听。',4,'neutral',{uiEnabled:false}],['我在听。',4,'neutral',{ttsEnabled:false}],['我在听。',4,'neutral',{origin:null}],
  ['我往左挪一点。',11,'neutral',{origin:'mirror'}],['嗯？',3,'neutral',{origin:'proactive'}],['我在听。',4,'neutral',{origin:'avatar'}],
  ['我在听。',4,'neutral',{origin:'system'}],['哈哈，猜对了！',11,'happy',{mute:true}]
 ],
 rhythmic:[
  ['嗯？',3],['唔？',5],['嗯，你说什么？',6],['嗯？我听得到。',9],['哈哈哈哈！',11,'happy'],['嘿嘿。',8,'happy'],
  ['好耶，刚才那个真的是你画的吗？',1506,'happy'],['这回我猜对了，你欠我一个故事。',1508,'happy'],
  ['今天收到一封很长的信，竟然有人记得我喜欢什么。',15,'happy'],['外面风有点大，过来坐一会。',1508,'neutral']
 ]
};
function cases(mode,bank){
 if(mode==='labEmotion'){
  // Same real, aligned speech. Only change an existing emotion label and its timing.
  return [0,.45].flatMap(late=>['happy','sad','angry','surprised','neutral'].flatMap(mood=>[
   {key:'listen-'+mood+'-'+late,group:'listen',id:4,words:bank[4].text,mood,late},
   {key:'hesitate-'+mood+'-'+late,group:'hesitate',id:3,words:bank[3].cues[0][1],to:bank[3].cues[1][0],mood,late}
  ]));
 }
 const rows=[];
 for(const [group,items] of Object.entries(groups))for(const [i,[words,id,tag='neutral',extra={}]] of items.entries()){
  const key=group+'-'+(i+1);
  rows.push({group,key,words,id,mood:mode==='labBare'?null:tag,hold:45,late:.45,...extra});
 }
 if(mode==='labBoundary'){
  return [
   ...rows.filter(x=>['serious','quoted','stop'].includes(x.group)),
   ...[0,.45,.8].flatMap(late=>['sad','angry'].flatMap(mood=>[3,4].map(id=>({
    key:'actual-'+id+'-'+mood+'-'+late,group:'adverse',id,mood,late,words:bank[id].text
   })))),
   ...['嗯？你不想我靠近吗？','文件？打开吗？','啊？删除吗？','现在？你要退出？','嗯？我不是说过不要靠近？','嗯？叫我呀？'].map((words,i)=>({
    key:'double-'+i,group:'paired',id:3,words,mood:null
   }))
  ];
 }
 if(mode==='labLoop'){
  const fast=['warm-6','warm-9','plain-9','warm-13','warm-7','task-1','softStep-7','warm-9','warm-7','warm-1','warm-15','warm-8','warm-12','warm-10','warm-2','warm-6'];
  return Array.from({length:3},(_,r)=>fast.map(k=>({...rows.find(x=>x.key===k),group:'pace-'+[2,8,20][r],hold:[2,8,20][r]}))).flat();
 }
 return rows;
}
module.exports={cases,groups};
