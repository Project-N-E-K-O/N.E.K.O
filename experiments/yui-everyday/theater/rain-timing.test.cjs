'use strict';

// Exercise the same pose function as the interactive player. No model,
// audio device or microphone is required by the frame-by-frame checks.
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const rainTiming=require('./rain-timing.js');
const stage={window:{rainTiming},drawPlatform(){}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../epilogue.js'),'utf8'),stage);
const fps=30;
const poseAt=(lang,id,sec,span,next)=>{
  const p={};
  stage.window.drawEpilogue({lang,id,p,t:sec,u:sec,span,next,slide:0,age:sec,rig:{draw(){}}});
  return p;
};

// Reviewed blush window, then duration and second phrase onset for each dub.
// These are seconds from the selected takes, independent of the pose clock.
// A packaged run also verifies these fixtures against the actual voice bank.
const bankOf=process.env.YUI_AUDITIONS?require('../shoot/mix.cjs').bankOf:null;
const takes={
  'zh-CN':[2.90,3.29,4.375,2.28,3.780,2.37],
  'zh-TW':[2.70,3.40,4.405,2.03,3.610,2.22],
  ja:     [2.40,3.90,5.265,2.30,3.825,2.00],
  ko:     [4.00,4.60,5.785,1.69,4.465,3.07],
  en:     [3.10,3.80,4.715,2.59,3.940,2.56],
  es:     [2.80,3.40,4.325,1.93,4.810,3.34],
  pt:     [2.49,3.19,4.270,1.96,3.660,2.27],
  ru:     [3.40,4.20,5.175,2.49,3.380,1.90]
};

for(const [lang,[start,peak,span,next,endSpan,endNext]] of Object.entries(takes)){
  test(lang+' blushes during 1510, looks down, smiles and turns away into 1511',()=>{
    if(bankOf){
      const bank=bankOf(lang);
      const measured=[bank[1510],bank[1511]].flatMap(clip=>[clip.duration,clip.cues[1][0]]);
      assert.deepEqual(measured,[span,next,endSpan,endNext],'voice timing changed for '+lang);
    }
    const {tail,pickup,hold,gap}=rainTiming(lang);
    assert.equal(hold,2.3);
    assert(Math.abs(gap+tail+pickup-hold)<1e-6);
    const talk=u=>poseAt(lang,1510,u,span,next);
    const pickupPose=u=>poseAt(lang,1511,u,endSpan,endNext);
    const cut=hold-pickup-.27;
    const after=elapsed=>elapsed<cut?talk(span-tail+elapsed):pickupPose(elapsed-hold+pickup);
    const early=talk(start).intimacy.flush;
    const spoken=talk(peak).intimacy.flush;
    assert(early<.2&&talk((start+peak)/2).intimacy.flush-early>.2);
    assert(spoken>.64&&spoken-early>.5&&peak<span-tail);

    // Compare both clips at the same instant, including the ear and brow inputs.
    const outgoing=talk(span-tail+cut),incoming=pickupPose(-.27);
    const values=p=>[p.gx,p.gy,p.headX,p.headY,p.bodyTilt,p.tilt,p.y,
      ...Object.values(p.intimacy),...Object.values(p.shyReaction)];
    const joined=values(incoming);
    values(outgoing).forEach((value,i)=>assert(Math.abs(value-joined[i])<1e-6,'jump between lines'));

    const closed=[],pickupBlink=[];
    let prior;
    for(let n=0;n<=Math.round((hold+.1)*fps);n++){
      const elapsed=n/fps,p=after(elapsed),face=p.intimacy;
      for(const value of Object.values(face))assert(Number.isFinite(value)&&value>=0&&value<=1);
      if(elapsed>=.4&&elapsed<=1)closed.push(face.blink);
      if(Math.abs(elapsed-hold)<=.1)pickupBlink.push(face.blink);
      // While the old clip is active, its lips follow audio alone. Releasing
      // that clip must not expose a breath that was already in progress.
      if(Math.abs(elapsed-(tail+.15))<=1/fps)assert(face.part<.05);
      assert(face.flush>=spoken-.001);
      // No camera zoom or horizontal jump during the quiet look.
      assert.equal(p.h,1980);assert.equal(p.x,1066);
      if(prior){
        assert(Math.abs(p.tilt-prior.tilt)<2);
        assert(Math.abs(face.smile-prior.intimacy.smile)<.14);
        assert(Math.abs(face.flush-prior.intimacy.flush)<.05);
      }
      prior=p;
    }
    const secondsClosed=closed.filter(v=>v>.9).length/fps;
    assert(Math.max(...closed)>.95&&secondsClosed>=.2&&secondsClosed<=.4);
    assert(Math.max(...pickupBlink)>.8);

    const down=after(.54),dip=after(.86),back=after(1.4),away=after(2.16);
    assert(down.gy<-.3&&down.shyReaction.press>.9&&down.intimacy.gaze<.25);
    assert(dip.headY<down.headY-7&&dip.shyReaction.ears>.9);
    assert(back.intimacy.flush>.95&&back.intimacy.flush-down.intimacy.flush>.18);
    assert(after(1.56).intimacy.gaze>.8&&back.shyReaction.peek>.8);
    assert(back.intimacy.smile-down.intimacy.smile>.65&&back.shyReaction.smile>.9);
    assert(back.intimacy.part>.7&&down.intimacy.part<.05&&away.intimacy.part<.05);
    assert(back.intimacy.smile-away.intimacy.smile>.55&&away.shyReaction.sidestep>.9);
    assert(away.intimacy.gaze<.15&&away.gx<-.5&&pickupPose(.45).gx<-.5);
  });

  test(lang+' lowers her eyes between phrases in 1511, looks back and settles after the last word',()=>{
    const line=u=>poseAt(lang,1511,u,endSpan,endNext);
    // Anchor the dip and the return to the second phrase of this recording.
    const before=line(endNext-.82),dip=line(endNext-.46),onset=line(endNext),back=line(endNext+.55);
    assert(dip.headY<before.headY-4&&dip.gy<-.05);
    assert(dip.intimacy.blink>.45&&dip.shyReaction.squint>.65&&dip.shyReaction.ears>.3);
    assert(onset.intimacy.blink<.1&&onset.headY>dip.headY+4);
    assert(back.headX>onset.headX+5&&back.gx>dip.gx+.45&&back.gy>.1);
    assert(back.intimacy.gaze>.7&&back.intimacy.gaze>onset.intimacy.gaze+.15);

    // The blush stays through the last word. The head and eyes return to
    // the curtain pose over several frames, before the invitation replaces it.
    assert(endNext+.55<endSpan);
    let prior=line(endSpan);
    assert(prior.intimacy.flush>.95&&prior.headX<-8&&prior.headY<-3);
    for(const offset of [.3,.55,.8,1.08]){
      const p=line(endSpan+offset);
      const fade=prior.intimacy.flush-p.intimacy.flush;
      assert(fade>.035&&fade<.22);
      assert(p.headX>prior.headX&&p.headY>prior.headY&&p.intimacy.gaze<prior.intimacy.gaze);
      prior=p;
    }
    assert(Math.abs(prior.headX)<.2&&Math.abs(prior.headY)<.2&&Math.abs(prior.gx)<.05);
    assert(Math.abs(prior.intimacy.flush-.5)<.02&&Math.abs(prior.intimacy.gaze-.52)<.02);
  });
}
